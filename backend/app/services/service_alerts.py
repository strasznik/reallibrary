"""Problems of the external services the app talks to, for the admins' banner and Diagnostics.

Why: a provider can fail for hours (e.g. TLS "unexpected EOF") while the jobs quietly switch to another
model, and the only trace is a WARNING in the log. Every place that already notices a
failed call reports it here (``record_failure``), and a call that worked again reports ``record_ok``:

* AI providers: ``ai._ask`` and ``web_search.call`` (every call; ``ProviderUnavailable`` only), the provider a job or a
  request moved to (``note_fallback`` from ``ProviderChain._switch`` / ``ai._first_answer``);
* ComicVine: ``ComicVine._get`` (no connection, 5xx, a ban, ComicVine's rate limit, a rejected key);
* the ChatGPT sign-in: ``chatgpt._record_error`` / a refresh or sign-in that worked;
* the ISBN catalogues: ``isbn_lookup.pause`` (a source that refused or did not answer) / an answer;
* Whisper (video subtitles): ``video_subtitles.transcribe``.

One entry per service (``service_id``: ``ai:<provider id>``, ``comicvine``, ``chatgpt``, ``isbn:<source>``,
``whisper``) holds one "episode": the first and the last failure (epoch seconds, UTC), how many failures since the
first, of which kinds, the last message (sanitized: no key, token or query string), when the service answered again
(``recovered_at``) and when an admin acknowledged it (``acked_at``). An episode is listed (Diagnostics) while it is not
acknowledged and either still fails (0.90: however old: a service nobody called again is not well again) or its last
failure is younger than ``WINDOW``; it stays listed as recovered after the service works again, so a night-time burst
is still there in the morning. A failure after an acknowledgement (or after ``WINDOW`` once recovered) opens a new
episode. 0.90: the admins' banner shows an episode only once it is worth it (``banner``): BANNER_STREAK
failures in a row, or failures without a success between them spanning BANNER_AFTER; a single blip stays a Diagnostics
row.

Kept in memory and in the setting ``_service_alerts`` (survives a restart). Saving runs in a short-lived thread a
moment later (``SAVE_DELAY``), never in the caller's thread: a caller may hold a SQLite write transaction (the ISBN
lookup pauses a source while a job's session is open), and a second write from the same thread would wait for
itself. A success costs a dictionary lookup unless it ends a failure. Nothing here ever raises into the caller.
"""

import logging
import re
import threading
import time

log = logging.getLogger(__name__)

SETTING = "_service_alerts"
WINDOW = 24 * 3600  # a recovered, unacknowledged episode is shown while its last failure is younger than this
KEEP = 7 * 24 * 3600  # recovered or acknowledged entries whose last failure is older are dropped when saved
BANNER_STREAK = 3  # 0.90: failures in a row (no success between) that put an episode on the banner
BANNER_AFTER = 10 * 60  # 0.90: ... or seconds an episode keeps failing without a success
STALE_AFTER = 3600  # 0.90: a failing episode whose last call is older: "no call since" (``stale``)
SAVE_DELAY = 2.0  # seconds: failures in a burst are saved together
MAX_MESSAGE = 300

# what went wrong; the banner words them ("connection errors", "key rejected", ...)
CONNECT, TLS, TIMEOUT, AUTH, RATE_LIMIT, SERVER, OTHER = "connect", "tls", "timeout", "auth", "rate_limit", "server", \
    "other"
KINDS = (CONNECT, TLS, TIMEOUT, AUTH, RATE_LIMIT, SERVER, OTHER)

_lock = threading.RLock()
_flush_lock = threading.Lock()  # 0.90: one flush at a time, so an older snapshot never overwrites a newer one
_state: dict[str, dict] = {}
_loaded = False
_timer: threading.Timer | None = None
_dirty = False

# --- sanitizing ------------------------------------------------------------------------------------------------------

_SECRET_PATTERNS = (
    (re.compile(r"(https?://[^\s?#'\"<>]+)\?[^\s'\"<>]*", re.IGNORECASE), r"\1?…"),  # a whole query string
    (re.compile(r"(bearer\s+)[^\s,;'\"]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"((?:api[-_]?key|access[-_]?token|refresh[-_]?token|token|key|secret|password)"
                r"[\"']?\s*[:=]\s*[\"']?)[^\s,;&'\"}]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{8,}"), "***"),  # OpenAI / Anthropic style keys
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.?[A-Za-z0-9_-]*"), "***"),  # a JWT
    (re.compile(r"\b[A-Za-z0-9_-]{32,}\b"), "***"),  # any other long token-like run (hex or base64 keys)
)


def sanitize(message) -> str:
    """The text an alert may keep: one line, no key, token or query string, at most MAX_MESSAGE characters."""
    try:
        from ..logs import redact

        text = " ".join(str(message or "").split())
        text = redact(text)
        for rx, repl in _SECRET_PATTERNS:
            text = rx.sub(repl, text)
        return text[:MAX_MESSAGE]
    except Exception:  # noqa: BLE001 - never raise into the caller
        return ""


# --- classifying -----------------------------------------------------------------------------------------------------

_STATUS = re.compile(r"\b(?:HTTP|error|status|answered|failed)\s*\(?(\d{3})\b", re.IGNORECASE)


def classify(error) -> str:
    """The kind of a failure from an exception (its chain of causes first: httpx / ssl / socket errors) or a text."""
    try:
        seen = 0
        exc = error if isinstance(error, BaseException) else None
        while exc is not None and seen < 6:
            kind = _kind_of_exception(exc)
            if kind:
                return kind
            exc = exc.__cause__ or exc.__context__
            seen += 1
        return _kind_of_text(str(error or ""))
    except Exception:  # noqa: BLE001
        return OTHER


def _kind_of_exception(exc: BaseException) -> str | None:
    import ssl

    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx is a dependency
        httpx = None
    status = getattr(getattr(exc, "response", None), "status_code", None) or getattr(exc, "status_code", None)
    if isinstance(status, int) and status >= 400:
        return _kind_of_status(status)
    if isinstance(exc, ssl.SSLError):
        return TLS
    if httpx is not None:
        if isinstance(exc, httpx.TimeoutException):
            return TIMEOUT
        if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, httpx.RemoteProtocolError)):
            return TLS if "ssl" in str(exc).lower() else CONNECT
    if isinstance(exc, TimeoutError):
        return TIMEOUT
    if isinstance(exc, ConnectionError):
        return CONNECT
    return None


def _kind_of_status(status: int) -> str:
    if status in (401, 403):
        return AUTH
    if status in (420, 429):
        return RATE_LIMIT
    if status >= 500:
        return SERVER
    return OTHER


# 0.90: whole words, not substrings ("classless" is no TLS, "keyboard" no key)
_TEXT_KINDS = (
    (TLS, re.compile(r"\b(?:ssl|tls)(?:v\d|error|_|\b)|\bcertificate", re.IGNORECASE)),
    (TIMEOUT, re.compile(r"\btimed out\b|\btime-?outs?\b|(?:read|connect|write|pool)timeout\b|\bdid not finish\b",
                         re.IGNORECASE)),
    (AUTH, re.compile(r"\brejected\b|\bno access\b|\brefused the api key\b|\brevoked\b|\bexpired\b|\bsign in again\b"
                      r"|\binvalid\b.*\bkey\b|\bkey\b.*\binvalid\b", re.IGNORECASE)),
    (RATE_LIMIT, re.compile(r"\brate[- ]?limit|\bquota\b|\bblocked\b|\btoo many\b", re.IGNORECASE)),
    (CONNECT, re.compile(r"\bcannot reach\b|\bnot reachable\b|\bdid not answer\b|\bcannot connect\b|\bno answer\b"
                         r"|\b(?:dis)?connect(?:ion|ed|error|s)?\b", re.IGNORECASE)),
)


def _kind_of_text(text: str) -> str:
    """0.90: an HTTP status in the text decides first (an auth, rate limit or server status), then whole
    words."""
    if (m := _STATUS.search(text)) is not None and (kind := _kind_of_status(int(m.group(1)))) != OTHER:
        return kind
    for kind, rx in _TEXT_KINDS:
        if rx.search(text):
            return kind
    return OTHER


# --- state -----------------------------------------------------------------------------------------------------------

def _load() -> None:
    """The episodes stored before a restart (read once; best effort, tried again on the next call)."""
    global _loaded
    if _loaded:
        return
    try:
        from .. import settings_store

        stored = settings_store.read(SETTING) or {}
    except Exception:  # noqa: BLE001 - no database yet (or busy): the next call reads it
        return
    _loaded = True
    if isinstance(stored, dict):
        for sid, entry in stored.items():
            if isinstance(entry, dict) and isinstance(sid, str) and sid not in _state:
                _state[sid] = entry


def _save_later() -> None:
    """Saves the state in a moment, in its own thread (callers may hold a write transaction)."""
    global _timer, _dirty
    _dirty = True
    if _timer is not None:
        return
    _timer = threading.Timer(SAVE_DELAY, flush)
    _timer.daemon = True
    _timer.start()


def flush() -> None:
    """Writes the state to the setting now (the timer's job; tests and acknowledgements call it directly). 0.90: flushes run one at a time (``_flush_lock``), the snapshot taken inside: the timer's older snapshot can no
    longer be written after an acknowledgement's newer one (an ack lost across a restart)."""
    global _timer, _dirty
    with _flush_lock:
        with _lock:
            _timer = None
            if not _dirty:
                return
            now = time.time()
            for sid in [s for s, e in _state.items() if now - float(e.get("last_at") or 0) > KEEP
                        and (e.get("recovered_at") or e.get("acked_at"))]:
                _state.pop(sid, None)
            snapshot = {sid: dict(e, kinds=dict(e.get("kinds") or {})) for sid, e in _state.items()}
            _dirty = False
        try:
            from .. import settings_store
            from ..db import session_scope

            with session_scope() as db:
                settings_store.set_setting(db, SETTING, snapshot)
        except Exception as exc:  # noqa: BLE001 - kept in memory; the next change saves again
            with _lock:
                _dirty = True
            log.warning("Service alerts not saved: %s", exc)


def _open(entry: dict | None, now: float) -> bool:
    """The entry is a running episode a new failure adds to and that is listed: not acknowledged, and still failing
    (0.90: however old) or its last failure not older than WINDOW."""
    return bool(entry) and not entry.get("acked_at") and (
        not entry.get("recovered_at") or now - float(entry.get("last_at") or 0) <= WINDOW)


def _failing_since(entry: dict) -> float:
    return float(entry.get("failing_since") or entry.get("first_at") or 0)


def _alerted(entry: dict) -> bool:
    """0.90: the episode has earned the banner (stored entries of 0.89 have no flag: by their count)."""
    if "alerted" in entry:
        return bool(entry["alerted"])
    return int(entry.get("count") or 0) >= BANNER_STREAK


def on_banner(entry: dict, now: float) -> bool:
    """0.90: BANNER_STREAK failures in a row, or failures without a success between them that span
    BANNER_AFTER (a lasting fault; one blip followed by no call at all is no evidence of one). Once earned, the
    banner keeps the episode (also as "recovered") until it is acknowledged."""
    return _alerted(entry)


def record_failure(service_id: str, label: str, kind: str, message, *, fallback: str | None = None) -> None:
    """A call to ``service_id`` failed (``kind`` one of KINDS; ``message`` is sanitized here). Never raises."""
    try:
        now = time.time()
        kind = kind if kind in KINDS else OTHER
        text = sanitize(message)
        with _lock:
            _load()
            entry = _state.get(service_id)
            new = not _open(entry, now)
            if new:
                entry = {"first_at": now, "count": 0, "kinds": {}, "acked_at": None, "fallback": None,
                         "streak": 0, "failing_since": now, "alerted": False}
                _state[service_id] = entry
            elif entry.get("recovered_at"):  # failing again after a success: a new run of failures
                entry["alerted"] = _alerted(entry)
                entry["streak"], entry["failing_since"] = 0, now
            entry["label"] = str(label or service_id)[:120]
            entry["count"] = int(entry.get("count") or 0) + 1
            entry["streak"] = int(entry.get("streak") or 0) + 1
            if entry["streak"] >= BANNER_STREAK or now - _failing_since(entry) >= BANNER_AFTER:
                entry["alerted"] = True
            entry["kinds"] = dict(entry.get("kinds") or {})
            entry["kinds"][kind] = int(entry["kinds"].get(kind) or 0) + 1
            entry["kind"], entry["message"], entry["last_at"], entry["recovered_at"] = kind, text, now, None
            if fallback:
                entry["fallback"] = str(fallback)[:120]
            _save_later()
        if new:
            log.info("Service alert: %s (%s): %s", label or service_id, kind, text)
    except Exception:  # noqa: BLE001 - an alert must never break the call that failed
        log.exception("Service alert not recorded for %s", service_id)


def note_fallback(service_id: str, fallback: str) -> None:
    """The work of ``service_id`` moved to ``fallback`` (another AI provider): shown with its running episode."""
    try:
        with _lock:
            _load()
            entry = _state.get(service_id)
            if _open(entry, time.time()) and entry.get("fallback") != fallback:
                entry["fallback"] = str(fallback)[:120]
                _save_later()
    except Exception:  # noqa: BLE001
        log.exception("Service alert fallback not noted for %s", service_id)


def record_ok(service_id: str) -> None:
    """A call to ``service_id`` worked: a running failure is marked recovered (kept until acknowledged). Costs a
    dictionary lookup unless it changes something. Never raises."""
    try:
        if _loaded:
            entry = _state.get(service_id)
            if entry is None or entry.get("recovered_at") or entry.get("acked_at"):
                return
        with _lock:
            _load()
            entry = _state.get(service_id)
            if entry is None or entry.get("recovered_at") or entry.get("acked_at"):
                return
            now = time.time()
            entry["alerted"] = _alerted(entry)  # 0.90: a stored 0.89 entry gets its flag
            entry["recovered_at"], entry["streak"] = now, 0
            _save_later()
        log.info("Service alert: %s works again", entry.get("label") or service_id)
    except Exception:  # noqa: BLE001
        log.exception("Service alert recovery not recorded for %s", service_id)


def forget(service_id: str) -> None:
    """Drops a service's entry (its configuration was removed)."""
    try:
        with _lock:
            _load()
            if _state.pop(service_id, None) is not None:
                _save_later()
    except Exception:  # noqa: BLE001
        log.exception("Service alert not forgotten for %s", service_id)


def group_of(service_id: str) -> str:
    """ai | comicvine | chatgpt | isbn | whisper | the id itself: the banner names the service by it."""
    return service_id.split(":", 1)[0]


def active(now: float | None = None, *, banner: bool = False) -> list[dict]:
    """The alerts to list: not acknowledged, still failing or last failure within WINDOW; newest first. ``state`` is
    "failing" or "recovered". Times are epoch seconds (UTC). 0.90: ``banner`` (each alert's flag, ``on_banner``) and,
    with ``banner=True``, only those (the admins' banner; Diagnostics lists them all); ``stale``: still failing and
    not called for STALE_AFTER ("no call since")."""
    try:
        now = time.time() if now is None else now
        with _lock:
            _load()
            items = [(sid, dict(e, kinds=dict(e.get("kinds") or {}))) for sid, e in _state.items() if _open(e, now)]
        out = []
        for sid, e in items:
            shown = on_banner(e, now)
            if banner and not shown:
                continue
            out.append({
                "id": sid, "group": group_of(sid), "label": e.get("label") or sid, "kind": e.get("kind") or OTHER,
                "kinds": e["kinds"], "count": int(e.get("count") or 0), "message": e.get("message") or "",
                "first_at": e.get("first_at"), "last_at": e.get("last_at"), "recovered_at": e.get("recovered_at"),
                "fallback": e.get("fallback"), "state": "recovered" if e.get("recovered_at") else "failing",
                "banner": shown,
                "stale": not e.get("recovered_at") and now - float(e.get("last_at") or 0) >= STALE_AFTER,
            })
        out.sort(key=lambda a: float(a["last_at"] or 0), reverse=True)
        return out
    except Exception:  # noqa: BLE001
        log.exception("Service alerts could not be listed")
        return []


def acknowledge(service_id: str | None = None) -> int:
    """An admin saw the alert of ``service_id`` (None: every alert on the banner, 0.90: not the blips listed in
    Diagnostics only). Saved at once. Returns how many."""
    global _dirty
    now = time.time()
    with _lock:
        _load()
        hit = [sid for sid, e in _state.items() if _open(e, now)
               and (sid == service_id if service_id is not None else on_banner(e, now))]
        for sid in hit:
            _state[sid]["acked_at"] = now
        if hit:
            _dirty = True
    if hit:
        flush()
    return len(hit)


def reset(*, loaded: bool = True) -> None:
    """Tests: an empty state (``loaded=False``: read the stored copy again on the next call)."""
    global _loaded, _timer, _dirty
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer, _dirty = None, False
        _state.clear()
        _loaded = loaded


# --- the services' own wording ---------------------------------------------------------------------------------------

def ai_service(settings: dict) -> tuple[str, str] | None:
    """(service id, label) of the AI provider of these settings (services/settings_store.provider_settings), or
    None when there is none to report (AI not set up)."""
    kind = str(settings.get("ai_provider") or "")
    if not kind or kind == "off":
        return None
    pid = str(settings.get("_provider_id") or kind)
    from ..settings_store import AI_KINDS

    return f"ai:{pid}", str(settings.get("_provider_label") or AI_KINDS.get(kind, kind))


def ai_failure(settings: dict, exc: BaseException) -> None:
    """``ai._ask`` / ``web_search.call``: the provider of ``settings`` could not answer (ProviderUnavailable)."""
    try:
        service = ai_service(settings)
        if service is None or str(exc).startswith("AI is not configured"):
            return
        record_failure(service[0], service[1], classify(exc), str(exc))
    except Exception:  # noqa: BLE001
        log.exception("AI service alert not recorded")


def ai_ok(settings: dict) -> None:
    try:
        service = ai_service(settings)
        if service is not None:
            record_ok(service[0])
    except Exception:  # noqa: BLE001
        pass


def ai_fallback(settings: dict, to_settings: dict) -> None:
    """A job or a request moved from the provider of ``settings`` to the one of ``to_settings``."""
    try:
        service, target = ai_service(settings), ai_service(to_settings)
        if service is not None and target is not None:
            note_fallback(service[0], target[1])
    except Exception:  # noqa: BLE001
        pass


def isbn_paused(source: str, label: str, why: str, seconds: float) -> None:
    """``isbn_lookup.pause``: the catalogue ``source`` refused or did not answer and is not asked for a while."""
    try:
        record_failure(f"isbn:{source}", label, classify(why), f"{why}; paused for {int(seconds // 60)} min")
    except Exception:  # noqa: BLE001
        pass
