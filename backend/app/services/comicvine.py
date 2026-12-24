"""ComicVine API client and automatic matcher.

API docs: https://comicvine.gamespot.com/api/documentation
ComicVine limits clients to ~200 requests per resource per hour and blocks
bursts, so every call is throttled and responses are cached in the database.
"""

import hashlib
import html
import json
from collections import defaultdict, deque
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from difflib import SequenceMatcher

import httpx
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from ..config import APP_NAME, APP_VERSION
from ..db import session_scope
from ..models import CvCache, utcnow
from . import service_alerts
from .filename_parser import series_key

log = logging.getLogger(__name__)

BASE_URL = "https://comicvine.gamespot.com/api"
USER_AGENT = f"{APP_NAME}/{APP_VERSION} (self-hosted comic library)"
MIN_INTERVAL = 1.2  # seconds between requests

MAX_ISSUES = 6000  # of one series: more than a hundred years of a weekly
VOLUME_FIELDS = "id,name,start_year,publisher,count_of_issues,deck,image,site_detail_url"
ISSUE_LIST_FIELDS = "id,name,issue_number,cover_date,store_date,volume,image,site_detail_url"


class ComicVineError(Exception):
    pass


LIMIT_MESSAGE = "ComicVine rate limit exceeded - try again later."
KEY_MESSAGE = "ComicVine rejected the request - check the API key."
BLOCKED_REASON = "key blocked by ComicVine for heavy use"


class ComicVineUnavailable(ComicVineError):
    """ComicVine cannot be reached or answers with a server error (no internet, HTTP 5xx): a passing state that
    says nothing about the comic being matched, so jobs stop and keep their comics pending."""


def is_unavailable(exc: Exception) -> bool:
    return isinstance(exc, ComicVineUnavailable)


class ComicVineLimit(ComicVineError):
    """The hourly budget is used up or ComicVine blocked us: nothing was sent. Jobs stop and continue by
    themselves once `paused_until()` has passed (see `jobs.defer_for_comicvine`)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or LIMIT_MESSAGE)


class ComicVineBlocked(ComicVineLimit):
    """0.45: ComicVine refused the API key ("API Key Blocked ... due to malicious use", HTTP 403 with a Cloudflare
    page; ComicVine does this e.g. after too many requests). Every request pauses (``BAN_PAUSE``, doubled for each ban in a row up to
    ``BAN_PAUSE_MAX``): one more request only renews the ban. A limit, so every job defers as for the rate limit."""

    def __init__(self) -> None:
        super().__init__(pause_message() or f"ComicVine is paused ({BLOCKED_REASON}).")


class ComicVineKeyRejected(ComicVineError):
    """0.45: ComicVine says the key itself is wrong (HTTP 401, or its JSON error "Invalid API Key", status 100).
    Nothing more is sent with that key until it is changed (or saved again) in the settings."""


class ComicVineOff(ComicVineError):
    """0.46: the global switch "Use ComicVine automatically" (setting ``comicvine_auto``) is
    off and an automatic caller (a job, the arc list) would have sent a request. Nothing was sent; cached answers are
    still served. Only clients made with ``manual=True`` (the user's own ComicVine actions) are not stopped."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or AUTO_OFF_MESSAGE)


AUTO_OFF_MESSAGE = ("ComicVine is not used automatically (Admin → Technical settings: “Use "
                    "ComicVine automatically”)")
AUTO_SETTING = "comicvine_auto"  # 0.46: ONE global switch (0.46: was auto_ai_comicvine, kept for a rollback)


def automatic_allowed(db=None) -> bool:
    """0.46: may anything but the user's own actions ask ComicVine (the global switch, default on)? Database only."""
    from ..settings_store import get_setting

    if db is not None:
        return bool(get_setting(db, AUTO_SETTING))
    with session_scope() as s:
        return bool(get_setting(s, AUTO_SETTING))


def automatic(s: dict) -> bool:
    """The same from ``settings_store.all_settings``."""
    return bool(s.get(AUTO_SETTING))


def cv_first_on(s: dict) -> bool:
    """0.46: new comics are matched on ComicVine before anything else: "ComicVine first"
    (``metadata_order``), the global switch and a key. Who matches them: ``cv_match_on``."""
    return bool(s.get("comicvine_api_key") and automatic(s) and s.get("metadata_order") == "comicvine_first")


def cv_match_on(s: dict, ai_on: bool) -> bool:
    """0.46: the ``metadata`` job matches new comics ("ComicVine first", ``cv_first_on``) when no AI fills
    them (``ai_on`` = ``ai_fill.ai_available``); the AI fill then takes only what ComicVine could not match
    (``ai_fill.waiting_statuses``). With an AI the AI fill itself asks ComicVine first (its candidates, the AI
    picking the book, ``ai_comicvine.match``). Both apply ``cv_overwrite``."""
    return cv_first_on(s) and not ai_on


def series_descriptions_on(s: dict) -> bool:
    """0.46: "Fetch series descriptions from ComicVine" (``cv_series_descriptions``, was
    ``auto_metadata``) with the global switch and a key: the ``metadata`` job fetches missing series texts."""
    return bool(s.get("comicvine_api_key") and automatic(s) and s.get("cv_series_descriptions"))


def is_off(exc: Exception) -> bool:
    return isinstance(exc, ComicVineOff)


def is_limit(exc: Exception) -> bool:
    return isinstance(exc, ComicVineLimit)


def is_blocked(exc: Exception) -> bool:
    return isinstance(exc, ComicVineBlocked)


def is_key_rejected(exc: Exception) -> bool:
    return isinstance(exc, ComicVineKeyRejected)


# ComicVine allows ~200 requests per resource ("volume", "issue", "search", ...) per hour; the rest of the 200 is
# headroom for what the user does by hand. A block (HTTP 420/429, status 107) pauses every request for an hour.
HOURLY_BUDGET = 180
BLOCK_PAUSE = 3600
# 0.45: ComicVine also has a velocity check over all resources together and may block a key after too many
# requests. A budget for all resources together (setting
# ``comicvine_hourly_total``, default HOURLY_TOTAL) stays well under that.
HOURLY_TOTAL = 150
HOURLY_TOTAL_RANGE = (10, 190)
# 0.45: the hourly budget alone could let all its requests go out within a few minutes. A budget per 10 minutes (setting ``comicvine_window_total``) spreads them over the hour.
WINDOW_S = 600
WINDOW_TOTAL = 25
WINDOW_TOTAL_RANGE = (3, 60)
REQUESTS_SETTING = "_cv_requests"  # [[epoch, resource], ...] of the last hour: the budgets survive a restart
# 0.45: a ban ("API Key Blocked") pauses BAN_PAUSE, doubled for every ban in a row (the first request after a pause is
# a single probe: the throttle lock holds every other request until its answer is known), at most BAN_PAUSE_MAX
BAN_PAUSE = 2 * 3600
BAN_PAUSE_MAX = 12 * 3600
PAUSE_SETTING = "_cv_pause"  # {"until", "reason", "strikes", "key"}: the pause survives a restart
RATE_LOG_EVERY = 25  # an INFO line with the effective rate after every N real requests

_throttle_lock = threading.RLock()  # re-entrant: pause() takes it, also from inside a request
_last_call = 0.0
_by_resource: "defaultdict[str, deque[float]]" = defaultdict(deque)
_all: "deque[float]" = deque()  # 0.45: requests of the last hour over every resource (the global budget)
_paused_until = 0.0
_pause_reason = ""  # "blocked" (a ban), "limit" (ComicVine refused: 420/429/107), "" (our own budget)
_strikes = 0  # bans in a row; the first answer that is not a ban resets it
_key_rejected = ""  # fingerprint of a key ComicVine called invalid ("" = none)
_pause_loaded = False
_seeded = False
_sent = 0  # real requests since the start (for the rate log)


def budget_counts() -> tuple[int, int]:
    """(requests in the last hour, in the last WINDOW_S) over all resources, from the times the budget itself counts
    (``_all``): every request sent, also a failed or refused one, refilled from REQUESTS_SETTING after a restart.
    0.45: Diagnostics read a separate list that a restart emptied."""
    _seed_from_cache()
    now = time.time()
    with _throttle_lock:
        hour = [t for t in _all if t >= now - 3600]
    return len(hour), sum(1 for t in hour if t >= now - WINDOW_S)


def requests_last_hour() -> int:
    return budget_counts()[0]


def requests_last_window() -> int:
    """Requests in the last WINDOW_S (10 minutes) over all resources (the 10-minute budget, ``window_total``)."""
    return budget_counts()[1]


def _fingerprint(api_key: str | None) -> str:
    return hashlib.sha256((api_key or "").encode()).hexdigest()[:16] if api_key else ""


def _load_pause() -> None:
    """The pause and a rejected key as stored before a restart (read once; best effort, tried again later)."""
    global _pause_loaded, _paused_until, _pause_reason, _strikes, _key_rejected
    if _pause_loaded:
        return
    try:
        from .. import settings_store

        stored = settings_store.read(PAUSE_SETTING) or {}
    except Exception:  # noqa: BLE001 - no database yet (or busy): the next call reads it
        return
    _pause_loaded = True
    if not isinstance(stored, dict):
        return
    until = float(stored.get("until") or 0)
    if until > max(time.time(), _paused_until):
        _paused_until, _pause_reason = until, str(stored.get("reason") or "")
    _strikes = int(stored.get("strikes") or 0)
    _key_rejected = str(stored.get("key") or "")


def _save_pause() -> None:
    """Keeps the pause (a ban, ComicVine's refusal), the ban count and a rejected key over a restart."""
    try:
        from .. import settings_store

        with session_scope() as db:
            settings_store.set_setting(db, PAUSE_SETTING, {
                "until": _paused_until if _pause_reason else 0, "reason": _pause_reason if _pause_reason else "",
                "strikes": _strikes, "key": _key_rejected})
    except Exception as exc:  # noqa: BLE001 - the in-memory pause holds; only a restart would forget it
        log.warning("ComicVine pause not saved: %s", exc)


def paused_until() -> float | None:
    """When ComicVine may be asked again (epoch seconds), or None when it may be asked now."""
    _load_pause()
    return _paused_until if _paused_until > time.time() else None


def pause(seconds: float, reason: str = "") -> None:
    global _paused_until, _pause_reason
    with _throttle_lock:  # never between a request's budget check and its send
        until = time.time() + seconds
        if until > _paused_until:
            _paused_until, _pause_reason = until, reason


def pause_reason() -> str:
    """"blocked" while a ban pause runs, "limit" while ComicVine's refusal pauses, "" otherwise."""
    return _pause_reason if paused_until() else ""


def pause_message() -> str | None:
    """What a manual ComicVine action answers during a ban pause, or None."""
    until = paused_until()
    if not until or _pause_reason != "blocked":
        return None
    return f"ComicVine is paused until {time.strftime('%H:%M', time.localtime(until))} ({BLOCKED_REASON})."


def key_rejected(api_key: str | None) -> bool:
    """ComicVine called this key invalid: nothing is sent with it until it is changed or saved again."""
    _load_pause()
    return bool(_key_rejected) and _fingerprint(api_key) == _key_rejected


def clear_key_rejected() -> None:
    """The user saved a ComicVine key: it may be asked again (a key ComicVine fixed on its side, or a new one)."""
    global _key_rejected
    _load_pause()
    if _key_rejected:
        _key_rejected = ""
        _save_pause()


def stopped(api_key: str | None) -> bool:
    """No request may go out now: a ban pause, or ComicVine rejected this key (cheap, no request)."""
    return pause_reason() == "blocked" or key_rejected(api_key)


def hourly_total() -> int:
    """The budget for all resources together (setting ``comicvine_hourly_total``)."""
    try:
        from .. import settings_store

        value = int(settings_store.read("comicvine_hourly_total") or HOURLY_TOTAL)
    except Exception:  # noqa: BLE001 - a bad or unreadable value: the default
        value = HOURLY_TOTAL
    return min(HOURLY_TOTAL_RANGE[1], max(HOURLY_TOTAL_RANGE[0], value))


def window_total() -> int:
    """0.45: the budget per WINDOW_S (setting ``comicvine_window_total``), never more than the hourly one."""
    try:
        from .. import settings_store

        value = int(settings_store.read("comicvine_window_total") or WINDOW_TOTAL)
    except Exception:  # noqa: BLE001 - a bad or unreadable value: the default
        value = WINDOW_TOTAL
    return min(hourly_total(), WINDOW_TOTAL_RANGE[1], max(WINDOW_TOTAL_RANGE[0], value))


def _resource(path: str) -> str:
    return path.strip("/").split("/")[0]  # "volume/4050-1" -> "volume"


def _seed_from_cache() -> None:
    """After a restart the in-memory counts are empty. 0.45: every request (also one answered with an error or a ban,
    which leave no cache row) is kept in the setting REQUESTS_SETTING; before that setting exists (the first start
    of 0.45), every real answer of the last hour left a cache row."""
    global _seeded
    if _seeded:
        return
    cutoff = time.time() - 3600
    try:
        from .. import settings_store

        stored = settings_store.read(REQUESTS_SETTING)
        if isinstance(stored, list):
            pairs = [(float(at), str(res)) for at, res in stored if float(at) >= cutoff]
        else:
            with session_scope() as db:
                rows = db.execute(select(CvCache.key, CvCache.fetched_at)
                                  .where(CvCache.fetched_at > utcnow() - timedelta(hours=1))).all()
            pairs = [(fetched_at.replace(tzinfo=timezone.utc).timestamp(), _resource(key.split("?")[0]))
                     for key, fetched_at in rows if not key.startswith("_")]
    except Exception:  # noqa: BLE001 - counting is best effort: tried again on the next request
        return
    _seeded = True
    for at, resource in pairs:
        _by_resource[resource].append(at)
        _all.append(at)
    for resource, times in list(_by_resource.items()):
        _by_resource[resource] = deque(sorted(times))
    ordered = sorted(_all)
    _all.clear()
    _all.extend(ordered)


def _save_requests() -> None:
    """0.45: the requests of the last hour (time, resource) into REQUESTS_SETTING, so a restart counts them all."""
    cutoff = time.time() - 3600
    with _throttle_lock:
        pairs = sorted((at, res) for res, times in _by_resource.items() for at in times if at >= cutoff)
    try:
        from .. import settings_store

        with session_scope() as db:
            settings_store.set_setting(db, REQUESTS_SETTING, [[round(at, 3), res] for at, res in pairs])
    except Exception as exc:  # noqa: BLE001 - the in-memory counts hold; only a restart would undercount
        log.warning("ComicVine request times not saved: %s", exc)


def _take_budget(resource: str, api_key: str | None = None) -> None:
    """Raises instead of sending a request ComicVine would refuse (or count against a block or a ban)."""
    if key_rejected(api_key):
        raise ComicVineKeyRejected(KEY_MESSAGE)
    if paused_until():
        raise ComicVineBlocked() if _pause_reason == "blocked" else ComicVineLimit()
    _seed_from_cache()
    times = _by_resource[resource]
    now = time.time()
    while times and times[0] < now - 3600:
        times.popleft()
    while _all and _all[0] < now - 3600:
        _all.popleft()
    total = hourly_total()
    if len(_all) >= total:
        pause(_all[0] + 3600 - now)  # until the oldest request of the hour drops out
        log.warning("ComicVine: %d requests in the last hour (budget %d/h for all resources), pausing until %s",
                    len(_all), total, time.strftime("%H:%M", time.localtime(_paused_until)))
        raise ComicVineLimit()
    if len(times) >= HOURLY_BUDGET:
        pause(times[0] + 3600 - now)  # until the oldest request of the hour drops out
        log.warning("ComicVine: hourly budget for '%s' used up, pausing until %s", resource,
                    time.strftime("%H:%M", time.localtime(_paused_until)))
        raise ComicVineLimit()
    window = [t for t in _all if t >= now - WINDOW_S]
    if len(window) >= (per_window := window_total()):
        pause(window[0] + WINDOW_S - now)  # until the oldest request of the window drops out
        log.info("ComicVine: %d requests in the last %d min (budget %d), pausing until %s", len(window),
                 WINDOW_S // 60, per_window, time.strftime("%H:%M:%S", time.localtime(_paused_until)))
        raise ComicVineLimit()
    times.append(now)
    _all.append(now)


def _note_rate() -> None:
    """0.45: the effective rate, every RATE_LOG_EVERY real requests (the log shows how close the app runs to the
    limits)."""
    global _sent
    _sent += 1
    if _sent % RATE_LOG_EVERY:
        return
    hour, ten = budget_counts()
    per = {r: len(t) for r, t in _by_resource.items() if t}
    log.info("ComicVine rate: %d requests in the last hour (budget %d/h over all resources, %d/h per resource), "
             "%d in the last 10 min, at least %.1f s apart; per resource: %s", hour, hourly_total(),
             HOURLY_BUDGET, ten, MIN_INTERVAL, ", ".join(f"{r} {n}" for r, n in sorted(per.items())) or "-")


def _blocked(resp: httpx.Response) -> None:
    try:
        wait = float(resp.headers.get("Retry-After") or BLOCK_PAUSE)
    except ValueError:
        wait = BLOCK_PAUSE
    pause(max(60.0, wait), "limit")
    _save_pause()
    log.warning("ComicVine refused requests (rate limit), pausing until %s",
                time.strftime("%H:%M", time.localtime(_paused_until)))


def _body(resp) -> str:
    try:
        return str(getattr(resp, "text", "") or "")
    except Exception:  # noqa: BLE001 - an unreadable body says nothing more
        return ""


def _looks_html(resp) -> bool:
    ctype = str((getattr(resp, "headers", None) or {}).get("content-type") or "").lower()
    return "html" in ctype or _body(resp).lstrip()[:1] == "<"


def _json_or_none(resp):
    try:
        return resp.json()
    except Exception:  # noqa: BLE001 - not JSON (an HTML page, an empty body)
        return None


def _ban_reason(resp) -> str | None:
    """Why ComicVine blocked the key, or None when this answer is no ban. A ban = an "API Key Blocked" page (any
    status, never a JSON answer: a comic's description may say "blocked due to"), or any 403 that is not ComicVine's
    JSON "Invalid API Key" (e.g. a Cloudflare HTML page)."""
    text = _body(resp)
    low = text.lower()
    page = _looks_html(resp)
    if resp.status_code != 403 and not (page and ("api key blocked" in low or "blocked due to" in low)):
        return None
    if resp.status_code == 403 and not page:
        data = _json_or_none(resp)
        if isinstance(data, dict) and data.get("status_code") == 100:
            return None  # the key itself is wrong
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    if (at := plain.lower().find("api key blocked")) >= 0 or (at := plain.lower().find("blocked due to")) >= 0:
        return plain[at:at + 240]
    return f"HTTP {resp.status_code}" + (" (an HTML page)" if page else "")


def _ban(resp, reason: str) -> None:
    """A ban: every request pauses BAN_PAUSE, doubled for each ban in a row (at most BAN_PAUSE_MAX). One WARNING."""
    global _strikes
    seconds = min(BAN_PAUSE * 2 ** _strikes, BAN_PAUSE_MAX)
    _strikes += 1
    pause(seconds, "blocked")
    _save_pause()
    log.warning("ComicVine blocked the API key (HTTP %s: %s). No ComicVine request until %s (%.0f h, ban %d in a "
                "row); stopped jobs continue by themselves after that", resp.status_code, reason,
                time.strftime("%H:%M", time.localtime(_paused_until)), seconds / 3600, _strikes)


def _reject_key(api_key: str, status: int) -> None:
    global _key_rejected
    _key_rejected = _fingerprint(api_key)
    _save_pause()
    log.warning("ComicVine rejected the API key (HTTP %s): no ComicVine request until the key is changed or saved "
                "again in Admin -> Metadata and AI", status)


def _answered() -> None:
    """ComicVine answered without a ban: the ban count starts again."""
    global _strikes
    if _strikes:
        _strikes = 0
        _save_pause()
        log.info("ComicVine answers again after refusing the key")


def _check_answer(resp, api_key: str) -> Exception | None:
    """Reads what an answer means for every later request (a ban, a rejected key, a block) while the throttle lock
    is still held, so the next request already sees the pause. Returns the exception for this request, if any."""
    reason = _ban_reason(resp)
    if reason is not None:
        _ban(resp, reason)
        return ComicVineBlocked()
    data = _json_or_none(resp) if resp.status_code in (200, 401, 403) else None
    if resp.status_code == 401 or (isinstance(data, dict) and data.get("status_code") == 100):
        _reject_key(api_key, resp.status_code)
        _answered()
        return ComicVineKeyRejected(KEY_MESSAGE if resp.status_code == 401 else "Invalid ComicVine API key.")
    if resp.status_code in (420, 429) or (isinstance(data, dict) and data.get("status_code") == 107):
        _blocked(resp)
        _answered()
        return ComicVineLimit()
    _answered()
    return None


def _strip_html(text: str | None) -> str | None:
    if not text:
        return None
    text = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() or None


def short_description(deck: str | None, description: str | None, limit: int = 600) -> str | None:
    text = _strip_html(deck) or _strip_html(description)
    if not text:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if (dot := cut.rfind(". ")) > limit * 0.5:
        return cut[: dot + 1]
    return cut.rsplit(" ", 1)[0] + "…"


SERIES_SUMMARY_LIMIT = 400


def series_summary(volume: dict | None) -> str | None:
    """A short "about the series" text from a ComicVine volume."""
    if not volume:
        return None
    deck, description = _strip_html(volume.get("deck")), _strip_html(volume.get("description"))
    # a deck like "Volume 11." is a label, not a description: prefer the full text then
    if deck and len(deck) < 40 and description and len(description) > len(deck):
        deck = None
    return short_description(deck, description, SERIES_SUMMARY_LIMIT)


def _volume_params() -> dict:
    """The query of `ComicVine.volume()`; its cache key follows from it (see `volume_cache_key`)."""
    return {"field_list": VOLUME_FIELDS + ",description,characters,concepts,people"}


def _cache_key(path: str, params: dict) -> str:
    return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))


def volume_cache_key(volume_id: int) -> str:
    """The exact `cv_cache` key `ComicVine.volume()` reads and writes (an indexed lookup, not a LIKE scan).
    Changing the volume field list changes the key: older rows are then simply fetched again."""
    return _cache_key(f"volume/4050-{int(volume_id)}", _volume_params())


VOLUME_ERROR_RETRY = timedelta(days=7)


def remember_volume_error(db, volume_id: int, message: str) -> None:
    """Records that ComicVine answered an error for a volume (e.g. "Object Not Found"), so the series-text
    fill treats it as "no text" for `VOLUME_ERROR_RETRY` instead of asking again on every run. `_get` never
    serves this marker: an explicit request asks ComicVine again."""
    key = volume_cache_key(volume_id)
    payload = json.dumps({"_error": message})
    row = db.get(CvCache, key)
    if row is None:
        db.add(CvCache(key=key, payload=payload, fetched_at=utcnow()))
    else:
        row.payload, row.fetched_at = payload, utcnow()


def _error_marker(payload: str) -> bool:
    return payload.startswith('{"_error"')


def cached_volume_payload(row: CvCache | None) -> dict | None:
    """A cached volume, or None when it is not cached (an error marker counts once it is older than
    `VOLUME_ERROR_RETRY`: the volume is then asked again)."""
    if row is None:
        return None
    if _error_marker(row.payload):
        return {} if row.fetched_at > utcnow() - VOLUME_ERROR_RETRY else None
    try:
        data = json.loads(row.payload)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _cached_volume(db, volume_id: int | None) -> dict | None:
    if not volume_id:
        return None
    return cached_volume_payload(db.get(CvCache, volume_cache_key(volume_id)))


def cached_series_summary(db, volume_id: int | None) -> str | None:
    """The series text from a volume already in the ComicVine cache: a database read, never an API call.
    None = the volume is not cached; "" = cached, but ComicVine has no text for it (or answered an error,
    see `jobs._fill_series_descriptions`)."""
    volume = _cached_volume(db, volume_id)
    if volume is None:
        return None
    return series_summary(volume) or ""


def cached_volume_publisher(db, volume_id: int | None) -> str | None:
    """0.43: the publisher of a volume already in the ComicVine cache (a database read, never an API call)."""
    volume = _cached_volume(db, volume_id)
    name = ((volume or {}).get("publisher") or {}).get("name") if isinstance(volume, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def cached_volume_issue_count(db, volume_id: int | None) -> int | None:
    """A volume's count_of_issues from the ComicVine cache (a database read, never an API call); None = unknown."""
    volume = _cached_volume(db, volume_id)
    return _int(volume.get("count_of_issues")) if volume else None


def cached_volume_start_year(db, volume_id: int | None) -> int | None:
    """A volume's start year from the ComicVine cache (a database read, never an API call)."""
    volume = _cached_volume(db, volume_id)
    return _int(volume.get("start_year")) if volume else None


ALERT_ID = "comicvine"


def _alert(exc: ComicVineError) -> None:
    """A request ComicVine did not answer, refused (ban, rate limit) or answered with a rejected key goes
    to the admins' banner (services/service_alerts.py); our own budget (nothing sent) does not."""
    if isinstance(exc, ComicVineKeyRejected):
        kind = service_alerts.AUTH
    elif isinstance(exc, ComicVineLimit):
        kind = service_alerts.RATE_LIMIT
    else:
        kind = service_alerts.classify(exc)
    service_alerts.record_failure(ALERT_ID, "ComicVine", kind, str(exc))


class ComicVine:
    def __init__(self, api_key: str, *, manual: bool = False):
        """``manual`` (0.46): a client for the user's own ComicVine action (the match dialog, the editor's and the
        series page's ComicVine buttons, describe, releases, the key test). Every other client is automatic and
        sends nothing while the global switch "Use ComicVine automatically" is off (``ComicVineOff``)."""
        if not api_key:
            raise ComicVineError("No ComicVine API key (set it in the admin panel).")
        self.api_key = api_key
        self.manual = manual

    # -- transport -----------------------------------------------------------
    def _get(self, path: str, params: dict | None = None, ttl: timedelta = timedelta(days=7)):
        params = dict(params or {})
        cache_key = _cache_key(path, params)
        with session_scope() as db:
            hit = db.get(CvCache, cache_key)
            if hit is not None and hit.fetched_at > utcnow() - ttl and not _error_marker(hit.payload):
                return json.loads(hit.payload)
            # 0.46: the one place every request passes: an automatic caller sends nothing while the switch is off
            if not self.manual and not automatic_allowed(db):
                raise ComicVineOff()

        global _last_call
        counted = False
        try:
            with _throttle_lock:
                _take_budget(_resource(path), self.api_key)
                counted = True
                wait = MIN_INTERVAL - (time.monotonic() - _last_call)
                if wait > 0:
                    time.sleep(wait)
                try:
                    resp = httpx.get(
                        f"{BASE_URL}/{path.strip('/')}/",
                        params=params | {"api_key": self.api_key, "format": "json"},
                        headers={"User-Agent": USER_AGENT},
                        timeout=30,
                        follow_redirects=True,
                    )
                except httpx.HTTPError as exc:
                    raise ComicVineUnavailable(f"Cannot connect to ComicVine: {exc}") from exc
                finally:
                    _last_call = time.monotonic()
                    _note_rate()
                # 0.45: a ban, a rejected key or a block is known before the lock is released (the next request in
                # line is never sent into a fresh ban)
                refused = _check_answer(resp, self.api_key)
        except ComicVineUnavailable as exc:
            _alert(exc)
            raise
        finally:
            if counted:  # 0.45: also a request that failed or was refused (no cache row): ComicVine counted it
                _save_requests()
        if refused is not None:
            _alert(refused)
            raise refused
        try:
            data = resp.json()
        except ValueError as exc:
            error = ComicVineUnavailable if resp.status_code >= 500 else ComicVineError
            if error is ComicVineUnavailable:
                _alert(error(f"HTTP {resp.status_code}"))
            raise error(f"Invalid ComicVine response (HTTP {resp.status_code}).") from exc
        service_alerts.record_ok(ALERT_ID)  # it answered (also "not found" below): a running alert recovered
        status = data.get("status_code")
        if status != 1:
            raise ComicVineError(f"ComicVine: {data.get('error', 'unknown error')}")
        results = data.get("results")
        try:
            with session_scope() as db:
                row = db.get(CvCache, cache_key)
                if row is None:
                    db.add(CvCache(key=cache_key, payload=json.dumps(results), fetched_at=utcnow()))
                else:
                    row.payload, row.fetched_at = json.dumps(results), utcnow()
        except OperationalError as exc:
            # the answer is still good; only the cache missed it (a caller holding the write lock is a bug)
            log.warning("ComicVine cache not saved for %s: %s", path, exc)
        return results

    # -- endpoints -----------------------------------------------------------
    def test(self) -> None:
        self._get("search", {"query": "batman", "resources": "volume", "limit": 1, "field_list": "id"}, ttl=timedelta(0))

    def search_volumes(self, query: str, limit: int = 20) -> list[dict]:
        return self._get(
            "search",
            {"query": query, "resources": "volume", "limit": limit, "field_list": VOLUME_FIELDS},
            ttl=timedelta(days=3),
        ) or []

    def volume(self, volume_id: int) -> dict:
        return self._get(f"volume/4050-{int(volume_id)}", _volume_params())

    def volume_issues(self, volume_id: int) -> list[dict]:
        """All issues of a series, the oldest first, at most ``MAX_ISSUES`` (one request per 100)."""
        out: list[dict] = []
        offset = 0
        while True:
            page = self._get(
                "issues",
                {"filter": f"volume:{volume_id}", "field_list": ISSUE_LIST_FIELDS, "offset": offset, "limit": 100,
                 "sort": "cover_date:asc"},
                ttl=timedelta(days=1),
            ) or []
            out.extend(page)
            if len(page) < 100:
                return out
            offset += 100
            if offset >= MAX_ISSUES:
                log.warning("ComicVine: series %s has more than %d issues; the newest ones are not listed", volume_id,
                            MAX_ISSUES)
                return out

    def find_issue(self, volume_id: int, number: str) -> dict | None:
        res = self._get(
            "issues",
            {"filter": f"volume:{volume_id},issue_number:{number}", "field_list": ISSUE_LIST_FIELDS},
        ) or []
        return res[0] if res else None

    def issue(self, issue_id: int) -> dict:
        return self._get(f"issue/4000-{issue_id}", {}, ttl=timedelta(days=30))

    def story_arc(self, arc_id: int) -> dict:
        """A story arc with the ids of all its issues (a reading list across series)."""
        return self._get(
            f"story_arc/4045-{arc_id}",
            {"field_list": "id,name,site_detail_url,count_of_issues,issues"},
            ttl=timedelta(days=7),
        )

    def issues_by_ids(self, ids: list[int]) -> list[dict]:
        """List details (number, series, date) for known issue ids, 100 per request."""
        out: list[dict] = []
        for start in range(0, len(ids), 100):
            batch = ids[start:start + 100]
            out.extend(self._get(
                "issues",
                {"filter": "id:" + "|".join(str(i) for i in batch), "field_list": ISSUE_LIST_FIELDS, "limit": 100},
                ttl=timedelta(days=7),
            ) or [])
        return out


# --- mapping ComicVine -> our metadata ---------------------------------------

@dataclass
class CvMetadata:
    cv_issue_id: int | None = None
    cv_volume_id: int | None = None
    cv_url: str | None = None
    series: str | None = None
    number: str | None = None
    title: str | None = None
    year: int | None = None
    month: int | None = None
    volume_start_year: int | None = None
    volume_issue_count: int | None = None
    publisher: str | None = None
    summary: str | None = None
    description: str | None = None  # full text (used to find "Collects ..." lines)
    creators: dict[str, list[str]] = field(default_factory=dict)
    tags: dict[str, list[str]] = field(default_factory=dict)
    tag_ids: dict[str, dict[str, int]] = field(default_factory=dict)  # kind -> {name: ComicVine id}
    volume_summary: str | None = None  # a few sentences about the whole series (ComicVine volume)
    # texts that describe the series, not this comic: a comic summary equal to one of them was copied from
    # the series by older versions and counts as empty (see docs/DEVELOPMENT.md, "A comic's description is its own")
    series_texts: tuple[str, ...] = ()
    volume_authors: list[str] = field(default_factory=list)  # the volume's main "people" (no roles): manga authors
    status: str = "matched"  # matched | volume


_ROLE_MAP = {
    "writer": "writer", "penciler": "penciller", "penciller": "penciller", "artist": "artist",
    "inker": "inker", "colorist": "colorist", "letterer": "letterer", "cover": "cover", "editor": "editor",
}


def _date_parts(value: str | None) -> tuple[int | None, int | None]:
    if not value:
        return None, None
    m = re.match(r"(\d{4})-(\d{2})", value)
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def metadata_from_issue(issue: dict, volume: dict | None) -> CvMetadata:
    year, month = _date_parts(issue.get("cover_date") or issue.get("store_date"))
    vol = issue.get("volume") or {}
    meta = CvMetadata(
        cv_issue_id=issue.get("id"),
        cv_volume_id=vol.get("id"),
        cv_url=issue.get("site_detail_url"),
        series=vol.get("name"),
        number=issue.get("issue_number"),
        title=issue.get("name"),
        year=year,
        month=month,
        summary=short_description(issue.get("deck"), issue.get("description")),
        description=_strip_html(issue.get("description")),
    )
    if volume:
        meta.publisher = (volume.get("publisher") or {}).get("name")
        meta.volume_start_year = _int(volume.get("start_year"))
        meta.volume_issue_count = volume.get("count_of_issues")
        meta.volume_summary = series_summary(volume)
        meta.series_texts = _series_texts(volume)
        # no fallback to the series text when the issue has none: that text belongs to the series page,
        # and copying it gave every volume of a run the same description
    for person in issue.get("person_credits") or []:
        for role in (person.get("role") or "").split(","):
            key = _ROLE_MAP.get(role.strip().lower())
            if key:
                meta.creators.setdefault(key, []).append(person.get("name"))
    for src, kind in (
        ("character_credits", "character"), ("team_credits", "team"), ("story_arc_credits", "arc"),
        ("concept_credits", "concept"), ("location_credits", "location"),
    ):
        credits = [c for c in issue.get(src) or [] if c.get("name")]
        if credits:
            meta.tags[kind] = [c["name"] for c in credits[:40]]
            meta.tag_ids[kind] = {c["name"]: c["id"] for c in credits[:40] if c.get("id")}
    return meta


def _series_texts(volume: dict) -> tuple[str, ...]:
    texts = (short_description(volume.get("deck"), volume.get("description")), series_summary(volume))
    return tuple(dict.fromkeys(t for t in texts if t))


def volume_authors(volume: dict) -> list[str]:
    """ComicVine lists a volume's people without roles, each with the number of issues crediting them: the
    authors are those credited in at least half as many issues as the busiest one (up to three)."""
    people = sorted((p for p in volume.get("people") or [] if p.get("name")), key=lambda p: -(p.get("count") or 0))
    top = (people[0].get("count") or 0) if people else 0
    return [p["name"] for p in people[:3] if (p.get("count") or 0) * 2 >= top]


def metadata_from_volume(volume: dict) -> CvMetadata:
    meta = CvMetadata(
        cv_volume_id=volume.get("id"),
        cv_url=volume.get("site_detail_url"),
        series=volume.get("name"),
        publisher=(volume.get("publisher") or {}).get("name"),
        volume_start_year=_int(volume.get("start_year")),
        volume_issue_count=volume.get("count_of_issues"),
        description=_strip_html(volume.get("description")),  # "Collects ..." lines only, never the summary
        status="volume",
    )
    meta.volume_summary = series_summary(volume)
    meta.series_texts = _series_texts(volume)
    chars = sorted(volume.get("characters") or [], key=lambda c: -(c.get("count") or 0))
    if chars:
        meta.tags["character"] = [c["name"] for c in chars[:15] if c.get("name")]
    concepts = sorted(volume.get("concepts") or [], key=lambda c: -(c.get("count") or 0))
    if concepts:
        meta.tags["concept"] = [c["name"] for c in concepts[:10] if c.get("name")]
    meta.volume_authors = volume_authors(volume)  # applied for manga only (apply_cv): a mangaka draws every volume
    return meta


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --- automatic matching ------------------------------------------------------

_COLLECTED_WORDS = re.compile(r"tpb|trade|collect|omnibus|hardcover|\bhc\b|deluxe|compendium|volume", re.I)
# whether a ComicVine series lists collected books as its issues: "volume" alone is not a sign (a monthly's
# deck may say "the second volume of <series>"; that must not make a TPB "Vol. 2" monthly issue #2)
_COLLECTED_RUN = re.compile(r"\btpb\b|trade paperback|\btrades?\b|collect|omnibus|hardcover|\bhc\b|deluxe|"
                            r"compendium|graphic novel|epic collection", re.I)
# a collected edition matched to an issue of a run: the issue must be from about the book's year
COLLECTED_YEAR_SLACK = 3
SINGLE_YEAR_SLACK = 2  # the same for a single issue, unless the file is named by the year its series began


def _name_score(a: str, b: str) -> float:
    ka, kb = series_key(a), series_key(b)
    if ka == kb:
        return 1.0
    return SequenceMatcher(None, ka, kb).ratio()


def score_volume(vol: dict, *, series: str, year: int | None, publisher: str | None,
                 number: str | None, collected: bool, volumes: bool = False) -> float:
    score = _name_score(series, vol.get("name") or "")
    start = _int(vol.get("start_year"))
    count = vol.get("count_of_issues") or 0
    if year and start:
        if start > year:
            score -= 0.3
        # monthly issues: count // 12 years; collected books and manga volumes come out 3-4 a year
        elif year - start <= max(2, count // (4 if volumes else 12) + 2):
            score += 0.15
        else:
            score -= 0.05
    if publisher and (vol.get("publisher") or {}).get("name"):
        if series_key(publisher) in series_key(vol["publisher"]["name"]) or series_key(vol["publisher"]["name"]) in series_key(publisher):
            score += 0.1
    try:
        n = float(number) if number is not None else None
    except ValueError:
        n = None
    if n is not None and count:
        score += 0.05 if n <= count else -0.25
    if collected and _COLLECTED_WORDS.search((vol.get("name") or "") + " " + (vol.get("deck") or "")):
        score += 0.1
    return score


def pin_fits_run(volume: dict, *, year: int | None, number: str | None, fmt: str) -> bool:
    """May a single issue join the pinned ComicVine series? Not when its year cannot belong to that run: before
    the run began, or long after the run could have reached this number ("Deadpool 001 (2026)" is not #1 of the
    1997 run). About a dozen issues a year, with generous slack for delays and specials. Volumes (TPB, omnibus,
    manga) always may: their years differ per book (Classic v01 2012, v02 2015)."""
    from .filename_parser import number_value

    if fmt in ("tpb", "omnibus", "story_arc", "manga"):
        return True
    start = _int(volume.get("start_year"))
    if not start or not year:
        return True
    if year < start:
        return False
    value = number_value(number) if number else None
    if value is None or value < 0:
        return True
    return year <= start + int(value) // 12 + 3


def _one_book_of_other_number(volume: dict, *, fmt: str, number: str | None) -> bool:
    """0.42: ComicVine keeps most Epic Collections, omnibuses and Modern Era Epic Collections as series of ONE book
    ("Moon Knight Epic Collection: The Trial of Marc Spector", count_of_issues 1). Such a series is that one book,
    not the line: a collected volume with another number (v09) never joins it through the pin."""
    from .filename_parser import number_value

    if fmt not in ("tpb", "omnibus", "story_arc", "manga"):
        return False
    count = _int(volume.get("count_of_issues"))
    value = number_value(number) if number else None
    return count is not None and count <= 1 and value is not None and value != 1


def _pinned_issue_fits(cv: ComicVine, volume: dict, *, number: str | None, year: int | None) -> bool:
    """The year rule of ``pin_fits_run`` is only a guess: a slow or paused run (Saga #66 came out in 2023, eleven
    years after #1) passes it late. Asked only when the guess says no: the pinned run's own issue of that number
    decides (one lookup, cached), within a year of the file's year."""
    if not number or not year or not volume.get("id"):
        return False
    hit = cv.find_issue(volume["id"], number)
    if not hit:
        return False
    issue_year, _month = _date_parts(hit.get("cover_date") or hit.get("store_date"))
    return issue_year is not None and abs(issue_year - year) <= 1


def auto_match(cv: ComicVine, *, series: str, number: str | None, year: int | None,
               publisher: str | None, fmt: str, known_issue_id: int | None = None,
               manga_publishers: frozenset[str] = frozenset(), prefer_volume: int | None = None,
               pin_volume: int | None = None) -> CvMetadata | None:
    """``manga_publishers``: series keys of the manga publishers (setting), whose ComicVine "issues" are the
    tankobon volumes. ``prefer_volume``: the ComicVine series the other volumes of this series matched (a
    small bonus). ``pin_volume``: the ComicVine series the series already accepted into a library is linked to
    (its first accepted comic): used as it is, no search, when its name fits - volumes added later join the
    same edition (later volumes of a manga stay with its English publisher, not a translated run of the same name).
    A single issue is matched only where its year fits (SINGLE_YEAR_SLACK), and without a year only when one series
    fits better than the others: the rest waits for the AI's pick or a match by hand."""
    if known_issue_id:
        issue = cv.issue(known_issue_id)
        vol_id = (issue.get("volume") or {}).get("id")
        volume = cv.volume(vol_id) if vol_id else None
        return metadata_from_issue(issue, volume)

    if not series:
        return None
    collected = fmt in ("tpb", "omnibus", "story_arc")
    single = not collected and fmt != "manga"
    best = None
    if pin_volume:
        pinned = cv.volume(pin_volume)
        if pinned and _name_score(series, pinned.get("name") or "") >= 0.8 \
                and not _one_book_of_other_number(pinned, fmt=fmt, number=number) \
                and (pin_fits_run(pinned, year=year, number=number, fmt=fmt)
                     or _pinned_issue_fits(cv, pinned, number=number, year=year)):
            best = pinned
    found = best is None  # by the search, on the name: nobody has confirmed the series
    if found:
        candidates = cv.search_volumes(series)
        scored = sorted(
            ((score_volume(v, series=series, year=year, publisher=publisher, number=number, collected=collected,
                           volumes=collected or fmt == "manga")
              + (0.1 if prefer_volume and v.get("id") == prefer_volume else 0), v)
             for v in candidates),
            key=lambda t: -t[0],
        )
        if not scored:
            return None
        best_score, best = scored[0]
        if best_score < 0.85 or _name_score(series, best.get("name") or "") < 0.8:
            log.info("ComicVine: no confident volume for %r (best %.2f %r)", series, best_score, best.get("name"))
            return None
        if single and not year and len(scored) > 1 and best_score - scored[1][0] < 0.001:
            log.info("ComicVine: %r without a year fits several series equally", series)
            return None

    wanted = number or ("1" if fmt == "one_shot" else None)
    # "Saga Vol. 1 TPB" must not become "Saga #1": only look up the issue when the
    # volume itself is a collected-edition run on ComicVine.
    looks_collected = bool(_COLLECTED_RUN.search((best.get("name") or "") + " " + (best.get("deck") or "")))
    # A manga publisher's series lists the tankobon volumes as issues: "v01" in Dump (still a "tpb" before
    # the match names the publisher) is issue #1 there.
    manga_run = series_key((best.get("publisher") or {}).get("name") or "") in manga_publishers
    if collected and not looks_collected and not manga_run:
        wanted = None
    if wanted is not None:
        hit = cv.find_issue(best["id"], wanted)
        if hit:
            issue = cv.issue(hit["id"])
            issue_year, _ = _date_parts(issue.get("cover_date") or issue.get("store_date"))
            if collected and not manga_run and year and issue_year and abs(issue_year - year) > COLLECTED_YEAR_SLACK:
                # a 2007 TPB "Vol. 2" is not issue #2 of a 1990 series: no confident match at all
                log.info("ComicVine: %r %s (%s) does not fit issue #%s of %r (%s)", series, wanted, year, wanted,
                         best.get("name"), issue_year)
                return None
            if single and found and year and issue_year and abs(issue_year - year) > SINGLE_YEAR_SLACK \
                    and _int(best.get("start_year")) != year:
                log.info("ComicVine: %r %s (%s) is not issue #%s of %r (%s)", series, wanted, year, wanted,
                         best.get("name"), issue_year)
                return None
            return metadata_from_issue(issue, cv.volume(best["id"]))
        if single and found and not pin_fits_run(best, year=year, number=wanted, fmt=fmt):
            return None  # the series does not have this issue, and its years do not fit either
    # Collected editions without a matching issue -> volume-level info is still useful.
    return metadata_from_volume(cv.volume(best["id"]))
