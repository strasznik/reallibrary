"""0.56: a book's metadata by its ISBN from free online catalogues, without API keys.

Sources (each checked by a real request before it was written):

* **Open Library** (``openlibrary``): ``/api/books?bibkeys=ISBN:<isbn>&jscmd=data`` (authors, publisher, date, pages,
  subjects, cover), ``/isbn/<isbn>.json`` (the edition: series, language, description, work) and, when the edition
  has no description, the work's ``/works/<id>.json``. Terms (openlibrary.org/developers/api): identify the
  application with a User-Agent, cache the answers, 1 request a second without a contact address (3 with one), no
  bulk harvesting. Covers come from the ``covers.openlibrary.org/b/id/<id>-L.jpg`` address the answer names (the
  by-ISBN cover address has a stricter limit of its own).
* **Google Books** (``google``): ``/books/v1/volumes?q=isbn:<isbn>``. Without a key Google answers from a shared
  anonymous quota that can be exhausted: keyless requests may get HTTP 429 "Queries per day" (quota 0). An API key of the user's own Google Cloud project
  (setting ``google_books_api_key``, Admin -> Metadata and AI -> Online catalogues) is added as ``&key=`` when set;
  empty = 0.90: Google is not asked at all (outcome "skipped"; it was asked and refused every time, and the
  items never settled). The key is a secret like the ComicVine key: never sent to the browser (only
  ``_set`` / ``_hint``), never in a log line (``logs.redact`` masks ``&key=``; ``_request`` drops the httpx exception
  that names the address), never in an error text, never in ``isbn_meta_json`` (``_no_key`` on every stored address).
  A 429/403 still pauses the source for ``PAUSE_LIMITED`` (a day), with or without a key; saving another key ends that
  pause and asks the books again that missed only Google's answer (``key_saved``). It never decides alone (its result
  is checked to carry the asked ISBN). The hit rate with a key was not measured when this was written.
* **Biblioteka Narodowa** (``bn``): ``data.bn.org.pl/api/institutions/bibs.json?isbnIssn=<isbn>`` (the National
  Library's own catalogue, licence CC0 1.0, data.bn.org.pl/docs/bibs; no rate limit is documented, so it is asked as
  politely as Open Library). MARC fields are read (020 ISBN, 100 author, 245 title, 260/264 publisher, 300 pages,
  008 language, 490/800/830 series and volume, 650/655 subjects in Polish, 520 summary). Asked only for a Polish
  ISBN (978-83) or a book whose language is Polish. A record counts only when its 020$a (not $z, a cancelled or a
  set ISBN) is the asked ISBN.

The same lookup for comics and manga with an ISBN (mostly TPBs) and an ISSN lookup of magazines
in the National Library, see ``item_kind``, ``COMIC_FIELDS`` and ``MAGAZINE_FIELDS`` below.

Politeness: one request at a time per source with ``MIN_INTERVAL`` seconds between two, a real User-Agent, answers
cached in ``isbn_cache`` (``HIT_TTL`` / ``MISS_TTL``; errors are not cached), a source that refuses (429, 403, no
connection) pauses for ``PAUSE_ERROR`` / ``PAUSE_LIMITED`` (setting ``_isbn_pause``, survives a restart) and is
not asked meanwhile. A server error or a timeout for one ISBN may speak of that ISBN only: the source pauses when it
fails for two different ones in a row (``_failed``), and an item a source had no answer for is asked last the next time
(``waiting_ids``). A source is asked only when the book has a field left to fill (``wanted``).

Whose record: one that speaks of another book fills nothing (``isbn_match.against``; the note keeps its title, ``other``), an
ISBN the user typed is not doubted. When every source answered and none knows the item's ISBN, up to ``MAX_ALTERNATES`` of
its other ISBNs are asked, the print edition's first, each once ever; ``record_isbn`` in the note is the one the records are
of. When the item gets another ISBN, what the old one's records filled is emptied (``isbn_changed``, ``filled_by_record``).

What is filled (``apply``; never a field the user edited, never over a value that is there): description, year,
publisher, language (also over one that is only a guess: ``language.replaceable``), subjects as tags
(``subject_tags``: only names of existing tags or of ``subjects_table``, through
``book_types.add_ai_tags``: never an ignored tag, at most 5, none after the user's tag edit), authors and the cycle
with its volume (0.56 part 1's ``book_authors.set_book_authors`` and ``book_cycles.set_from_source``; a series named without a
volume is mostly a publisher's line: ``cycle_of``), the printed page count (``print_pages``, one that can be the item's:
``page_count``; the file's own ``page_count`` is what the reader uses and stays) and the cover
(``cover_wanted``/``cover_better``: only over a placeholder or a clearly worse file cover, never over a cover the user chose;
the file's own cover stays in the file, "Use the file's cover" brings it back). Every filled field records its source in ``isbn_meta_json``.
"""

import io
import json
import logging
import re
import threading
import time
import unicodedata
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import APP_NAME, APP_VERSION, REPO_URL, get_config
from ..models import Comic, IsbnCache, Library, Series, utcnow
from . import series_rules, service_alerts

log = logging.getLogger(__name__)

JOB = "isbn_lookup"
SETTING_AUTO = "isbn_lookup_auto"
SETTING_PAUSE = "_isbn_pause"
SETTING_AT = "_isbn_lookup_at"

LABELS = {"openlibrary": "Open Library", "google": "Google Books", "bn": "Biblioteka Narodowa"}
SOURCES = tuple(LABELS)
ONLINE_COVERS = frozenset({"openlibrary", "google"})
FOUND, NONE, SKIPPED = "found", "none", "skipped"

USER_AGENT = f"{APP_NAME}/{APP_VERSION} (self-hosted book library; {REPO_URL})"
TIMEOUT = 15.0
MIN_INTERVAL = {"openlibrary": 1.2, "google": 2.0, "bn": 1.2}
HIT_TTL = timedelta(days=30)
MISS_TTL = timedelta(days=7)
MAX_ALTERNATES = 2  # other ISBNs of an item asked when no source knows its own
PAUSE_ERROR = 3600  # a source that did not answer (connection, 5xx): an hour
PAUSE_LIMITED = 86400  # a source that refused (429, 403): a day
# 0.90: one blip of Open Library (no answer, 5xx) paused it for an hour and showed the admins' banner: it is
# asked once more, RETRY_PAUSE seconds later, before that pause
RETRIES = {"openlibrary": 1}
RETRY_PAUSE = 3.0
MAX_COVER = 5 * 1024 * 1024
MAX_DESCRIPTION = 5000
EVERY = 3600  # the scheduler queues the background pass at most once an hour
# a file cover is "worse" when its shorter side is below this; the online one must have twice the pixels
WORSE_SIDE = 300
MIN_ONLINE_HEIGHT = 300

# Tests put an httpx.MockTransport here (no network in tests).
TRANSPORT: httpx.BaseTransport | None = None


class Unavailable(Exception):
    """The source cannot be asked now (paused, refused, no answer): nothing is cached, the book waits."""


class Paused(Unavailable):
    """The source is paused (``pause``): not asked at all. Logged once per run, not once per book."""


# --- the HTTP side: throttle, pause, cache -----------------------------------------------------------------------

_locks = {s: threading.Lock() for s in SOURCES}
_last: dict[str, float] = {}
_paused: dict[str, float] = {}
_failing: dict[str, str] = {}  # source -> the question it failed on, until it answers another one (``_failed``)
_pause_loaded = False
_pause_lock = threading.Lock()


def _client() -> httpx.Client:
    return httpx.Client(transport=TRANSPORT, timeout=TIMEOUT, follow_redirects=True,
                        headers={"User-Agent": USER_AGENT, "Accept": "application/json"})


def _load_pauses() -> None:
    global _pause_loaded
    if _pause_loaded:
        return
    from ..db import session_scope
    from ..settings_store import get_setting

    try:
        with session_scope() as db:
            stored = get_setting(db, SETTING_PAUSE) or {}
        for source, until in (stored.items() if isinstance(stored, dict) else []):
            if source in SOURCES and isinstance(until, (int, float)):
                _paused[source] = max(_paused.get(source, 0.0), float(until))
    except Exception:  # noqa: BLE001 - a broken stored value: no pause from it
        log.exception("ISBN lookup: cannot read the stored pauses")
    _pause_loaded = True


def paused_until(source: str) -> float:
    with _pause_lock:
        _load_pauses()
        until = _paused.get(source, 0.0)
    return until if until > time.time() else 0.0


def pause(source: str, seconds: float, why: str) -> None:
    from ..db import session_scope
    from ..settings_store import set_setting

    until = time.time() + seconds
    with _pause_lock:
        _load_pauses()
        _paused[source] = max(_paused.get(source, 0.0), until)
        stored = {s: u for s, u in _paused.items() if u > time.time()}
    log.warning("ISBN lookup: %s paused for %d min (%s)", LABELS.get(source, source), seconds // 60, why)
    # the admins' banner; keyless Google refuses every request (quota 0): expected, not an alert
    if source != "google" or _google_key():
        service_alerts.isbn_paused(source, LABELS.get(source, source), why, seconds)
    try:
        with session_scope() as db:
            set_setting(db, SETTING_PAUSE, stored)
    except Exception:  # noqa: BLE001 - the pause still holds in memory
        log.exception("ISBN lookup: cannot store the pause")


def clear_pause(source: str) -> None:
    """Ends a source's pause (memory and the stored setting): the user saved a new key for it."""
    from ..db import session_scope
    from ..settings_store import set_setting

    with _pause_lock:
        _load_pauses()
        _paused.pop(source, None)
        stored = {s: u for s, u in _paused.items() if u > time.time()}
    try:
        with session_scope() as db:
            set_setting(db, SETTING_PAUSE, stored)
    except Exception:  # noqa: BLE001
        log.exception("ISBN lookup: cannot store the pauses")


def key_saved(db: Session) -> int:
    """The user saved another Google Books key: Google's pause ends, and items whose last lookup got
    every answer but Google's (it refused: no key, quota 0; 0.90: or it was skipped, keyless) are asked again by the
    next run (the other catalogues' answers come from the cache, so only Google is asked; a catalogue description
    rejected or offered before is not proposed again: ``_proposed_before``). Returns how many wait again. The caller
    commits."""
    from sqlalchemy import or_, update

    clear_pause("google")
    res = db.execute(update(Comic).where(Comic.isbn_lookup.is_not(None),
                                         or_(Comic.isbn_meta_json.like('%"google": "unavailable"%'),
                                             Comic.isbn_meta_json.like('%"google": "skipped"%')))
                     .values(isbn_lookup=None))
    return res.rowcount or 0


def reset_state() -> None:
    """Tests: no pause, no throttle wait carried from one test to the next."""
    global _pause_loaded
    with _pause_lock:
        _paused.clear()
        _failing.clear()
        _last.clear()
        _pause_loaded = True


_ISBN_IN_URL = re.compile(r"97[89][0-9]{10}")


def _failed(source: str, url: str, why: str) -> None:
    """``source`` has no answer to this one question (a server error, a timeout): it is paused only when the question
    it failed on before was another one. Otherwise one ISBN a catalogue always fails on would keep every later book from
    being asked there."""
    m = _ISBN_IN_URL.search(url)
    question = m.group() if m else url  # one lookup asks several addresses about one ISBN
    if _failing.setdefault(source, question) != question:
        pause(source, PAUSE_ERROR, why)


def _request(source: str, url: str, *, binary: bool = False):
    """One GET to ``source``: throttled (one at a time, ``MIN_INTERVAL`` apart), paused sources not asked.
    Returns the JSON (or the bytes), None for a 404; ``Unavailable`` for the rest."""
    if paused_until(source):
        raise Paused(f"{LABELS[source]} is paused")
    with _locks[source]:
        wait = MIN_INTERVAL[source] - (time.monotonic() - _last.get(source, -1e9))
        if wait > 0 and TRANSPORT is None:
            time.sleep(wait)
        _last[source] = time.monotonic()
        for attempt in range(1 + RETRIES.get(source, 0)):
            if attempt:  # 0.90: a passing fault of Open Library is asked once more before the hour's pause
                if TRANSPORT is None:
                    time.sleep(RETRY_PAUSE)
                _last[source] = time.monotonic()
            try:
                with _client() as client:
                    resp = client.get(url)
            except httpx.HTTPError as exc:
                if attempt < RETRIES.get(source, 0):
                    log.info("ISBN lookup: %s did not answer (%s); asking once more", LABELS[source],
                             exc.__class__.__name__)
                    continue
                why = f"no answer: {exc.__class__.__name__}"
                if isinstance(exc, httpx.ReadTimeout):  # it is there, but this question took too long
                    _failed(source, url, why)
                else:
                    pause(source, PAUSE_ERROR, why)
                # not chained: an httpx error's text can name the address, and Google's carries the user's key
                raise Unavailable(f"{LABELS[source]} did not answer ({exc.__class__.__name__})") from None
            if resp.status_code >= 500 and attempt < RETRIES.get(source, 0):
                log.info("ISBN lookup: %s answered HTTP %d; asking once more", LABELS[source], resp.status_code)
                continue
            break
    if (resp.status_code < 400 or resp.status_code == 404) and not _ISBN_IN_URL.search(url):
        _failing.pop(source, None)  # for an ISBN: once all its addresses are answered (``record``)
    if resp.status_code == 404:
        return None
    if resp.status_code in (403, 429):
        pause(source, PAUSE_LIMITED, f"HTTP {resp.status_code}")
        raise Unavailable(f"{LABELS[source]} refused the request (HTTP {resp.status_code})")
    if source == "google" and resp.status_code == 400 and key_invalid(resp):
        # 0.90: Google answers a wrong key with HTTP 400 API_KEY_INVALID: the key was rejected (an auth alert), and
        # nothing is asked with it again for a day unless another key is saved (``key_saved`` ends the pause)
        pause(source, PAUSE_LIMITED, "HTTP 400 API_KEY_INVALID: the key was rejected")
        raise Unavailable(f"{LABELS[source]} rejected the API key (HTTP 400)")
    if resp.status_code >= 400:
        _failed(source, url, f"HTTP {resp.status_code}")
        raise Unavailable(f"{LABELS[source]} answered HTTP {resp.status_code}")
    service_alerts.record_ok(f"isbn:{source}")  # it answered (a dictionary lookup unless it recovered)
    if binary:
        if len(resp.content) > MAX_COVER:
            return None
        return resp.content
    try:
        return resp.json()
    except ValueError:
        raise Unavailable(f"{LABELS[source]} sent no JSON") from None


def key_invalid(resp: httpx.Response) -> bool:
    """0.90: Google's answer to a wrong API key (HTTP 400 with reason API_KEY_INVALID / keyInvalid)."""
    text = resp.text or ""
    return "API_KEY_INVALID" in text or "keyInvalid" in text or "API key not valid" in text


TEST_ISBN = "9780140328721"  # a book every catalogue knows (Roald Dahl, Fantastic Mr Fox)


def test_google_key(key: str) -> tuple[bool, str, str]:
    """0.90: the admin's "Test key": ONE request to Google Books with ``key`` (not throttled away, never
    paused by its answer, never cached). Returns (ok, kind, message): kind "ok", "auth" (the key was rejected, or the
    Books API is not switched on for its project), "rate_limit", "server" or "connect". Never names the key."""
    from urllib.parse import quote

    key = (key or "").strip()
    if not key:
        return False, "auth", "No Google Books key is set"
    url = f"https://www.googleapis.com/books/v1/volumes?q=isbn:{TEST_ISBN}&maxResults=1&key={quote(key, safe='')}"
    with _locks["google"]:
        wait = MIN_INTERVAL["google"] - (time.monotonic() - _last.get("google", -1e9))
        if wait > 0 and TRANSPORT is None:
            time.sleep(wait)
        _last["google"] = time.monotonic()
        try:
            with _client() as client:
                resp = client.get(url)
        except httpx.HTTPError as exc:  # not chained: its text names the address with the key
            return False, "connect", f"Google Books did not answer ({exc.__class__.__name__})"
    if resp.status_code == 200:
        return True, "ok", "The Google Books key works"
    if resp.status_code == 400 and key_invalid(resp):
        return False, "auth", "Google rejected the key (API_KEY_INVALID)"
    if resp.status_code in (401, 403):
        return False, "auth", f"Google refused the key: is the Books API switched on for its project? (HTTP {resp.status_code})"
    if resp.status_code == 429:
        return False, "rate_limit", "The key's daily quota is used up (HTTP 429)"
    return False, "server" if resp.status_code >= 500 else "other", f"Google Books answered HTTP {resp.status_code}"


def source_states(db: Session) -> list[dict]:
    """0.90: per catalogue for the admin panel and Diagnostics: "ok", "paused" (until when) or "skipped"
    (keyless Google, never asked), and how many items wait for it (not settled, their last lookup missed its
    answer). One count per catalogue."""
    from sqlalchemy import func

    key = _google_key()
    out = []
    for source in SOURCES:
        until = paused_until(source)
        waiting = db.scalar(select(func.count(Comic.id)).where(
            Comic.isbn_lookup.is_(None), Comic.isbn_meta_json.like(f'%"{source}": "unavailable"%'))) or 0
        state = "skipped" if source == "google" and not key else "paused" if until else "ok"
        out.append({"source": source, "label": LABELS[source], "state": state, "paused_until": until or None,
                    "waiting": int(waiting)})
    return out


def _cached(db: Session, key: str):
    row = db.get(IsbnCache, key)
    if row is None:
        return None
    try:
        payload = json.loads(row.payload)
    except ValueError:
        return None
    ttl = MISS_TTL if payload.get("none") else HIT_TTL
    return payload if row.fetched_at and utcnow() - row.fetched_at < ttl else None


def _store(key: str, payload: dict) -> None:
    """In a session of its own (a short write: the job's session holds no write while it asks)."""
    from ..db import session_scope

    with session_scope() as db:
        row = db.get(IsbnCache, key)
        if row is None:
            db.add(IsbnCache(key=key, payload=json.dumps(payload, ensure_ascii=False), fetched_at=utcnow()))
        else:
            row.payload, row.fetched_at = json.dumps(payload, ensure_ascii=False), utcnow()


def record(db: Session, source: str, isbn: str, *, fresh: bool = False) -> dict | None:
    """The normalised record of ``source`` for ``isbn`` (an ISBN-13, or a magazine's ISSN "NNNN-NNNC":
    the National Library's serial record) (cache first; ``fresh``: ask again), None when the source does not know
    it. ``Unavailable`` when it cannot be asked now."""
    key = f"{source}:{isbn}"
    if not fresh and (hit := _cached(db, key)) is not None:
        return None if hit.get("none") else hit
    if is_issn(isbn):
        if source not in ISSN_FETCHERS:
            return None
        found = ISSN_FETCHERS[source](isbn)
    else:
        found = FETCHERS[source](isbn)
    _failing.pop(source, None)
    _store(key, found if found else {"none": True})
    return found or None


# --- normalising the answers -------------------------------------------------------------------------------------

_YEAR = re.compile(r"(1[5-9]\d\d|20\d\d)")
_TAGS = re.compile(r"<[^<>]+>")
MAX_SERIES = 300  # characters of a series statement that are read


def _clean(text) -> str:
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFC", text)  # Open Library sends "z" + a combining dot for "ż"
    return " ".join(_TAGS.sub(" ", text).split()).strip(" /:;,.")


def _year(text) -> int | None:
    m = _YEAR.search(str(text or ""))
    return int(m.group(1)) if m else None


@lru_cache(maxsize=1)
def _series_no() -> re.Pattern:
    from .isbn_pages import volume_marks

    return re.compile(rf"(?P<name>.+?)(?:\s?(?P<sep>[;,#(\[])\s?|\s)(?:(?P<mark>{volume_marks()})\b\.?\s?)?#?\s?"
                      rf"(?P<number>[0-9]{{1,3}}(?:\.[0-9])?|[ivxl]{{1,6}})\s?[)\]]?", re.IGNORECASE)


def split_series(text: str | None) -> tuple[str | None, str | None]:
    """A series statement of a catalogue as (name, volume): "Wiedźmin ; 1", "Foundation, #2", "Saga (t. 3)", "Discworld -
    Book 4", "Berlin Library, Bd. 12", "Harbor Tales, Part VIII". A number counts after a separator or a volume's word
    (``app/data/isbn_words.json`` ``volume_marks``), a Roman one only after the word. Otherwise (name, None)."""
    from .books import roman_or_int

    text = _clean(text)
    if not text:
        return None, None
    m = _series_no().fullmatch(text) if len(text) <= MAX_SERIES else None
    name = m["name"].strip(" ,;:(-–") if m else ""
    if not name or not (m["sep"] or m["mark"]):
        return text, None
    if not m["number"][0].isdigit():
        volume = roman_or_int(m["number"]) if m["mark"] else None
        return (name, str(volume)) if volume else (text, None)
    return name, m["number"]


def _volume(text: str) -> str | None:
    """The number in a record's own field for it: "3", "t. 3", "Bd. XII"."""
    from .isbn_pages import volume_numbers

    if m := re.search(r"(?<![0-9])[0-9]{1,3}(?![0-9])", text):
        return m.group(0)
    return next((str(n) for n in sorted(volume_numbers(text))), None)


def _lang(code) -> str | None:
    from .language import normalize

    if isinstance(code, dict):
        code = (code.get("key") or "").rsplit("/", 1)[-1]
    return normalize(code) if isinstance(code, str) and code else None


def _inverted(name: str) -> str:
    """"Sapkowski, Andrzej" -> "Andrzej Sapkowski" (a catalogue's heading form)."""
    name = _clean(name)
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(","))
        if first and last and not re.search(r"\d", first):
            return f"{first} {last}"
    return name


def _ol_fetch(isbn: str) -> dict | None:
    data = _request("openlibrary", f"https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=data")
    data = (data or {}).get(f"ISBN:{isbn}") if isinstance(data, dict) else None
    edition = _request("openlibrary", f"https://openlibrary.org/isbn/{isbn}.json")
    if not data and not isinstance(edition, dict):
        return None
    data, edition = data or {}, edition if isinstance(edition, dict) else {}
    title = _clean(data.get("title") or edition.get("title"))
    subtitle = _clean(data.get("subtitle") or edition.get("subtitle"))
    out = {"source": "openlibrary", "title": f"{title}: {subtitle}" if title and subtitle else title,
           "authors": [_clean(a.get("name")) for a in data.get("authors") or [] if isinstance(a, dict) and a.get("name")],
           "publisher": next((_clean(p.get("name") if isinstance(p, dict) else p)
                              for p in (data.get("publishers") or edition.get("publishers") or [])), None),
           "year": _year(data.get("publish_date") or edition.get("publish_date")),
           "pages": data.get("number_of_pages") or edition.get("number_of_pages"),
           "subjects": [_clean(s.get("name") if isinstance(s, dict) else s)
                        for s in (data.get("subjects") or edition.get("subjects") or [])][:30],
           "language": next((_lang(x) for x in edition.get("languages") or [] if _lang(x)), None),
           "description": _description(edition.get("description")),
           "url": (data.get("url") or "").replace("http://", "https://") or None}
    series = next(iter(edition.get("series") or []), None)
    out["series"], out["volume"] = split_series(series)
    cover = (data.get("cover") or {}).get("large") or (data.get("cover") or {}).get("medium")
    if not cover:
        cid = next((c for c in edition.get("covers") or [] if isinstance(c, int) and c > 0), None)
        cover = f"https://covers.openlibrary.org/b/id/{cid}-L.jpg" if cid else None
    out["cover_url"] = cover
    work = next((w.get("key") for w in edition.get("works") or [] if isinstance(w, dict) and w.get("key")), None)
    if not out["description"] and work and re.fullmatch(r"/works/OL\d+W", work):
        try:
            w = _request("openlibrary", f"https://openlibrary.org{work}.json")
        except Unavailable:
            w = None
        if isinstance(w, dict):
            out["description"] = _description(w.get("description"))
            if not out["subjects"]:
                out["subjects"] = [_clean(s) for s in w.get("subjects") or [] if isinstance(s, str)][:30]
    return out


def _description(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("value")
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFC", value)
    text = re.sub(r"<br\s*/?>|</p>", "\n", value, flags=re.IGNORECASE)
    text = "\n".join(" ".join(_TAGS.sub(" ", line).split()) for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_DESCRIPTION] or None


SETTING_GOOGLE_KEY = "google_books_api_key"
_KEY_PARAM = re.compile(r"([?&])key=[^&#]*&?")


def _google_key() -> str:
    """The user's Google Books API key ("" = keyless). Read per request (a saved key applies at once)."""
    from ..db import session_scope
    from ..settings_store import get_setting

    try:
        with session_scope() as db:
            return str(get_setting(db, SETTING_GOOGLE_KEY) or "").strip()
    except Exception:  # noqa: BLE001 - no key readable: the keyless request
        return ""


def _no_key(url):
    """An address as it may be stored or shown: never with a ``key=`` parameter in it."""
    if not isinstance(url, str) or "key=" not in url:
        return url
    return _KEY_PARAM.sub(lambda m: m.group(1), url).rstrip("?&")


def _google_fetch(isbn: str) -> dict | None:
    from urllib.parse import quote

    key = _google_key()
    url = f"https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}&maxResults=3"
    data = _request("google", url + (f"&key={quote(key, safe='')}" if key else ""))
    from .books import normalize_isbn

    for item in (data or {}).get("items") or []:
        info = item.get("volumeInfo") or {}
        ids = {normalize_isbn(i.get("identifier", "")) for i in info.get("industryIdentifiers") or []}
        if isbn not in ids:
            continue  # q=isbn: may answer with another book: only the asked ISBN counts
        title, subtitle = _clean(info.get("title")), _clean(info.get("subtitle"))
        links = info.get("imageLinks") or {}
        cover = links.get("extraLarge") or links.get("large") or links.get("medium") or links.get("thumbnail")
        if cover:
            cover = re.sub(r"&edge=curl", "", cover.replace("http://", "https://"))
        return {"source": "google", "title": f"{title}: {subtitle}" if title and subtitle else title,
                "authors": [_clean(a) for a in info.get("authors") or [] if isinstance(a, str)],
                "publisher": _clean(info.get("publisher")) or None, "year": _year(info.get("publishedDate")),
                "pages": info.get("pageCount"), "subjects": [_clean(c) for c in info.get("categories") or []],
                "language": _lang(info.get("language")), "description": _description(info.get("description")),
                "series": None, "volume": None, "cover_url": _no_key(cover), "url": _no_key(info.get("infoLink"))}
    return None


def _marc(bib: dict) -> dict[str, list]:
    out: dict[str, list] = {}
    for field in (bib.get("marc") or {}).get("fields") or []:
        for tag, value in field.items():
            out.setdefault(tag, []).append(value)
    return out


def _sub(field, code: str) -> list[str]:
    if not isinstance(field, dict):
        return []
    return [s[code] for s in field.get("subfields") or [] if isinstance(s, dict) and code in s]


def _bn_fetch(isbn: str) -> dict | None:
    from .books import normalize_isbn

    data = _request("bn", f"https://data.bn.org.pl/api/institutions/bibs.json?isbnIssn={isbn}&limit=10")
    for bib in (data or {}).get("bibs") or []:
        if bib.get("deleted"):
            continue
        marc = _marc(bib)
        own = {normalize_isbn(re.sub(r"[^\dXx]", "", a)) for f in marc.get("020", []) for a in _sub(f, "a")}
        if isbn not in own:
            continue  # the ISBN only as a cancelled one or a set's ($z): another book
        f245 = next(iter(marc.get("245", [])), None)
        title = " ".join(_clean(x) for x in _sub(f245, "a") + _sub(f245, "b"))
        part = " ".join(_clean(x) for x in _sub(f245, "n") + _sub(f245, "p")) or None  # "T. 2" "The Tide"
        # 100: the first author; 700: co-authors, but translators, illustrators and the authors of contained works ($t) too
        coauthors = [f for f in marc.get("700", []) if not _sub(f, "t") and (
            "aut" in _sub(f, "4") or any(e.strip(" .,").casefold() in ("autor", "author") for e in _sub(f, "e")))]
        authors = list(dict.fromkeys(_inverted(a) for f in marc.get("100", []) + coauthors for a in _sub(f, "a")))
        publisher = next((_clean(b) for f in marc.get("264", []) + marc.get("260", []) for b in _sub(f, "b")), None)
        pages = next((int(m.group(1)) for f in marc.get("300", []) for a in _sub(f, "a")
                      if (m := re.search(r"(\d+)\s*(?:,\s*\[\d+\]\s*)?(?:s\.|stron|str\.|p\.|pages)", a))), None)
        f008 = next(iter(marc.get("008", [])), "")
        language = _lang(f008[35:38]) if isinstance(f008, str) and len(f008) >= 38 else None
        named = [(_clean(re.sub(r"\s*/.*$", "", name[0])), next((n for v in _sub(f, "v") if (n := _volume(v))), None))
                 for tag in ("830", "800", "490") for f in marc.get(tag, [])
                 if (name := (_sub(f, "t") if tag == "800" else []) or _sub(f, "a"))]
        series, volume = next((n for n in named if n[1]), named[0] if named else (None, None))
        if series and not volume:
            series, volume = split_series(series)
        subjects = [_clean(a) for tag in ("655", "650") for f in marc.get(tag, []) for a in _sub(f, "a")]
        summary = next((_description(a) for f in marc.get("520", []) for a in _sub(f, "a")), None)
        return {"source": "bn", "title": title or None, "part": part, "authors": [a for a in authors if a],
                "publisher": publisher, "year": _year(bib.get("publicationYear")) or _year(f008[7:11] if f008 else ""),
                "pages": pages, "subjects": [s for s in dict.fromkeys(subjects) if s][:30], "language": language,
                "description": summary, "series": series, "volume": volume, "cover_url": None,
                # the record in the API itself (documented parameter ``id``, data.bn.org.pl/docs/bibs)
                "url": f"https://data.bn.org.pl/api/institutions/bibs.json?id={int(bib.get('id') or 0)}"}
    return None


FETCHERS = {"openlibrary": _ol_fetch, "google": _google_fetch, "bn": _bn_fetch}


def is_issn(value: str | None) -> bool:
    return bool(value) and len(value) == 9 and value[4] == "-"


def _bn_issn_fetch(issn: str) -> dict | None:
    """A magazine in the National Library by its ISSN (``isbnIssn=`` takes an ISSN too, only in the
    hyphenated form; checked at the time of writing with real ISSNs, e.g. 1426-2916 -> CD-Action). The record is the serial's, not the issue's: title, the current publisher (the last
    260/264 $b; 710 lists the earlier ones too), language (008/35-37), start year (008/07-10), frequency (310),
    subjects (650/655), a summary (520, rare for serials). A record counts only when its 022$a (not $y, a wrong
    ISSN, or $z, a cancelled one) is the asked ISSN: special editions name the main ISSN as $y."""
    from .issn import normalize_issn

    data = _request("bn", f"https://data.bn.org.pl/api/institutions/bibs.json?isbnIssn={issn}&limit=10")
    for bib in (data or {}).get("bibs") or []:
        if bib.get("deleted"):
            continue
        marc = _marc(bib)
        own = {normalize_issn(a) for f in marc.get("022", []) for a in _sub(f, "a")}
        if issn not in own:
            continue
        f222 = next(iter(marc.get("222", [])), None)
        f245 = next(iter(marc.get("245", [])), None)
        title = " ".join(_clean(x) for x in _sub(f222, "a")) or " ".join(_clean(x) for x in _sub(f245, "a"))
        publishers = [_clean(b) for f in marc.get("260", []) + marc.get("264", []) for b in _sub(f, "b")]
        f008 = next(iter(marc.get("008", [])), "")
        f008 = f008 if isinstance(f008, str) else ""
        language = _lang(f008[35:38]) if len(f008) >= 38 else None
        subjects = [_clean(a) for tag in ("650", "655") for f in marc.get(tag, []) for a in _sub(f, "a")]
        summary = next((_description(a) for f in marc.get("520", []) for a in _sub(f, "a")), None)
        frequency = next((_clean(a) for f in marc.get("310", []) for a in _sub(f, "a")), None)
        return {"source": "bn", "title": title or None, "authors": [], "publisher": next(
                    (p for p in reversed(publishers) if p), None),
                "year": _year(f008[7:11]), "pages": None, "language": language,
                "subjects": [x for x in dict.fromkeys(subjects) if x][:30], "description": summary,
                "series": None, "volume": None, "cover_url": None, "frequency": frequency, "issn": issn,
                "url": f"https://data.bn.org.pl/api/institutions/bibs.json?id={int(bib.get('id') or 0)}"}
    return None


ISSN_FETCHERS = {"bn": _bn_issn_fetch}


# --- which sources, which fields --------------------------------------------------------------------------------

FIELDS = ("summary", "year", "publisher_name", "language", "tags", "authors", "series", "print_pages", "cover",
          "series_description")
# the record key of each field
RECORD_KEY = {"summary": "description", "year": "year", "publisher_name": "publisher", "language": "language",
              "tags": "subjects", "authors": "authors", "series": "series", "print_pages": "pages",
              "cover": "cover_url", "series_description": "description"}

# what a lookup may fill for a comic or a manga volume with an ISBN (mostly TPBs and omnibuses).
# ComicVine is their main source: nothing is asked while ComicVine / the AI have not had their turn (``CV_WAITING``),
# only empty, unlocked fields are filled, never authors (creators come from ComicVine or the file), tags, the series
# or the cover (a comic archive always has its own). The description is no fill but a proposal (the "Proposals, not
# automation" rule: Admin -> Updates -> Descriptions, source "isbn:<catalogue>").
COMIC_FIELDS = ("summary", "year", "publisher_name", "print_pages")
CV_WAITING = frozenset({"pending", "error", "ai_wait"})
# a magazine issue with an ISSN: the National Library's serial record (the magazine, not the
# issue) fills the issue's empty publisher and language, tags from its subjects (the book rule: existing tag names and
# the common genres only), and the magazine's series: its publisher and description when empty. Never the title,
# number or date (magazines.py names an issue), never the series' year (a magazine is one series, no runs).
MAGAZINE_FIELDS = ("publisher_name", "language", "tags", "series_description")
COMIC_LIBRARY_KINDS = ("comic", "manga")


def item_kind(comic: Comic) -> str:
    """"magazine" (a library magazine issue: ISSN), "comic" (a library comic or manga volume: ISBN, ComicVine
    first) or "book" (a book in Books or the Dump, the 0.56 lookup)."""
    lib = comic.library
    if lib is not None and not lib.is_dump:
        if lib.kind == "magazine":
            return "magazine"
        if lib.kind in COMIC_LIBRARY_KINDS:
            return "comic"
    return "book"


def lookup_id(comic: Comic) -> str | None:
    """The number a lookup asks by: a magazine's ISSN, else the ISBN."""
    return comic.issn if item_kind(comic) == "magazine" else comic.isbn


def _meta_key(comic: Comic) -> str:
    return "issn" if item_kind(comic) == "magazine" else "isbn"


def polish(comic: Comic) -> bool:
    return (comic.isbn or "").startswith("97883") or comic.language == "pl"


def order(comic: Comic, field: str) -> tuple[str, ...]:
    """Which source a field is taken from first. Polish books: the National Library first (Polish subjects, the
    Polish edition's data); a description comes from Google Books first (the publisher's blurb), then the others."""
    base = ("bn", "openlibrary", "google") if polish(comic) else ("openlibrary", "google", "bn")
    if field == "summary":
        return ("google",) + tuple(s for s in base if s != "google")
    if field == "cover":
        return tuple(s for s in base if s in ONLINE_COVERS)
    return base


def sources_for(comic: Comic) -> tuple[str, ...]:
    """The sources asked for this book (the National Library only for a Polish one); a magazine: the National
    Library only (the one catalogue asked by ISSN)."""
    if item_kind(comic) == "magazine":
        return ("bn",)
    return tuple(s for s in ("openlibrary", "google", "bn") if s != "bn" or polish(comic))


def wanted(db: Session, comic: Comic) -> list[str]:
    """The fields a lookup could still fill: empty (authors: or a guess) and not locked by the user; a language also
    when it is only a guess (``language.replaceable``)."""
    from .book_authors import book_names
    from .book_cycles import has_cycle
    from .book_types import has_themes
    from .language import replaceable
    from .library import locked_fields, unsure_fields

    locked = locked_fields(comic)
    kind = item_kind(comic)
    if kind == "comic":
        return _wanted_comic(db, comic, locked)
    if kind == "magazine":
        return _wanted_magazine(comic, locked)
    out = []
    if not (comic.summary or "").strip() and "summary" not in locked:
        out.append("summary")
    for field in ("year", "publisher_name", "language"):
        if (replaceable(comic) if field == "language" else not getattr(comic, field)) and field not in locked:
            out.append(field)
    if "genres" not in locked and not has_themes(comic):  # 1.3: subjects are genres
        out.append("tags")
    if "creators" not in locked and (not book_names(comic) or "creators" in unsure_fields(comic)):
        out.append("authors")
    if not has_cycle(comic) and "series_name" not in locked:
        out.append("series")
    if comic.print_pages is None:
        out.append("print_pages")
    if cover_wanted(comic):
        out.append("cover")
    return out


def _wanted_comic(db: Session, comic: Comic, locked: set[str]) -> list[str]:
    """A comic's empty, unlocked fields of ``COMIC_FIELDS``; none while ComicVine / the AI still have their turn, and
    no description while a description proposal waits for the user."""
    from .proposals import pending_comic_ids

    if comic.meta_status in CV_WAITING or comic.meta_status is None:
        return []
    out = []
    if not (comic.summary or "").strip() and "summary" not in locked \
            and comic.id not in pending_comic_ids(db, "description"):
        out.append("summary")
    for field in ("year", "publisher_name"):
        if not getattr(comic, field) and field not in locked:
            out.append(field)
    if comic.print_pages is None:
        out.append("print_pages")
    return out


def _wanted_magazine(comic: Comic, locked: set[str]) -> list[str]:
    from .book_types import has_themes
    from .language import replaceable

    out = [f for f, open_ in (("publisher_name", not comic.publisher_name), ("language", replaceable(comic)))
           if open_ and f not in locked]
    if "genres" not in locked and not has_themes(comic):  # 1.3: subjects are genres
        out.append("tags")
    if comic.series is not None and series_rules.wants_description(comic.series):
        out.append("series_description")
    return out


def merged(db: Session, comic: Comic, records: dict[str, dict]) -> dict[str, tuple[object, str]]:
    """field -> (value, source): per field the first source (``order``) that has a value. A publisher ("Marvel Worldwide,
    Inc.") is cleaned, then takes the user's merges; a shop or a self-publishing service is none."""
    from .publishers import canonical

    out: dict[str, tuple[object, str]] = {}
    for field in FIELDS:
        for source in order(comic, field):
            rec = records.get(source)
            value = rec.get(RECORD_KEY[field]) if rec else None
            if field == "publisher_name" and value:
                value = canonical(db, str(value)[:255], book=True)
            if field == "series" and value:
                value = (value, rec.get("volume"))
                if field in out and not value[1]:
                    continue
            if value not in (None, "", [], 0):
                out[field] = (value, source)
                if field != "series" or value[1]:  # a series without a volume: another catalogue may know it
                    break
    return out


def cycle_of(db: Session, name: str | None, volume: str | None, comic_id: int | None = None) -> str | None:
    """The cycle a catalogue's series names, or None for a publisher's line ("Modern Classics", "Harbor Library"): those are
    given without a volume. Such a name counts only when a series of that name has numbered books (others than ``comic_id``)."""
    from .book_cycles import volumes_of
    from .books import strip_isbn
    from .filename_parser import series_key

    cycle = strip_isbn(" ".join((name or "").split()))[0]
    if not cycle or volume:
        return cycle or None
    named = list(db.scalars(select(Series.id).join(Library, Library.id == Series.library_id)
                            .where(Series.key == series_key(cycle), Library.kind == "book")))
    numbers = db.scalars(select(Comic.number).where(
        Comic.series_id.in_(named), Comic.number.is_not(None), Comic.id != comic_id, Comic.missing.is_(False),
        Comic.trashed.is_(False)))
    return cycle if any(volumes_of(n) for n in numbers) else None


MIN_PAGES = 10  # a smaller count is a catalogue's blank or a single issue's


def page_count(comic: Comic, value) -> int | None:
    """The printed page count a record gives, or None when it cannot be this item's: under ``MIN_PAGES``, and for a comic or
    manga, whose file holds the printed pages, less than half or more than twice the file's. (A book's file may be set in
    another size: its count is not compared.)"""
    try:
        pages = int(value)
    except (TypeError, ValueError):
        return None
    if not MIN_PAGES <= pages < 20000:
        return None
    own = (comic.page_count or 0) if item_kind(comic) == "comic" else 0
    return None if own >= MIN_PAGES and not own <= pages * 2 <= own * 4 else pages


# --- subjects -> tags -------------------------------------------------------------------------------------------

# Catalogue subjects (English from Open Library / Google, Polish from the National Library) that become a tag even
# when the library has no tag of that name yet: the common genres, in the install language (services/book_tags.py:
# SUBJECTS_PL on a Polish install, SUBJECTS_EN on an English one). Anything else becomes a tag only when a tag of
# that name exists already (case and diacritics ignored).
SUBJECTS_PL = {
    "fiction": None,  # too broad to say anything
    "science fiction": "Fantastyka naukowa", "fantastyka naukowa": "Fantastyka naukowa",
    "fantasy": "Fantasy", "horror": "Horror", "thriller": "Thriller", "thrillers": "Thriller",
    "mystery": "Kryminał", "detective and mystery stories": "Kryminał", "kryminał": "Kryminał",
    "powieść kryminalna": "Kryminał", "crime": "Kryminał", "romance": "Romans", "romans": "Romans",
    "biography": "Biografia", "biography & autobiography": "Biografia", "biografia": "Biografia",
    "history": "Historia", "historia": "Historia", "poetry": "Poezja", "poezja": "Poezja",
    "humor": "Humor", "cooking": "Kuchnia", "psychology": "Psychologia", "psychologia": "Psychologia",
    "philosophy": "Filozofia", "filozofia": "Filozofia", "computers": "Informatyka", "informatyka": "Informatyka",
    "programming": "Programowanie", "programowanie": "Programowanie", "self-help": "Poradnik", "poradnik": "Poradnik",
    "poradniki": "Poradnik", "business & economics": "Biznes", "science": "Nauka", "travel": "Podróże",
    "reportaż": "Reportaż", "reportaże": "Reportaż", "literatura faktu": "Literatura faktu",
    "opowiadania i nowele": "Opowiadania", "short stories": "Opowiadania", "juvenile fiction": "Dla dzieci",
    "young adult fiction": "Dla młodzieży", "powieść": None, "proza": None, "książki": None,
}
SUBJECTS_EN = {
    "fiction": None,
    "science fiction": "Science fiction", "fantastyka naukowa": "Science fiction",
    "fantasy": "Fantasy", "horror": "Horror", "thriller": "Thriller", "thrillers": "Thriller",
    "mystery": "Crime", "detective and mystery stories": "Crime", "kryminał": "Crime",
    "powieść kryminalna": "Crime", "crime": "Crime", "romance": "Romance", "romans": "Romance",
    "biography": "Biography", "biography & autobiography": "Biography", "biografia": "Biography",
    "history": "History", "historia": "History", "poetry": "Poetry", "poezja": "Poetry",
    "humor": "Humor", "cooking": "Cooking", "psychology": "Psychology", "psychologia": "Psychology",
    "philosophy": "Philosophy", "filozofia": "Philosophy", "computers": "Computers", "informatyka": "Computers",
    "programming": "Programming", "programowanie": "Programming", "self-help": "Self-help", "poradnik": "Self-help",
    "poradniki": "Self-help", "business & economics": "Business", "science": "Science", "travel": "Travel",
    "reportaż": "Reportage", "reportaże": "Reportage", "literatura faktu": "Non-fiction",
    "opowiadania i nowele": "Short stories", "short stories": "Short stories", "juvenile fiction": "Children",
    "young adult fiction": "Young adult", "powieść": None, "proza": None, "książki": None,
}


def subjects_table() -> dict[str, str | None]:
    """The subjects that become tags, in the install language's names."""
    from .book_tags import polish

    return SUBJECTS_PL if polish() else SUBJECTS_EN


def _fold(text: str) -> str:
    from .book_types import fold

    return fold(text)


def subject_tags(db: Session, subjects: list[str], vocab: dict[str, str] | None = None) -> list[str]:
    """The tag names the subjects give: an existing tag's spelling first, else ``subjects_table()``; the rest is dropped
    (catalogue subjects are many and noisy: "Accessible book", "Protected DAISY", call numbers)."""
    from .book_types import vocabulary

    vocab = vocabulary(db) if vocab is None else vocab
    table = {_fold(k): v for k, v in subjects_table().items()}
    out: list[str] = []
    for raw in subjects or []:
        for part in re.split(r"\s+/\s+|\s+--\s+", raw or ""):  # "Fiction / Science Fiction / High Tech"
            key = _fold(part)
            name = vocab.get(key) or (table.get(key) if key in table else None)
            if name and name not in out:
                out.append(name)
    return out


# --- covers -----------------------------------------------------------------------------------------------------

def online_cover_path(comic_id: int) -> Path:
    """Where an online cover is kept (the data folder: never the library, never the disposable thumbnails)."""
    return get_config().data_dir / "isbn_covers" / f"{comic_id}.img"


def _looks_like_placeholder(data: bytes) -> bool:
    """``books.placeholder_cover``: 480x720, one colour (each channel at most 179) with a white frame 18 px in."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.size != (480, 720):
                return False
            rgb = img.convert("RGB")
            corners = [rgb.getpixel(p) for p in ((6, 6), (473, 6), (6, 713), (473, 713))]
            frame = [rgb.getpixel(p) for p in ((19, 360), (460, 360), (240, 19))]
    except Exception:  # noqa: BLE001 - not an image we can read: not a placeholder we know
        return False
    first = corners[0]
    same = all(max(abs(a - b) for a, b in zip(c, first)) <= 14 for c in corners)
    return same and max(first) < 200 and all(min(p) > 200 for p in frame)


def has_placeholder(comic: Comic) -> bool:
    """The shown cover is the app's placeholder (the file has no cover). Before 0.56 nobody recorded it: the stored
    thumbnail (thumbnails disk, never the library) is looked at."""
    if comic.cover_source in ("placeholder",):
        return True
    if comic.cover_source is not None or (comic.cover_width, comic.cover_height) != (480, 720):
        return False
    from . import pages

    try:
        path = pages.cover_path(comic)
        return path.exists() and _looks_like_placeholder(path.read_bytes())
    except OSError:
        return False


def cover_locked(comic: Comic) -> bool:
    from .library import locked_fields

    return "cover_page" in locked_fields(comic) or comic.cover_source == "owner"


def file_cover_worse(width: int | None, height: int | None) -> bool:
    return bool(width and height and min(width, height) < WORSE_SIDE)


def cover_wanted(comic: Comic) -> bool:
    """Look for an online cover: never over the user's choice or an online one already there; for a placeholder,
    or a file cover whose shorter side is under WORSE_SIDE px."""
    if cover_locked(comic) or comic.cover_source in ONLINE_COVERS:
        return False
    return has_placeholder(comic) or file_cover_worse(comic.cover_width, comic.cover_height)


def cover_better(comic: Comic, size: tuple[int, int]) -> bool:
    """The online cover is taken over a placeholder when it is at least MIN_ONLINE_HEIGHT px high, over a file
    cover only with twice its pixels."""
    w, h = size
    if h < MIN_ONLINE_HEIGHT or w < 100:
        return False
    if has_placeholder(comic):
        return True
    fw, fh = comic.cover_width or 0, comic.cover_height or 0
    return w * h >= 2 * fw * fh


def fetch_cover(source: str, url: str) -> tuple[bytes, tuple[int, int]] | None:
    """The image at ``url`` (an address the catalogue's answer named), checked to be a real picture."""
    from PIL import Image

    if not url or not url.startswith("https://"):
        return None
    data = _request(source, url, binary=True)
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        with Image.open(io.BytesIO(data)) as img:
            return data, img.size
    except Exception:  # noqa: BLE001 - not a picture
        return None


def keep_online_cover(comic: Comic, data: bytes, source: str) -> None:
    """Stores the online cover next to the data (kept over thumbnail moves and rescans) and shows it."""
    from . import atomic, pages

    path = online_cover_path(comic.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_bytes(path, data)
    pages.store_cover(comic, data)
    comic.cover_source = source


def drop_online_cover(comic_id: int) -> None:
    online_cover_path(comic_id).unlink(missing_ok=True)


def online_cover_bytes(comic: Comic) -> bytes | None:
    if comic.cover_source not in ONLINE_COVERS:
        return None
    try:
        return online_cover_path(comic.id).read_bytes()
    except OSError:
        return None


def cover_for_scan(comic: Comic, file_cover: bytes | None) -> tuple[bytes | None, str]:
    """A rescan of a book (the file changed): the online cover stays when the file still has none or a worse one
    (and the user did not choose); else the file's cover (or the placeholder) and its source. Returns (the online
    bytes to show or None, the cover source)."""
    from .images import open_image

    own = "file" if file_cover else "placeholder"
    online = online_cover_bytes(comic)
    if online is None or cover_locked(comic):
        return None, own
    if file_cover:
        try:
            w, h = open_image(file_cover).size
        except Exception:  # noqa: BLE001
            w = h = 0
        if not file_cover_worse(w, h):
            drop_online_cover(comic.id)
            return None, own
    return online, comic.cover_source


# --- the lookup ---------------------------------------------------------------------------------------------------

def books_query():
    """Library books (their own rows) with an ISBN, in Books libraries that are switched on, not in the trash."""
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.kind == "book", Library.is_dump.is_(False), Library.enabled.is_(True),
                   Comic.book_id.is_(None), Comic.format != "attachment", Comic.file_role != "attachment",
                   Comic.missing.is_(False), Comic.trashed.is_(False), Comic.isbn.is_not(None)))


# Dump books with an ISBN are looked up too, so the Dump card shows what the catalogues say before
# the accept (the row, its isbn_lookup state and isbn_meta_json go with the file into Books: no second lookup). At most
# DUMP_BATCH of them per run, after every waiting library book: a first backlog of hundreds is spread over many runs
DUMP_BATCH = 40


def dump_books_query():
    """Books waiting in the Dump (own rows: not another format or an attachment) with an ISBN."""
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.is_dump.is_(True), Comic.format == "book", Comic.book_id.is_(None),
                   Comic.file_role != "attachment", Comic.missing.is_(False), Comic.trashed.is_(False),
                   Comic.isbn.is_not(None)))


# library comics and manga volumes with an ISBN, after ComicVine / the AI had their turn; at most
# COMIC_BATCH per run, after the books (a first backlog of hundreds of TPBs is spread over many hourly runs)
COMIC_BATCH = 40
MAGAZINE_BATCH = 40


def dump_kind_query():
    """1.4: the other Dump files with an ISBN (comics, manga, anything not proposed as a book: TPBs, albums, manga
    volumes, PDFs): their catalogue records are asked for only to vote on what the file is
    (services/kind_evidence.py), nothing is filled from them in the Dump (``kind_only``)."""
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.is_dump.is_(True), Comic.format != "book", Comic.format != "attachment",
                   Comic.book_id.is_(None), Comic.file_role != "attachment", Comic.missing.is_(False),
                   Comic.trashed.is_(False), Comic.isbn.is_not(None)))


def kind_only(comic: Comic) -> bool:
    """1.4: a Dump file not proposed as a book: its lookup only stores the catalogue records (the kind vote); the
    book fields are filled once it is a book (the Dump's books, the Books library), the comic fields in a comic
    library after ComicVine's turn (``comics_query``), so ``Comic.isbn_lookup`` stays as it is."""
    return comic.library is not None and comic.library.is_dump and comic.format != "book"


def _of_libraries(db: Session, *rule):
    """The items of the libraries of ``rule``, by the ids of those: through a join SQLite reads every item of every
    library to find the few files of one."""
    return Comic.library_id.in_(db.scalars(select(Library.id).where(*rule)).all())


def kind_waiting(db: Session) -> list[int]:
    """1.4: Dump files of ``dump_kind_query`` whose ISBN was not asked yet for the kind vote, where the votes may
    decide (``kind_evidence.applies``: not in a hint folder, a type both comics and books have) and the user has not
    chosen the library or the format on the card. Oldest first, one a catalogue had no answer for last."""
    from ..models import OrganizeItem
    from .kind_evidence import applies, owner_chose, stored

    files = dump_kind_query().where(_of_libraries(db, Library.is_dump.is_(True)))
    comics = [c for c in db.scalars(files.order_by(Comic.id))
              if stored(c).get("isbn_checked") != c.isbn and applies(c)]
    if not comics:
        return []
    comics.sort(key=lambda c: stored(c).get("isbn_unanswered") == c.isbn)
    items = {it.comic_id: it for it in db.scalars(
        select(OrganizeItem).where(OrganizeItem.comic_id.in_([c.id for c in comics])))}
    return [c.id for c in comics if not owner_chose(items.get(c.id))]


def note_kind_checked(comic: Comic, isbn: str, answer: dict) -> None:
    """1.4: the ISBN of a ``kind_only`` file was asked. Marked as asked only when every catalogue answered (one that
    could not be asked, a pause, is asked again by a later run); a record found makes ``dump_kind_check`` look again
    (it may settle a file the other sources left open, or start a conflict)."""
    from .kind_evidence import store

    if "unavailable" in answer["outcomes"].values():
        store(comic, isbn_unanswered=isbn)
    else:
        store(comic, isbn_checked=isbn, isbn_unanswered=None)
    if answer["records"]:
        comic.kind_checked = False


def comics_query():
    """Library comics and manga (own rows, enabled libraries, not in the trash) with an ISBN, ComicVine's turn over."""
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.kind.in_(COMIC_LIBRARY_KINDS), Library.is_dump.is_(False), Library.enabled.is_(True),
                   Comic.missing.is_(False), Comic.trashed.is_(False), Comic.isbn.is_not(None),
                   Comic.file_role != "attachment", Comic.meta_status.is_not(None),
                   Comic.meta_status.not_in(tuple(CV_WAITING))))


def magazines_query():
    """Library magazine issues (own rows, enabled libraries, not in the trash) with an ISSN."""
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.kind == "magazine", Library.is_dump.is_(False), Library.enabled.is_(True),
                   Comic.book_id.is_(None), Comic.file_role != "attachment",
                   Comic.missing.is_(False), Comic.trashed.is_(False), Comic.issn.is_not(None)))


def waiting_ids(db: Session) -> list[int]:
    """Items not looked up yet, less the ones that wait for a pause to end (``waits_for_pause``): library books
    first, then up to ``DUMP_BATCH`` Dump books that have an ISBN (oldest first), then up to ``MAGAZINE_BATCH``
    magazine issues with an ISSN and ``COMIC_BATCH`` library comics with an ISBN. 1.4: the Dump batch is filled up
    with the other Dump files that have an ISBN (``kind_waiting``). An item asked before that a source had no answer
    for comes after all the others: it may be the one the source always fails on."""
    again: set[int] = set()

    def due(query, ident=Comic.isbn, key: str = "isbn") -> list[int]:
        ids = []
        for cid, number, meta in db.execute(query.where(Comic.isbn_lookup.is_(None)).with_only_columns(
                Comic.id, ident, Comic.isbn_meta_json).order_by(Comic.id)):
            if waits_for_pause(number, meta, key=key):
                continue
            ids.append(cid)
            if unanswered(number, meta, key=key):
                again.add(cid)
        return sorted(ids, key=again.__contains__)

    library, dump = due(books_query()), due(dump_books_query())
    if len(dump) < DUMP_BATCH:  # 1.4: then the other Dump files with an ISBN (the kind vote), in the same batch
        dump += kind_waiting(db)[:DUMP_BATCH - len(dump)]
    magazines = due(magazines_query().where(_of_libraries(db, Library.kind == "magazine")), Comic.issn, "issn")
    comics = due(comics_query())
    return sorted(library + dump[:DUMP_BATCH] + magazines[:MAGAZINE_BATCH] + comics[:COMIC_BATCH],
                  key=again.__contains__)


def unanswered(isbn: str | None, meta_json: str | None, *, key: str = "isbn") -> list[str]:
    """The sources the last lookup of this ISBN got no answer from (paused, or failed)."""
    try:
        meta = json.loads(meta_json or "{}")
    except ValueError:
        return []
    if not isinstance(meta, dict) or not isbn or meta.get(key) != isbn:
        return []
    sources = meta.get("sources")
    return [s for s, v in sources.items() if v == "unavailable"] if isinstance(sources, dict) else []


def waits_for_pause(isbn: str | None, meta_json: str | None, *, key: str = "isbn") -> bool:
    """The last lookup of this ISBN got an answer from every source except ones that are
    paused now: the book is asked again once such a pause is over, not every hour (otherwise a few books are asked
    every hour while Google Books is paused for a day)."""
    missing = unanswered(isbn, meta_json, key=key)
    return bool(missing) and all(s in SOURCES and paused_until(s) for s in missing)


def _cached_ever(db: Session, source: str, isbn: str) -> dict | None:
    """What ``source`` answered about ``isbn``, however long ago: its record, {"none": True}, or None when it was never asked."""
    row = db.get(IsbnCache, f"{source}:{isbn}")
    try:
        payload = json.loads(row.payload) if row is not None else None
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _answer(db: Session, source: str, isbn: str, out: dict, *, fresh: bool = False, once: bool = False) -> dict | None:
    """The record of one source for one ISBN, its outcome and a pause noted in ``out``. ``once``: an ISBN this source was asked
    for before is not asked again, however old the answer is."""
    hit = _cached_ever(db, source, isbn) if once else None
    if hit is None and source == "google" and not _google_key():
        # 0.90: keyless Google answers 429 to everyone (shared quota 0): not asked at all ("skipped", an earlier answer in
        # the cache still counts), so the item settles as found/none instead of waiting forever (otherwise items are
        # re-asked of Open Library / BN every run); ``key_saved`` asks them again
        hit = None if fresh else _cached(db, f"google:{isbn}")
        if hit is None:
            out["outcomes"].setdefault(source, SKIPPED)
            return None
    if hit is not None:
        found = None if hit.get("none") else hit
    else:
        try:
            found = record(db, source, isbn, fresh=fresh)
        except Paused:  # the run logs the pause once (``paused`` here), not one line per book
            out["outcomes"][source] = "unavailable"
            out["paused"].append(source)
            return None
        except Unavailable as exc:
            out["outcomes"][source] = "unavailable"
            log.info("ISBN lookup %s: %s", isbn, exc)
            return None
        except Exception:  # noqa: BLE001 - a parsing surprise in one source never stops the others
            log.exception("ISBN lookup %s: %s failed", isbn, source)
            out["outcomes"][source] = "unavailable"
            return None
    out["outcomes"][source] = FOUND if found else NONE
    return found or None


def ask(db: Session, comic: Comic, *, fresh: bool = False) -> dict:
    """Asks the sources for ``comic``'s ISBN (no write to the comic; the cache rows are written in their own
    session). Returns {"isbn": the number the records are of, "records": {source: record}, "outcomes": {source:
    found|none|unavailable|skipped}, "other": {source: title} (records of another book, left out), "wanted": [...], "cover":
    (bytes, size, source) | None, "paused": [sources not asked: paused]}. Commit before calling it: it holds no write.

    A record that speaks of another book is refused (``isbn_match``), unless the user typed the ISBN. When every source
    answered and none has a record, up to ``MAX_ALTERNATES`` other ISBNs of the item are asked (the print edition's: the
    catalogues know few e-book ISBNs), each at most once ever; the item's own ISBN stays the primary one.

    1.4: a Dump file is asked also with nothing left to fill (its records are the kind vote, services/kind_evidence.py);
    a ``kind_only`` file wants nothing (no cover either)."""
    from .isbn import own_alternates
    from .isbn_match import against

    isbn = lookup_id(comic)
    in_dump = comic.library is not None and comic.library.is_dump
    want = [] if kind_only(comic) else wanted(db, comic)
    out = {"isbn": isbn, "records": {}, "outcomes": {}, "other": {}, "wanted": want, "cover": None, "paused": []}
    if not isbn or (not want and not in_dump):
        return out
    judged = bool(want) and not is_issn(isbn) and comic.isbn_source != "manual"
    sources = sources_for(comic)
    asked = [isbn]
    while True:
        number = asked[-1]
        for source in sources:
            found = _answer(db, source, number, out, fresh=fresh and number == isbn, once=number != isbn)
            if found and judged and (why := against(comic, found)):
                log.info("ISBN lookup %s: %s has another book under it (%s)", number, LABELS[source], why)
                out["other"].setdefault(source, str(found.get("title") or ""))
                out["outcomes"][source] = NONE
            elif found:
                out["records"][source] = found
        if out["records"] or not judged or "unavailable" in out["outcomes"].values() or len(asked) > MAX_ALTERNATES:
            break
        more = next((i for i in own_alternates(comic) if i not in asked), None)
        if more is None:
            break
        asked.append(more)
    if out["records"]:
        out["isbn"] = asked[-1]
    if "cover" in want:
        for source in order(comic, "cover"):
            url = (out["records"].get(source) or {}).get("cover_url")
            if not url:
                continue
            try:
                got = fetch_cover(source, url)
            except Unavailable:
                got = None
            if got and cover_better(comic, got[1]):
                out["cover"] = (got[0], got[1], source)
                break
    return out


def all_unavailable(answer: dict) -> bool:
    """Every catalogue that would be asked could not be (0.90: a skipped keyless Google does not count)."""
    outcomes = [v for v in answer["outcomes"].values() if v != SKIPPED]
    return bool(outcomes) and all(v == "unavailable" for v in outcomes)


def asked_in_vain(answer: dict) -> bool:
    """A catalogue was asked and failed (not left out because of a pause): noted on the item, which is asked last the
    next time (``waiting_ids``)."""
    paused = answer.get("paused") or ()
    return any(v == "unavailable" and s not in paused for s, v in answer["outcomes"].items())


def asked_sources() -> tuple[str, ...]:
    """0.90: the catalogues a run may ask (keyless Google is never asked)."""
    return tuple(s for s in SOURCES if s != "google" or _google_key())


def all_paused() -> bool:
    """Every catalogue a run may ask is paused (the job stops, the scheduler does not queue one)."""
    return all(paused_until(s) for s in asked_sources())


def apply(db: Session, comic: Comic, answer: dict) -> list[str]:
    """Writes the answer of ``ask`` into ``comic`` (fill only, never a locked field; see the module text). Returns
    the fields filled. The caller re-read the comic and checked it is still the same book with the same ISBN."""
    from .book_authors import set_book_authors
    from .book_cycles import set_from_source
    from .book_types import add_ai_tags
    from .language import normalize
    from .library import fill_series_publisher, locked_fields, settle, unsure_fields

    kind = item_kind(comic)
    if kind == "comic":
        return _apply_comic(db, comic, answer)
    if kind == "magazine":
        return _apply_magazine(db, comic, answer)
    locked = locked_fields(comic)
    want = set(wanted(db, comic))
    guessed_title = "title" in unsure_fields(comic)
    values = merged(db, comic, answer["records"])
    filled: dict[str, str] = {}
    if "summary" in want and "summary" in values:
        comic.summary, filled["summary"] = values["summary"][0], values["summary"][1]
    if "year" in want and "year" in values:
        year = values["year"][0]
        if isinstance(year, int) and 1400 <= year <= utcnow().year + 1:
            comic.year, filled["year"] = year, values["year"][1]
    if "publisher_name" in want and "publisher_name" in values:
        comic.publisher_name, filled["publisher_name"] = values["publisher_name"]
        fill_series_publisher(db, comic)
    if "language" in want and "language" in values and (lang := normalize(str(values["language"][0]))):
        comic.language, comic.language_source, filled["language"] = lang, "isbn", values["language"][1]
    if "print_pages" in want and "print_pages" in values and (pages := page_count(comic, values["print_pages"][0])):
        comic.print_pages, filled["print_pages"] = pages, values["print_pages"][1]
    # 0.56 part 1's helpers: automatic values, never over the user's locks; the authors are linked and the book
    # moved into its cycle's series at once
    if "authors" in want and "authors" in values and \
            set_book_authors(db, comic, list(values["authors"][0]), values["authors"][1]):
        filled["authors"] = values["authors"][1]
    if "series" in want and "series" in values:
        name, volume = values["series"][0]
        if (cycle := cycle_of(db, name, volume, comic.id)) and \
                "cycle" in set_from_source(db, comic, cycle=cycle, volume=volume, source=values["series"][1]):
            filled["series"] = values["series"][1]
    if "tags" in want and "tags" in values and "genres" not in locked:
        names = subject_tags(db, list(values["tags"][0]))
        if names and add_ai_tags(db, comic, names):
            filled["tags"] = values["tags"][1]
    # a title that is only the file's shop slug (or junk metadata), or a guess of its name, takes the catalogue's (BN
    # first for a Polish book: Polish letters), cleaned like every book title; the stand-in series follows
    from .book_titles import _catalogue_title
    from .books import clean_book_title, file_stem, junk_meta_title, slug_like

    stem = file_stem(comic.file_name or "")
    if "title" not in locked and (guessed_title or slug_like(comic.title, stem) or junk_meta_title(comic.title, stem)):
        for source in order(comic, "series"):
            rec = answer["records"].get(source) or {}
            title, edition = clean_book_title(_catalogue_title(str(rec.get("title") or ""))) \
                if rec.get("title") else (None, None)
            if title and not slug_like(title, stem):
                follows = (comic.series_name or "").strip() in ("", (comic.title or "").strip()) \
                    or slug_like(comic.series_name, stem)
                series = title if follows and "series_name" not in locked else comic.series_name
                if comic.library is not None and not comic.library.is_dump:
                    from .book_titles import rename

                    rename(db, comic, {"title": title, "series": series, "number": comic.number, "edition": edition,
                                       "source": source}, by=f"job {JOB}")  # series in place, an undo
                else:
                    comic.title, comic.series_name = title, series
                    if "edition" not in locked:  # 0.77: the user's edit (also "none") stays
                        comic.edition = comic.edition or edition
                settle(comic, "title")
                filled["title"] = source
                break
    cover = answer.get("cover")
    if cover and "cover" in want and not cover_locked(comic):
        keep_online_cover(comic, cover[0], cover[2])
        filled["cover"] = cover[2]
    _note(comic, answer, filled)
    return list(filled)


def _year_ok(value) -> int | None:
    return value if isinstance(value, int) and 1400 <= value <= utcnow().year + 1 else None


def _proposed_before(db: Session, comic_id: int, text: str) -> bool:
    """0.90: a catalogue's description was offered for this comic already: a proposal from a catalogue
    (``isbn:*``) with the same text, whatever its status (the user rejected it: it never comes back; applied or
    pending: no second copy), or one the user edited and decided (its first text is gone: not offered again)."""
    from ..models import Proposal

    want = " ".join(text.split())
    rows = db.execute(select(Proposal.payload_json, Proposal.status).where(
        Proposal.kind == "description", Proposal.comic_id == comic_id, Proposal.source.like("isbn:%")))
    for payload, status in rows:
        try:
            data = json.loads(payload or "{}")
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        if " ".join(str(data.get("text") or "").split()) == want or (status != "pending" and data.get("_edited")):
            return True
    return False


def _apply_comic(db: Session, comic: Comic, answer: dict) -> list[str]:
    """A comic or manga volume (``COMIC_FIELDS``): empty, unlocked year, publisher and printed page
    count; the description becomes a pending proposal (never written into the comic here). ComicVine's values are
    never touched: only an empty field is filled (``wanted``), and nothing runs before ComicVine's turn."""
    from . import proposals
    from .library import fill_series_publisher

    want = set(wanted(db, comic))
    values = merged(db, comic, answer["records"])
    filled: dict[str, str] = {}
    proposed: dict[str, str] = {}
    if "year" in want and "year" in values and (year := _year_ok(values["year"][0])):
        comic.year, filled["year"] = year, values["year"][1]
    if "publisher_name" in want and "publisher_name" in values:
        comic.publisher_name, filled["publisher_name"] = values["publisher_name"]
        fill_series_publisher(db, comic)
    if "print_pages" in want and "print_pages" in values and (pages := page_count(comic, values["print_pages"][0])):
        comic.print_pages, filled["print_pages"] = pages, values["print_pages"][1]
    if "summary" in want and "summary" in values and not _proposed_before(db, comic.id, str(values["summary"][0])):
        source = values["summary"][1]
        proposals.add(db, "description", comic.id, {"text": str(values["summary"][0])}, f"isbn:{source}")
        proposed["summary"] = source
    _note(comic, answer, filled, proposed)
    return list(filled)


def _apply_magazine(db: Session, comic: Comic, answer: dict) -> list[str]:
    """A magazine issue (``MAGAZINE_FIELDS``) from the National Library's serial record."""
    from .book_types import add_ai_tags
    from .language import normalize
    from .library import get_or_create_publisher, locked_fields

    locked = locked_fields(comic)
    want = set(wanted(db, comic))
    values = merged(db, comic, answer["records"])
    filled: dict[str, str] = {}
    for_series = speaks_for_series(db, comic, answer["records"].get("bn"))  # 0.90
    if "publisher_name" in values:
        name, source = values["publisher_name"]
        if "publisher_name" in want:
            comic.publisher_name, filled["publisher_name"] = name, source
        series = comic.series
        if for_series and series is not None and series.publisher_id is None:
            pub = get_or_create_publisher(db, comic.publisher_name or name)
            series.publisher_id = pub.id if pub else None
    if "language" in want and "language" in values and (lang := normalize(str(values["language"][0]))):
        comic.language, comic.language_source, filled["language"] = lang, "isbn", values["language"][1]
    if "tags" in want and "tags" in values and "genres" not in locked:
        names = subject_tags(db, list(values["tags"][0]))
        if names and add_ai_tags(db, comic, names):
            filled["tags"] = values["tags"][1]
    if "series_description" in want and "series_description" in values and comic.series is not None \
            and for_series and series_rules.wants_description(comic.series):
        comic.series.description = str(values["series_description"][0])
        comic.series.description_source = "isbn"
        filled["series_description"] = values["series_description"][1]
    _note(comic, answer, filled)
    return list(filled)


def _title_key(text: str | None) -> str:
    """A serial's title as compared with a series name: its main title (before a subtitle ":" / ";" / "/" / "="),
    folded (case, diacritics, punctuation)."""
    return fold_title(re.split(r"\s[:;/=]\s?|\s?[:;/=]\s", text or "", maxsplit=1)[0])


def speaks_for_series(db: Session, comic: Comic, record: dict | None) -> bool:
    """0.90: an issue's ISSN may fill its SERIES' fields (publisher, description) only when it is the
    series' serial: the National Library's title is the series name (main titles, folded), or most of the series'
    issues with an ISSN have this one. A wrong ISSN of one issue (an advert's, a typo) fills that issue only."""
    series = comic.series
    if series is None or not comic.issn:
        return False
    name = _title_key(series.name)
    if name and record and record.get("title") and _title_key(str(record["title"])) == name:
        return True
    from sqlalchemy import func

    rows = dict(db.execute(select(Comic.issn, func.count(Comic.id)).where(
        Comic.series_id == series.id, Comic.issn.is_not(None), Comic.missing.is_(False),
        Comic.trashed.is_(False)).group_by(Comic.issn)).all())
    total = sum(rows.values())
    return total > 0 and rows.get(comic.issn, 0) * 2 > total


def meta_of(comic: Comic) -> dict:
    """``Comic.isbn_meta_json``: what the last lookup was told and what it filled."""
    try:
        meta = json.loads(comic.isbn_meta_json or "{}")
    except ValueError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _note(comic: Comic, answer: dict, filled: dict[str, str], proposed: dict[str, str] | None = None) -> None:
    key, ident = _meta_key(comic), lookup_id(comic)
    meta = meta_of(comic)
    if meta.get(key) != ident:
        meta = {}
    fields = {**(meta.get("fields") or {}), **filled}
    links = {s: _no_key(r.get("url")) for s, r in answer["records"].items() if r.get("url")}
    note = {key: ident, "at": utcnow().isoformat() + "Z", "sources": answer["outcomes"], "fields": fields,
            "links": {**(meta.get("links") or {}), **links}}
    if proposed or meta.get("proposed"):
        note["proposed"] = {**(meta.get("proposed") or {}), **(proposed or {})}
    if (other := answer["isbn"] if answer["records"] and answer["isbn"] != ident else meta.get("record_isbn")):
        note["record_isbn"] = other  # the alternate the records are of
    if answer.get("other"):
        note["other"] = answer["other"]
    comic.isbn_meta_json = json.dumps(note, ensure_ascii=False)
    outcomes = answer["outcomes"].values()
    if answer["records"]:
        comic.isbn_lookup = FOUND
    elif not answer["outcomes"]:
        comic.isbn_lookup = SKIPPED  # nothing left to fill: nobody was asked
    elif "unavailable" in outcomes:
        comic.isbn_lookup = None  # a catalogue could not be asked: the next run asks again
    else:
        comic.isbn_lookup = NONE


def detail(comic: Comic) -> dict:
    """For the book page: status, who filled what, the catalogues' pages, the printed page count, the cover's source."""
    key = _meta_key(comic)
    meta = meta_of(comic)
    if meta.get(key) != lookup_id(comic):
        meta = {}
    return {"status": comic.isbn_lookup, "at": meta.get("at"), "sources": meta.get("sources") or {},
            "fields": meta.get("fields") or {}, "links": meta.get("links") or {}, "print_pages": comic.print_pages,
            "cover_source": comic.cover_source, "proposed": meta.get("proposed") or {},
            "other": meta.get("other") or {}, "record_isbn": meta.get("record_isbn"),
            "kind": item_kind(comic), "by": key}


CLEARED = ("summary", "year", "publisher_name", "language", "print_pages")


def filled_by_record(db: Session, comic: Comic) -> dict[str, object]:
    """What the last lookup's records filled in ``comic`` and nobody has changed or locked since: field -> its value
    (``genres``: the names). Only fields that can simply be emptied: the authors, the series, the title and the cover hang
    together with other things and stay."""
    from .book_types import GENRE, GENRE_LOCK, fold
    from .language import normalize
    from .library import locked_fields
    from .publishers import canonical

    meta = meta_of(comic)
    fields = meta.get("fields")
    if not isinstance(fields, dict) or meta.get("issn"):
        return {}
    locked = locked_fields(comic)
    out: dict[str, object] = {}
    for field, source in fields.items():
        given = [value for isbn in (meta.get("record_isbn"), meta.get("isbn")) if isbn and source in SOURCES
                 and (value := (_cached_ever(db, source, isbn) or {}).get(RECORD_KEY.get(field, "")))]
        if field == "tags":
            own = sorted(t.name for t in comic.tags if t.kind == GENRE)
            if own and GENRE_LOCK not in locked and any(
                    {fold(n) for n in own} <= {fold(n) for n in subject_tags(db, list(subjects))} for subjects in given):
                out["genres"] = own
            continue
        value = getattr(comic, field) if field in CLEARED else None
        if value in (None, "") or field in locked:
            continue
        if field == "publisher_name":
            given += [canonical(db, str(name)[:255], book=True) for name in given]
        elif field == "language":
            given = [normalize(str(code)) for code in given] if comic.language_source == "isbn" else []
        if value in given or field == "print_pages":  # nothing else writes the printed pages
            out[field] = value
    return out


def clear_filled(db: Session, comic: Comic, filled: dict[str, object]) -> dict[int, list[str]]:
    """Empties the fields of ``filled`` (``filled_by_record``) in ``comic``, and in its other formats where they hold the
    same value unlocked (``ai_fill.share_with_formats`` had put it there): returned as {id: fields}."""
    from .book_types import GENRE
    from .library import locked_fields

    formats = db.scalars(select(Comic).where(Comic.book_id == comic.id, Comic.trashed.is_(False))) if comic.id else ()
    shared: dict[int, list[str]] = {}
    for item in (comic, *formats):
        for field, value in filled.items():
            if field == "genres":
                if item is comic:
                    item.tags = [t for t in item.tags if t.kind != GENRE]
            elif getattr(item, field) == value and (item is comic or field not in locked_fields(item)):
                setattr(item, field, None)
                if field == "language":
                    item.language_source = None
                if item is not comic:
                    shared.setdefault(item.id, []).append(field)
    return shared


def isbn_changed(comic: Comic, *, by_owner: bool = False) -> None:
    """``comic`` has got another ISBN: it is looked up again, and what the old one's record filled is emptied for it
    (``filled_by_record``), with the description proposals of the old one. When a reading or the AI changed the ISBN, only
    while the automatic lookup is on: nothing would fill the fields again otherwise."""
    from sqlalchemy.orm import object_session

    from . import proposals

    comic.isbn_lookup = None
    meta = meta_of(comic)
    if not meta.get("isbn") or comic.isbn == (meta.get("record_isbn") or meta["isbn"]):
        return
    db = object_session(comic)
    if db is None or not (by_owner or enabled(db)):
        return
    clear_filled(db, comic, filled_by_record(db, comic))
    proposals.withdraw(db, "description", comic.id, "isbn:")
    comic.isbn_meta_json = None


def enabled(db: Session) -> bool:
    from ..settings_store import get_setting

    return bool(get_setting(db, SETTING_AUTO))


def active(db: Session) -> bool:
    from ..models import Job

    return db.scalar(select(Job.id).where(Job.type == JOB, Job.status.in_(("queued", "running"))).limit(1)) is not None


def queue_if_due(now: float | None = None) -> int | None:
    """The scheduler (database only): the setting is on, books wait, no run is queued or running, the last run
    was queued more than EVERY ago, and at least one source is not paused."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting

    now = time.time() if now is None else now
    if all_paused():  # magazines ask the National Library only; 0.90: keyless Google is not asked
        return None
    with session_scope() as db:
        try:
            last = float(get_setting(db, SETTING_AT) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if now - last < EVERY or not enabled(db) or active(db) or not waiting_ids(db):
            return None
        set_setting(db, SETTING_AT, now)
    return jobs.enqueue(JOB)


def fold_title(text: str | None) -> str:
    """Shared with the book duplicates: case, diacritics and punctuation ignored ("C++" and "C#" are not "C")."""
    from .filename_parser import letter_signs

    text = unicodedata.normalize("NFKD", letter_signs(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).replace("ł", "l").replace("Ł", "L")
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())
