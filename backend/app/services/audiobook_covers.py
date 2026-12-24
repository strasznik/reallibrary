"""Covers of audiobooks that have none, from a linked book or from the internet.

What it does: an audiobook whose cover is the app's placeholder (``Audiobook.cover_source`` "placeholder": no picture
in its folder, none embedded in its first track) gets a picture FILE next to it: ``cover.jpg`` in a folder audiobook,
``<file stem>.jpg`` beside a single-file one (M4B/MP3). The scan's own folder-cover rule (``audiobooks._cover_image``,
``audiobooks._sidecars``) reads it from then on, so it survives a database loss and other players (Audiobookshelf)
see it too. Never over an existing file (the name is claimed by the rename itself: ``safe_move.rename_noreplace``),
never over an embedded or folder cover, never for an audiobook the user took a web cover away from.

Where a cover comes from, in this order (the first that matches wins):

1. a book of a Books library that tells the same work and has a real cover: linked by the user (``AudioLink``
   "linked"), or a confident name match (``audiobook_links.name_matches`` >= ``BOOK_MIN``, never a pair the user
   rejected). No network: the book's online cover (``isbn_lookup.online_cover_bytes``) or its stored cover;
* then online, each only while it is not paused:
2. **iTunes Search API** (Apple, free, no key; ``ITUNES_SEARCH``): ``media=audiobook&entity=audiobook`` (documented
   at performance-partners.apple.com/search-api: parameters ``term``, ``country``, ``media``, ``entity``, ``limit``;
   "approximately 20 calls per minute"). Checked by a real request: results carry
   ``wrapperType`` "audiobook", ``collectionName``, ``artistName`` and ``artworkUrl100`` (a 100x100 picture). The
   larger picture is the same address with ``600x600bb`` for ``100x100bb``: NOT documented by Apple (it worked at the
   time of writing), so the download is checked like any other and refused when it is not a picture of ``MIN_SIDE`` px.
   A local store (e.g. ``country=PL``) may list no audiobooks while the US store lists Polish ones too;
3. **Open Library** search (``/search.json?title=&author=``, documented at openlibrary.org/dev/docs/api/search) ->
   the work's ``cover_i`` -> ``covers.openlibrary.org/b/id/<id>-L.jpg?default=false`` (covers by id are not
   rate-limited, openlibrary.org/dev/docs/api/covers; ``default=false`` answers 404 instead of a blank picture). Through
   ``isbn_lookup._request``: the same throttle, pause and User-Agent as the ISBN lookup (one politeness budget);
4. **Google Books** (``q=intitle:..+inauthor:..``, developers.google.com/books/docs/v1/using), only with the user's
   key (``isbn_lookup._google_key``; keyless Google answers 429 "quota 0", so it is not asked, as the ISBN lookup
   does). A match's own volume (``/volumes/<id>``) names the larger pictures.

The match (``matches``): never the first hit blindly. A result counts only when its title is the audiobook's (same
folded main title and the same volume number, ``work_key``) AND one of its authors is the audiobook's author
(``authors.author_key``: "King Stephen" == "Stephen King"). An audiobook without an author takes only an exact title
from an audiobook source (iTunes) or a linked book. The audiobook's parts are cleaned first (``query_for``): "Series
- Author" in the author field is split when one side is a known or likely person, "Tom3" in the title is volume 3 of
that series, folder names fill a title that is only a volume number. An audiobook source comes before a book source.
The download must be a real picture (Pillow) of at least ``MIN_SIDE`` px on the short side; it is saved as JPEG.

When: job ``audiobook_covers`` (main lane, AUTO_RESUME: it only creates a file that is not there). The scheduler
queues it (``queue_if_due``) while the setting ``audiobook_web_covers`` is on and an audiobook waits, also right after
an audiobook scan found placeholders (``after_scan``); the user's "Find a cover online" on an audiobook's page queues
it for that audiobook, a book the user links to a placeholder queues it for the covers of linked books only
(``after_link``). A miss (asked, nothing matched) is remembered with its time (``Audiobook.web_cover_json``):
never asked again automatically (only the user's "Find a cover online"); a miss because a source
could not answer is asked again after a day. So is a cover that could not be put next to the audiobook ("not_saved": a
folder that cannot be written to, a picture there that cannot be shown - looked at before the web is asked). An
audiobook of a library whose disk is not there waits for the disk. "Remove the online cover" deletes the file the app wrote (only while it is unchanged)
and marks the audiobook "no_auto": no automatic search again, the picture's address is never taken again.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, iostats
from ..config import APP_NAME, APP_VERSION
from ..models import KIND_AUDIOBOOK, Audiobook, Comic, Library, utcnow
from . import audiobooks, isbn_lookup
from .authors import author_key
from .dump_search import fold
from .person_names import given_first, is_given

log = logging.getLogger(__name__)

JOB = "audiobook_covers"
SETTING_AUTO = "audiobook_web_covers"
SETTING_PAUSE = "_audiobook_cover_pause"
SETTING_AT = "_audiobook_covers_at"

FOUND, MISS, NO_AUTO, UNAVAILABLE = "found", "miss", "no_auto", "unavailable"
NOT_SAVED = "not_saved"  # a picture cannot be put next to it (``run_one``)
SOURCE_LABELS = {"book": "linked book", "itunes": "iTunes", "openlibrary": "Open Library", "google": "Google Books"}
BOOK_MIN = 0.85  # a name match of a book at least this sure (audiobook_links: same title + same author = 0.95)
EVERY = 600  # the scheduler queues a background run at most this often (seconds)
BATCH = 50  # audiobooks per background run
MIN_SIDE = 300  # a picture's shorter side at least this many pixels
# a smaller matching cover (e.g. Open Library's 200x314) beats the placeholder, but only when no
# source has one of MIN_SIDE: ``find`` keeps the first such match and takes it at the end
FALLBACK_MIN_SIDE = 150
MAX_SIDE = 1600  # a bigger picture is scaled down before it is saved
JPEG_QUALITY = 90
MAX_ASPECT = 2.0  # a "cover" more than twice as long as it is wide is not one

ITUNES_SEARCH = "https://itunes.apple.com/search"
ITUNES_COUNTRY = "US"
ITUNES_LIMIT = 25
ITUNES_INTERVAL = 3.5  # Apple: ~20 calls a minute
ITUNES_ART = re.compile(r"/\d+x\d+bb\.(?:jpg|jpeg|png|webp)$", re.IGNORECASE)
ITUNES_SIZE = "600x600bb.jpg"
PAUSE_ERROR = 3600  # no answer, 5xx: an hour
PAUSE_LIMITED = 86400  # 403 / 429: a day
TIMEOUT = 15.0
# names the app only (rule for new sources: no personal data in the User-Agent)
USER_AGENT = f"{APP_NAME}/{APP_VERSION} (self-hosted audiobook library)"
MAX_DOWNLOAD = 8 * 1024 * 1024

# Tests put an httpx.MockTransport here (no network in tests); isbn_lookup.TRANSPORT serves Open Library / Google.
TRANSPORT: httpx.BaseTransport | None = None


# --- titles and authors -----------------------------------------------------------------------------------------

# "t" = the catalogues' "T. 4" (Open Library writes Polish volumes so)
_VOL_WORD = r"(?:tom|tomik|t|part|cz|czesc|vol|volume|book|ksiega|tome|band|nr|numer|episode|odcinek)"
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11,
          "xii": 12, "xiii": 13, "xiv": 14, "xv": 15, "xvi": 16, "xvii": 17, "xviii": 18, "xix": 19, "xx": 20}
_NUM = r"(\d{1,3}|[ivx]{1,5})"
_VOL_ONLY = re.compile(rf"^(?:{_VOL_WORD}\s*{_NUM}|(\d{{1,3}}))$")  # a bare number only in digits
_VOL_END = re.compile(rf"(?:^|\s){_VOL_WORD}\s*{_NUM}$")
_SERIES_VOLUME = re.compile(rf"\s(?:{_VOL_WORD}\s*{_NUM}|\d{{1,2}})$")
_NOISE_WORDS = re.compile(r"\b(audiobook|audiobooki|audio book|ksiazka audio|mp3|m4b|unabridged|lektor|"
                          r"abridged|audiobook edition)\b")
_ARTICLE = re.compile(r"^(?:the|a|an)\s+")
# where the main title ends: ":", " - ", "(", "[", or ". "/", " before a volume marker ("Series. Tom 3")
_SPLIT = re.compile(r"\s*[:(\[]|\s+[-–—]\s+|[.,]\s+(?=(?i:tom|t\.|part|vol|volume|book|ksi[eę]ga|cz[eę][sś][cć])\b|(?i:t)\.)")
# "Who Moved the Ferry? A story of change": a question or a shout of three words or more is the main title too
_QUESTION = re.compile(r"[?!]+\s+(?=\S)")


def _number(token: str | None) -> int | None:
    if not token:
        return None
    if token.isdecimal():
        return int(token)
    return _ROMAN.get(token)


def _key(text: str) -> str:
    return " ".join(_NOISE_WORDS.sub(" ", fold(text)).split())


@dataclass(frozen=True)
class WorkKey:
    """A title as the match compares it: ``main`` (folded, no leading article, no volume marker), ``volume`` (of
    that main title: "Series. Tom 3", "Series (Tom 3)", "Tom3"), ``whole`` (all of it folded)."""
    main: str
    volume: int | None
    whole: str


def work_key(title: str | None) -> WorkKey:
    text = audiobooks.clean_name(title or "") if title else ""
    if not text:
        return WorkKey("", None, "")
    whole = _key(text)
    m = _SPLIT.search(text)
    question = _QUESTION.search(text)
    if question and (m is None or question.start() < m.start()) and len(text[:question.start()].split()) >= 3:
        m = question
    main_raw, rest_raw = (text[:m.start()], text[m.start():]) if m else (text, "")
    main, rest = _key(main_raw), _key(rest_raw)
    volume = None
    if (v := _VOL_ONLY.match(main)) is not None:
        if rest and not _VOL_ONLY.match(rest):
            main = rest  # "Tom 1 - Ostatnie życzenie": the book's own title; its number is the series'
        else:
            volume, main = _number(v.group(1) or v.group(2)), ""  # "Tom3": only a volume (the series is elsewhere)
    elif (v := _VOL_END.search(main)) is not None and v.start() > 0:
        main, volume = main[:v.start()].strip(), _number(v.group(1))  # "Szklany Ogród Tom 3"
    elif rest and (v := _VOL_ONLY.match(rest)) is not None:
        volume = _number(v.group(1) or v.group(2))  # "Series: Tom 3", "Series (3)", "Series. Tom III"
    # a longer rest is a subtitle or a series note ("(The Witcher, Book 1)"): its number is not this title's volume
    main = _ARTICLE.sub("", main)
    return WorkKey(main, volume, whole)


def after_series(title: str | None) -> WorkKey | None:
    """The key of "Title" in "Series 4: Title" or "Series. Tom 2 - Title": another name of the same work when the
    author is the same too. None without a volume before the title, or when the rest is only a volume or a short word."""
    text = audiobooks.clean_name(title or "")
    m = _SPLIT.search(text)
    if m is None:
        return None
    series, rest = text[:m.start()], text[m.end():].strip(" -–—:.")
    if not _SERIES_VOLUME.search(_key(series)):
        m = _SPLIT.search(rest)  # "Series" + "Tom 2" + "Title"
        if m is None or not volume_only(rest[:m.start()]):
            return None
        rest = rest[m.end():].strip(" -–—:.")
    key = work_key(rest)
    return key if len(key.main) >= 6 and not volume_only(rest) else None


def volume_only(text: str) -> bool:
    return bool(_VOL_ONLY.match(_key(text)))


_TRAILING_VOL = re.compile(r"[\s.,]+(?i:tom|t\.|part|vol\.?|volume|book|ksi[eę]ga|cz[eę][sś][cć])\s*(?:\d{1,3}|[IVX]{1,5})$")


def search_title(text: str) -> str:
    """The words to search for: the main title without a volume marker ("Series. Tom 3" -> "Series", "Tom 1 -
    Title" -> "Title", "The Hobbit (Lord of the Rings)" -> "The Hobbit")."""
    text = audiobooks.clean_name(text or "")
    parts = _SPLIT.split(text, maxsplit=1)
    first = parts[0].strip()
    if volume_only(first) and len(parts) > 1:
        first = _SPLIT.split(parts[1].strip(" -–—:([."), maxsplit=1)[0].strip()
    return _TRAILING_VOL.sub("", first).strip() or text


def author_keys(names: list[str]) -> set[str]:
    from .book_authors import split_names

    out = set()
    for name in names:
        for person in split_names(name or "") or ([name] if name else []):
            if (k := author_key(person)) and len(k) >= 3:
                out.add(k)
    return out


def known_people(db: Session) -> set[str]:
    """Author keys the library knows: book authors (``Author``) and the authors of library audiobooks."""
    from ..models import Author

    names = list(db.scalars(select(Author.name)))
    names += list(db.scalars(select(Audiobook.author).join(Library, Library.id == Audiobook.library_id)
                             .where(Library.is_dump.is_(False), Audiobook.author.is_not(None))))
    return {k for k in (author_key(n) for n in names if n and " - " not in n) if k}


def likely_person(text: str, known: set[str]) -> bool:
    """A name of a person: known to the library, or 2-4 capitalised words without digits with a known given name
    first or last ("Jarosław Zornicki", "King Stephen")."""
    text = (text or "").strip()
    if not text or re.search(r"\d", text):
        return False
    if author_key(text) in known:
        return True
    words = [w for w in re.split(r"[\s,]+", text) if w]
    if not 2 <= len(words) <= 4 or not all(w[:1].isupper() for w in words):
        return False
    return is_given(words[0], strict=True) or is_given(words[-1], strict=True)


_DASH = re.compile(r"\s+[-–—]\s+")


@dataclass
class Query:
    """What to look for: the main title as written (``title``) with its key and volume, the author(s)."""
    title: str
    key: WorkKey
    authors: list[str] = field(default_factory=list)
    keys: set[str] = field(default_factory=set)
    series: str | None = None

    @property
    def author(self) -> str:
        return self.authors[0] if self.authors else ""

    def as_dict(self) -> dict:
        return {"title": self.title, "volume": self.key.volume, "author": self.author or None,
                "series": self.series}


def _split_person(text: str, known: set[str]) -> tuple[str | None, str | None]:
    """"Series - Author" or "Author - Series": (person, the other side) when exactly one side is a person."""
    parts = _DASH.split(text, maxsplit=1)
    if len(parts) != 2:
        return None, None
    left, right = (p.strip() for p in parts)
    lp, rp = likely_person(left, known), likely_person(right, known)
    if lp and not rp:
        return left, right
    if rp and not lp:
        return right, left
    return None, None


def _folder_names(a: Audiobook) -> list[str]:
    """The audiobook's folder names, nearest first, below its library root or its Dump/Audiobooks folder."""
    path = Path(a.path)
    root = Path(a.library.path) if a.library is not None else path.anchor
    out = []
    probe = path if a.is_folder else path.parent
    if not a.is_folder:
        out.append(audiobooks.clean_name(path.stem))
    while probe != probe.parent and str(probe).startswith(str(root).rstrip("/") + "/"):
        if probe.name.lower() in audiobooks.DUMP_FOLDERS and probe.parent == Path(root):
            break
        out.append(audiobooks.clean_name(probe.name))
        probe = probe.parent
    return [n for n in out if n]


def query_for(db: Session, a: Audiobook, known: set[str] | None = None) -> Query | None:
    """The cleaned parts of an audiobook to search for; None when there is no title to search."""
    known = known_people(db) if known is None else known
    author = audiobooks.one_line(a.author or "")
    series = None
    if author and (person := _split_person(author, known))[0]:
        author, series = person
    title = audiobooks.one_line(a.title or "")
    key = work_key(title)
    if title and _DASH.search(title) and not key.volume:  # "Author - Title" in the title field
        person, other = _split_person(title, known)
        if person and (not author or author_key(person) == author_key(author)):
            author, title, key = author or person, other, work_key(other)
    names = _folder_names(a)
    if not key.main:
        # only a volume ("Tom3"): the series from the author field, else the nearest folder that is not a person
        # and not only a volume itself
        if not series:
            for name in names:
                if volume_only(name) or work_key(name).main == "":
                    continue
                person, other = _split_person(name, known)
                if person:
                    series, author = other, author or person
                    break
                if author and author_key(name) == author_key(author):
                    continue
                if likely_person(name, known):
                    author = author or name
                    continue
                series = name
                break
        if not series:
            return None
        skey = work_key(series)
        if not skey.main:
            return None
        key = WorkKey(skey.main, key.volume if key.volume is not None else skey.volume, _key(series))
        title = audiobooks.clean_name(series)
    if not author:
        for name in names[1:]:  # "<Author>/<Title>": the layout's author folder
            if likely_person(name, known):
                author = name
                break
    authors = [given_first(author)] if author else []
    q = Query(title=search_title(title), key=key, authors=authors, keys=author_keys([author]) if author else set(),
              series=series)
    return q if q.key.main else None


def _initials(name: str) -> set[str]:
    from .authors import name_words

    words = [w for w in name_words(name) if len(w) >= 2]
    return {"".join(w[0] for w in words), "".join(w[0] for w in reversed(words))} if len(words) >= 2 else set()


def folder_title(a: Audiobook, author: str, known: set[str]) -> str:
    """The audiobook's own folder (or file) name as a title: without the author on one side of " - " and without
    the author's initials at its end ("Cicha Polana-HL" of Hugo Lis -> "Cicha Polana")."""
    path = Path(a.path)
    name = audiobooks.clean_name(path.name if a.is_folder else path.stem)
    person, other = _split_person(name, known)
    if person and (not author or author_key(person) == author_key(author)):
        name = other
    m = re.search(r"\s*[-_–]\s*([A-ZĄĆĘŁŃÓŚŹŻ]{2,3})$", name) if author else None
    if m is not None and fold(m.group(1)).replace(" ", "") in _initials(author):
        name = name[:m.start()]
    return name.strip(" -–_.")


def queries_for(db: Session, a: Audiobook, known: set[str] | None = None) -> list[Query]:
    """What to search for, best first: the audiobook's own fields cleaned (``query_for``), then its folder name when
    that names another title (a tag title that is noise: "Pr@w" in a folder "Cicha Polana-HL")."""
    known = known_people(db) if known is None else known
    out = []
    if (q := query_for(db, a, known)) is not None:
        out.append(q)
    author = out[0].author if out else audiobooks.one_line(a.author or "")
    name = folder_title(a, author, known)
    key = work_key(name)
    if key.main and not volume_only(name) and (not out or key.main != out[0].key.main):
        out.append(Query(title=search_title(name), key=key, authors=[given_first(author)] if author else [],
                         keys=author_keys([author]) if author else set()))
    return out


# --- the match ----------------------------------------------------------------------------------------------------

@dataclass
class Candidate:
    source: str
    title: str
    authors: list[str]
    image_url: str | None
    audiobook: bool = False  # the source says it is an audiobook (a square cover)
    ref: str | None = None  # Google: the volume id (its own record names the larger pictures)


def matches(q: Query, c: Candidate) -> bool:
    """The rule: same work (folded main title AND volume number) and the same author. An audiobook without an author
    takes only an exact title from an audiobook source."""
    ck = work_key(c.title)
    if not ck.main or not q.key.main:
        return False
    same_title = ck.main == q.key.main and ck.volume == q.key.volume
    if not same_title:
        return False
    if q.keys:
        return bool(q.keys & author_keys(c.authors))
    return c.audiobook and ck.whole == q.key.whole  # no author: only the very same title of an audiobook


# --- the HTTP side of iTunes: throttle, pause (Open Library and Google go through isbn_lookup._request) -------------

_lock = threading.Lock()
_last = 0.0
_paused_until = 0.0
_pause_loaded = False


class Unavailable(Exception):
    """A source cannot be asked now: nothing is remembered as a miss, the audiobook waits."""


def _load_pause() -> None:
    global _pause_loaded, _paused_until
    if _pause_loaded:
        return
    from ..db import session_scope
    from ..settings_store import get_setting

    try:
        with session_scope() as db:
            stored = get_setting(db, SETTING_PAUSE) or {}
        if isinstance(stored, dict) and isinstance(stored.get("itunes"), (int, float)):
            _paused_until = max(_paused_until, float(stored["itunes"]))
    except Exception:
        log.exception("Audiobook covers: cannot read the stored pause")
    _pause_loaded = True


def itunes_paused() -> float:
    _load_pause()
    return _paused_until if _paused_until > time.time() else 0.0


def _pause_itunes(seconds: float, why: str) -> None:
    global _paused_until
    from ..db import session_scope
    from ..settings_store import set_setting

    _load_pause()
    _paused_until = max(_paused_until, time.time() + seconds)
    log.warning("Audiobook covers: iTunes paused for %d min (%s)", seconds // 60, why)
    try:
        with session_scope() as db:
            set_setting(db, SETTING_PAUSE, {"itunes": _paused_until})
    except Exception:
        log.exception("Audiobook covers: cannot store the pause")


def reset_state() -> None:
    """Tests: no pause, no throttle wait carried from one test to the next."""
    global _last, _paused_until, _pause_loaded
    _last, _paused_until, _pause_loaded = 0.0, 0.0, True


def _itunes_get(url: str, *, binary: bool = False):
    """One GET to Apple (the search or an artwork address): one at a time, ``ITUNES_INTERVAL`` apart; 403/429
    pause a day, no answer or 5xx an hour. JSON (or bytes), None for a 404."""
    global _last
    if itunes_paused():
        raise Unavailable("iTunes is paused")
    with _lock:
        wait = ITUNES_INTERVAL - (time.monotonic() - _last)
        if wait > 0 and TRANSPORT is None:
            time.sleep(wait)
        _last = time.monotonic()
        try:
            with httpx.Client(transport=TRANSPORT, timeout=TIMEOUT, follow_redirects=True,
                              headers={"User-Agent": USER_AGENT}) as client:
                resp = client.get(url)
        except httpx.HTTPError as exc:
            _pause_itunes(PAUSE_ERROR, f"no answer: {exc.__class__.__name__}")
            raise Unavailable(f"iTunes did not answer ({exc.__class__.__name__})") from None
    if resp.status_code == 404:
        return None
    if resp.status_code in (403, 429):
        _pause_itunes(PAUSE_LIMITED, f"HTTP {resp.status_code}")
        raise Unavailable(f"iTunes refused the request (HTTP {resp.status_code})")
    if resp.status_code >= 500:
        _pause_itunes(PAUSE_ERROR, f"HTTP {resp.status_code}")
        raise Unavailable(f"iTunes answered HTTP {resp.status_code}")
    if resp.status_code >= 400:
        return None
    if binary:
        return resp.content if len(resp.content) <= MAX_DOWNLOAD else None
    try:
        return resp.json()
    except ValueError:
        raise Unavailable("iTunes sent no JSON") from None


# --- the sources ----------------------------------------------------------------------------------------------------

def _term(q: Query) -> str:
    return " ".join(x for x in (q.title, q.author) if x)


def itunes_candidates(q: Query) -> list[Candidate]:
    params = {"term": _term(q), "media": "audiobook", "entity": "audiobook", "country": ITUNES_COUNTRY,
              "limit": ITUNES_LIMIT}
    data = _itunes_get(f"{ITUNES_SEARCH}?{urlencode(params)}")
    out = []
    for r in (data or {}).get("results") or []:
        if not isinstance(r, dict) or r.get("wrapperType") != "audiobook":
            continue
        art = r.get("artworkUrl100") or r.get("artworkUrl60")
        big = ITUNES_ART.sub("/" + ITUNES_SIZE, art) if isinstance(art, str) and ITUNES_ART.search(art) else None
        out.append(Candidate("itunes", str(r.get("collectionName") or ""), [str(r.get("artistName") or "")],
                             big if big and big.startswith("https://") else None, audiobook=True))
    return out


def openlibrary_candidates(q: Query) -> list[Candidate]:
    params = {"title": q.title, "limit": 20, "fields": "key,title,subtitle,author_name,cover_i"}
    if q.author:
        params["author"] = q.author
    data = isbn_lookup._request("openlibrary", f"https://openlibrary.org/search.json?{urlencode(params)}")
    out = []
    for d in (data or {}).get("docs") or []:
        if not isinstance(d, dict):
            continue
        title = str(d.get("title") or "")
        if d.get("subtitle"):
            title = f"{title}: {d['subtitle']}"
        cid = d.get("cover_i")
        url = f"https://covers.openlibrary.org/b/id/{cid}-L.jpg?default=false" if isinstance(cid, int) and cid > 0 else None
        out.append(Candidate("openlibrary", title, [str(n) for n in d.get("author_name") or [] if n], url))
    return out


def google_candidates(q: Query) -> list[Candidate]:
    key = isbn_lookup._google_key()
    if not key:
        return []  # keyless Google answers 429 "quota 0": not asked (as the ISBN lookup does)
    terms = f'intitle:"{q.title}"' + (f' inauthor:"{q.author}"' if q.author else "")
    url = (f"https://www.googleapis.com/books/v1/volumes?q={quote(terms)}&maxResults=10&printType=books"
           f"&key={quote(key, safe='')}")
    data = isbn_lookup._request("google", url)
    out = []
    for item in (data or {}).get("items") or []:
        info = item.get("volumeInfo") or {} if isinstance(item, dict) else {}
        title = str(info.get("title") or "")
        if info.get("subtitle"):
            title = f"{title}: {info['subtitle']}"
        out.append(Candidate("google", title, [str(n) for n in info.get("authors") or [] if n], None,
                             ref=str(item.get("id") or "") or None))
    return out


def _google_image(c: Candidate) -> str | None:
    """The largest picture a matched Google volume names (its own record; the search answer has only thumbnails)."""
    if not c.ref or not re.fullmatch(r"[\w-]{4,40}", c.ref):
        return None
    key = isbn_lookup._google_key()
    data = isbn_lookup._request("google", f"https://www.googleapis.com/books/v1/volumes/{c.ref}"
                                + (f"?key={quote(key, safe='')}" if key else ""))
    links = ((data or {}).get("volumeInfo") or {}).get("imageLinks") or {}
    url = links.get("extraLarge") or links.get("large") or links.get("medium")
    if not isinstance(url, str):
        return None
    return re.sub(r"&edge=curl", "", url.replace("http://", "https://"))


WEB_SOURCES = ("itunes", "openlibrary", "google")
_FINDERS = {"itunes": itunes_candidates, "openlibrary": openlibrary_candidates, "google": google_candidates}


def source_paused(source: str) -> bool:
    if source == "itunes":
        return bool(itunes_paused())
    if source == "google" and not isbn_lookup._google_key():
        return True
    return bool(isbn_lookup.paused_until(source))


def _download(c: Candidate, url: str) -> bytes | None:
    if not url.startswith("https://"):
        return None
    if c.source == "itunes":
        return _itunes_get(url, binary=True)
    return isbn_lookup._request(c.source, url, binary=True)


# --- pictures -------------------------------------------------------------------------------------------------------

def as_jpeg(data: bytes | None, min_side: int = MIN_SIDE) -> bytes | None:
    """A downloaded or copied picture as the JPEG to save: a real picture (Pillow), at least ``min_side`` px on the
    short side (``MIN_SIDE``; ``find`` asks ``FALLBACK_MIN_SIDE`` for its fallback), not more than ``MAX_ASPECT`` long, not the app's own placeholder; scaled down to ``MAX_SIDE``."""
    from PIL import Image

    from .images import open_image

    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        img = open_image(data)
        img.load()
    except Exception:  # noqa: BLE001 - not a picture
        return None
    w, h = img.size
    if min(w, h) < min_side or max(w, h) > MAX_ASPECT * min(w, h):
        return None
    if isbn_lookup._looks_like_placeholder(data):
        return None
    if max(w, h) > MAX_SIDE:
        scale = MAX_SIDE / max(w, h)
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


# --- state per audiobook ----------------------------------------------------------------------------------------------

def state(a: Audiobook) -> dict:
    try:
        value = json.loads(a.web_cover_json or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _set_state(a: Audiobook, **values) -> None:
    keep = {k: v for k, v in state(a).items() if k == "rejected"}
    a.web_cover_json = json.dumps(keep | {k: v for k, v in values.items() if v is not None}
                                  | {"at": utcnow().isoformat(timespec="seconds") + "Z"}, ensure_ascii=False)


def _at(st: dict):
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(st.get("at") or "").rstrip("Z"))
    except ValueError:
        return None


def wanted(a: Audiobook, *, manual: bool = False, linked: bool = False) -> str | None:
    """Why the audiobook is NOT looked up now (None = it is): no placeholder, gone, the user removed a web cover
    (automatic runs only), a recent miss (automatic runs only; ``linked``: a book linked since has not been asked)."""
    if a.trashed or a.missing:
        return "gone"
    if a.cover_source != "placeholder":
        return "has a cover"
    if a.error or not a.track_count:
        return "no playable audio"
    if a.library is None or not (a.library.is_dump or a.library.kind == KIND_AUDIOBOOK):
        return "not an audiobook library"
    if manual:
        return None
    st = state(a)
    if st.get("state") in (NO_AUTO, FOUND):
        # FOUND and a placeholder again: the picture went (by hand, outside the app): the user's choice
        return "the owner removed its cover"
    if st.get("state") in (MISS, NOT_SAVED) and not linked:
        # "nothing matched" is not asked again on its own, only by "Find a cover online"; a miss
        # because a source could not answer (``retry_days``) is asked again once that time is over
        days = st.get("retry_days")
        if not isinstance(days, int):
            return "nothing matched (search again by hand)"
        if (at := _at(st)) is not None and utcnow() - at < timedelta(days=days):
            return "asked recently"
    return None


def _due_query():
    return (select(Audiobook).join(Library, Library.id == Audiobook.library_id)
            .where(Audiobook.cover_source == "placeholder", Audiobook.missing.is_(False),
                   Audiobook.trashed.is_(False), Library.enabled.is_(True))
            .order_by(Audiobook.id))


def due_ids(db: Session, limit: int | None = None) -> list[int]:
    """The audiobooks an automatic run asks for. Those of a library whose disk is not there wait for it: found covers
    could not be saved, and the first ``BATCH`` would be asked again and again."""
    from . import library_disk

    out: list[int] = []
    away: dict[int, bool] = {}
    for a in db.scalars(_due_query()):
        if wanted(a) is None:
            if a.library_id not in away:
                away[a.library_id] = library_disk.away(db, a.library)
            if away[a.library_id]:
                continue
            out.append(a.id)
            if limit and len(out) >= limit:
                break
    return out


# --- finding a cover ----------------------------------------------------------------------------------------------

@dataclass
class Found:
    source: str
    data: bytes  # the JPEG to save
    url: str
    title: str = ""


@dataclass
class Outcome:
    found: Found | None = None
    unavailable: list[str] = field(default_factory=list)  # sources that could not be asked
    asked: list[str] = field(default_factory=list)
    query: dict | None = None
    reason: str | None = None


def _book_cover(db: Session, a: Audiobook, q: Query | None, rejected: set[str], *, linked: bool = False) -> Found | None:
    """A linked book's real cover, else (not with ``linked``) the cover of a book that matches by name (>= BOOK_MIN,
    not rejected)."""
    from . import audiobook_links as links
    from . import pages

    rows = links.decided(db, audiobook_id=a.id)
    ids = [bid for (bid, _aid), r in rows.items() if r.status == links.LINKED]
    refused = {bid for (bid, _aid), r in rows.items() if r.status == links.REJECTED}
    if not linked:
        index = links.book_index(db)  # also for a Dump audiobook: its book may be in the library already
        probes = [a]
        if q is not None:
            title = f"{q.title} - Tom {q.key.volume}" if q.key.volume else q.title
            probes.append(SimpleNamespace(title=title, author=q.author or None))
        for probe in probes:
            for bid, conf in links.name_matches(index, probe):
                if conf >= BOOK_MIN and bid not in refused and bid not in ids:
                    ids.append(bid)
    for bid in ids:
        if f"book:{bid}" in rejected:
            continue
        book = db.scalar(links.books_query().where(Comic.id == bid))
        if book is None or isbn_lookup.has_placeholder(book):
            continue
        data = isbn_lookup.online_cover_bytes(book)
        if data is None:
            try:
                data = pages.cover_bytes(book)
            except Exception:  # noqa: BLE001 - its cover cannot be read now: the next book, or the web
                data = None
        if (jpeg := as_jpeg(data)) is not None:
            return Found("book", jpeg, f"book:{bid}", links.book_title(book))
    return None


def find(db: Session, a: Audiobook, *, sources: tuple[str, ...] = WEB_SOURCES, linked: bool = False) -> Outcome:
    """The cover for ``a`` (no file written): a linked or matching book first, then the web sources in order, each
    with the audiobook's queries (``queries_for``) best first. ``linked``: only from its linked books, no network."""
    out = Outcome()
    if linked:
        out.found = _book_cover(db, a, None, set(state(a).get("rejected") or []), linked=True)
        return out
    qs = queries_for(db, a)
    out.query = qs[0].as_dict() if qs else None
    rejected = set(state(a).get("rejected") or [])
    found = None
    for q in qs or [None]:
        if (found := _book_cover(db, a, q, rejected)) is not None:
            break
    if found is not None:
        out.found = found
        return out
    if not qs:
        out.reason = "no title to search for"
        return out
    db.commit()  # nothing open while the web answers
    small: Found | None = None  # the first matching cover under MIN_SIDE: taken only when nothing bigger matches
    for source in sources:
        if source_paused(source):
            if not (source == "google" and not isbn_lookup._google_key()):
                out.unavailable.append(source)
            continue
        try:
            for q in qs:
                cands = _FINDERS[source](q)
                if source not in out.asked:
                    out.asked.append(source)
                for c in cands:
                    if not matches(q, c):
                        continue
                    url = c.image_url or (_google_image(c) if c.source == "google" else None)
                    if not url or url in rejected:
                        continue
                    data = _download(c, url)
                    jpeg = as_jpeg(data)
                    if jpeg is not None:
                        out.found = Found(source, jpeg, url, c.title)
                        return out
                    if small is None and (little := as_jpeg(data, FALLBACK_MIN_SIDE)) is not None:
                        small = Found(source, little, url, c.title)
        except (Unavailable, isbn_lookup.Unavailable) as exc:
            log.info("Audiobook covers: %s for %s: %s", SOURCE_LABELS[source], a.id, exc)
            out.unavailable.append(source)
    if small is not None:
        out.found = small
        return out
    out.reason = "nothing matched"
    return out


# --- writing the file -------------------------------------------------------------------------------------------------

def target_path(a: Audiobook) -> Path:
    """``cover.jpg`` in a folder audiobook, ``<file stem>.jpg`` beside a single file; an in-place audiobook's in the
    data folder (``audiobooks.extra_cover``)."""
    extra = audiobooks.extra_cover(a)
    if extra is not None:
        extra.parent.mkdir(parents=True, exist_ok=True)
        return extra
    path = Path(a.path)
    return path / "cover.jpg" if a.is_folder else path.with_suffix(".jpg")


def write_new(path: Path, data: bytes) -> None:
    """A new file at ``path``, never over anything (FileExistsError when the name is taken): a hidden ``.part``
    written and synced first, then renamed onto the free name only (``safe_move.rename_noreplace``)."""
    from . import atomic, safe_move

    from .write_guard import guard_write

    guard_write(path, "write a cover picture")  # never beside an in-place audiobook (target_path keeps it out)
    part = path.parent / f".rc-upload-{secrets.token_hex(8)}.part"
    try:
        with open(part, "xb") as f:
            f.write(data)
            f.flush()
            import os

            os.fsync(f.fileno())
        safe_move.rename_noreplace(part, path)
        atomic.fsync_dir(path.parent)
    finally:
        part.unlink(missing_ok=True)
    iostats.record("file_write")


def save(db: Session, a: Audiobook, found: Found) -> Path:
    """Writes the found cover next to the audiobook and shows it; the caller holds FILES_LOCK and DUMP_LOCK with
    nothing open, this commits. ValueError when the audiobook got a cover or a picture meanwhile (nothing written)."""
    unit = audiobooks.unit_of(a)
    if unit is None:
        raise FileNotFoundError(f"Not on disk any more: {a.path}")
    if unit.images:
        raise ValueError("A picture is next to the audiobook already")
    target = target_path(a)
    if any(target.with_suffix(ext).exists() for ext in audiobooks.IMAGE_EXTS):
        raise ValueError("A picture of that name is there already")
    stamp_before = audiobooks.unit_stamp(unit)
    write_new(target, found.data)
    try:
        audiobooks.refresh_cover(a, audiobooks.unit_of(a) or unit, stamp_before)
        _set_state(a, state=FOUND, source=found.source, file=target.name,
                   sha1=hashlib.sha1(found.data).hexdigest(), url=found.url, title=found.title or None)
        db.commit()
    except BaseException:
        db.rollback()
        target.unlink(missing_ok=True)  # our own file, just written
        raise
    audit.record("cover", None, target.name, found.url, target, audiobook=a.id, source=found.source)
    return target


def remove(db: Session, a: Audiobook) -> Path:
    """The user's "Remove the online cover": deletes the picture the app wrote (only while it is the same file:
    same name and content), shows the placeholder again and marks the audiobook "no_auto" (never looked up again
    automatically, that picture never taken again). The caller holds the file locks; this commits."""
    st = state(a)
    if st.get("state") != FOUND or not st.get("file"):
        raise ValueError("This audiobook has no cover the app found online")
    extra = audiobooks.extra_cover(a, reading=True)
    folder = extra.parent if extra is not None else Path(a.path) if a.is_folder else Path(a.path).parent
    target = folder / st["file"]
    try:
        data = target.read_bytes()
    except OSError:
        data = None
    if data is not None and hashlib.sha1(data).hexdigest() != st.get("sha1"):
        raise ValueError("The picture was changed since the app saved it: remove it by hand if you want it gone")
    unit = audiobooks.unit_of(a)
    stamp_before = audiobooks.unit_stamp(unit) if unit is not None else None
    if data is not None:
        target.unlink()
        iostats.record("file_delete")
    rejected = sorted(set(st.get("rejected") or []) | {st.get("url")} - {None})
    a.web_cover_json = json.dumps({"state": NO_AUTO, "rejected": rejected, "removed": st.get("file"),
                                   "at": utcnow().isoformat(timespec="seconds") + "Z"}, ensure_ascii=False)
    if unit is not None:
        audiobooks.refresh_cover(a, audiobooks.unit_of(a) or unit, stamp_before)
    db.commit()
    if data is not None:
        audit.record("delete", None, target.name, target, None, audiobook=a.id, reason="online cover removed")
    return target


def detail(a: Audiobook) -> dict | None:
    """For the audiobook's page: where its cover came from when the app found it online, or that it is not looked
    up automatically any more."""
    st = state(a)
    if not st:
        return None
    return {"state": st.get("state"), "source": st.get("source"), "file": st.get("file"), "at": st.get("at"),
            "title": st.get("title"), "can_remove": st.get("state") == FOUND and a.cover_source == "folder"}


# --- the job ----------------------------------------------------------------------------------------------------------

def run_one(db: Session, a: Audiobook, *, manual: bool = False, linked: bool = False) -> str:
    """Looks up one audiobook and saves what matched: "found", "miss", "unavailable" or why it was skipped. Takes
    FILES_LOCK then DUMP_LOCK (after the user's waiting actions) only around the write."""
    from .. import jobs, locks
    from . import library_disk

    why = wanted(a, manual=manual, linked=linked)
    if why is not None:
        return why
    path, aid = a.path, a.id
    unit = audiobooks.unit_of(a)
    if unit is None:
        if library_disk.away(db, a.library):
            raise library_disk.LibraryAway(path)
        raise FileNotFoundError(_not_saved(db, a, jobs.FILE_NOT_THERE))
    if unit.images:  # one that cannot be shown: nothing is written over it, so nobody is asked
        return _not_saved(db, a, "a picture is there already")
    outcome = find(db, a, linked=linked)
    if outcome.found is None and linked:
        return "its linked books have no cover"  # no search was made: not a miss
    if outcome.found is None:
        if outcome.unavailable and not outcome.asked:
            return UNAVAILABLE  # nobody could be asked: not a miss, the next run asks
        db.refresh(a)
        # a source that could not answer: asked again after a day (the others are not asked every run meanwhile)
        _set_state(a, state=MISS, note=outcome.reason, query=outcome.query,
                   retry_days=1 if outcome.unavailable else None)
        db.commit()
        return MISS
    db.commit()
    if not locks.FILES_LOCK.acquire(timeout=60):
        return UNAVAILABLE
    try:
        with locks.background_hold():
            a = db.get(Audiobook, aid)
            if a is not None:
                db.refresh(a)  # the user may have edited or moved it while the web answered
            if a is None or a.path != path or wanted(a, manual=manual, linked=linked) is not None:
                return "changed meanwhile"
            try:
                save(db, a, outcome.found)
            except (ValueError, FileExistsError, FileNotFoundError) as exc:
                db.rollback()
                log.info("Audiobook covers: %s not saved: %s", path, exc)
                return _not_saved(db, a, "a picture is there already")
            except OSError as exc:  # a folder that cannot be written to, a full disk
                db.rollback()
                _not_saved(db, a, exc.strerror or str(exc))
                raise
    finally:
        locks.FILES_LOCK.release()
    log.info("Audiobook covers: %s got a cover from %s (%s)", path, SOURCE_LABELS[outcome.found.source],
             outcome.found.url)
    return FOUND


def _not_saved(db: Session, a: Audiobook, why: str) -> str:
    """Remembered, so that the web is not asked for the same picture every few minutes: tried again after a day."""
    _set_state(a, state=NOT_SAVED, note=why, retry_days=1)
    db.commit()
    return why


def enabled(db: Session) -> bool:
    from ..settings_store import get_setting

    value = get_setting(db, SETTING_AUTO)
    return True if value is None else bool(value)


def active(db: Session) -> bool:
    from ..models import Job

    return db.scalar(select(Job.id).where(Job.type == JOB, Job.status.in_(("queued", "running"))).limit(1)) is not None


def all_paused() -> bool:
    return all(source_paused(s) for s in WEB_SOURCES)


def queue_if_due(now: float | None = None, *, after_scan: bool = False) -> int | None:
    """The scheduler (database only, but for a look whether the disk of a waiting audiobook is there): the setting is on,
    audiobooks wait, no run is queued or running, the last background run was queued more than EVERY ago
    (``after_scan``: right away), and a source can be asked. Returns the job id."""
    from .. import jobs
    from ..db import session_scope
    from ..settings_store import get_setting, set_setting

    now = time.time() if now is None else now
    with session_scope() as db:
        try:
            last = float(get_setting(db, SETTING_AT) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if (not after_scan and now - last < EVERY) or not enabled(db) or active(db):
            return None
        if all_paused():  # every web source paused (or keyless Google): a run would only wait
            return None
        if not due_ids(db, 1):  # last: it looks whether the disk of a waiting audiobook is there
            return None
        set_setting(db, SETTING_AT, now)
    return jobs.enqueue(JOB)


def after_link(db: Session, a: Audiobook) -> int | None:
    """The user linked a book to the audiobook: while it shows the placeholder it takes that book's cover (no search
    online), also after a miss. Only with the setting on (it puts a picture next to the files). Returns the job id."""
    from .. import jobs

    if not enabled(db) or wanted(a, linked=True) is not None:
        return None
    return jobs.enqueue(JOB, {"audiobook_ids": [a.id], "linked": True}, by_owner=True)


def after_scan(changed_ids: list[int]) -> None:
    """An audiobook scan read new or changed audiobooks: when one of them shows the placeholder, the job is queued
    (never fails the scan)."""
    if not changed_ids:
        return
    try:
        from ..db import session_scope

        with session_scope() as db:
            if not db.scalar(select(Audiobook.id).where(Audiobook.id.in_(changed_ids),
                                                        Audiobook.cover_source == "placeholder").limit(1)):
                return
        queue_if_due(after_scan=True)
    except Exception:
        log.exception("Audiobook covers: cannot queue the lookup after a scan")
