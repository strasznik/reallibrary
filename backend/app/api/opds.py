"""OPDS 1.2 catalog with the Page Streaming Extension (PSE) for comic readers such as
Panels, Chunky and KOReader.

Auth: HTTP Basic with the account's username and a per-device API key as the
password, or the key in the URL (``/opds/key/<key>/``) for clients without auth
support. Mounted twice in main.py: under ``/opds`` and ``/opds/key/{key}``.
"""

import base64
import hashlib
import io
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session, aliased, lazyload, selectinload

from ..config import APP_NAME
from ..library_access import bind_user
from ..db import get_db, saved_at_once
from ..models import (FMT_ATTACHMENT, KEY_SCOPE_OPDS, ROLE_ATTACHMENT, ROLE_FORMAT, VOLUME_FORMATS, ApiKey, Comic, Library,
                      list_load, ReadProgress, Series, series_page_load, User, utcnow)
from ..security import accounts, current_user, current_user_optional, name_key
from ..services import book_places, images, pages
from ..services.archive import ArchiveError
from ..services.books import is_page_archive
from ..services.browse_sort import by_name, ignores_articles
from .common import file_version, open_library, PathId, progress_map, series_order

router = APIRouter(tags=["opds"])
keys_router = APIRouter(prefix="/api/keys", tags=["api-keys"])

NAV = "application/atom+xml;profile=opds-catalog;kind=navigation"
ACQ = "application/atom+xml;profile=opds-catalog;kind=acquisition"
PAGE_SIZE = 50
MIME_BY_EXT = {
    ".cbz": "application/vnd.comicbook+zip", ".zip": "application/zip",
    ".cbr": "application/vnd.comicbook-rar", ".rar": "application/vnd.rar",
    ".cb7": "application/x-cb7", ".7z": "application/x-7z-compressed",
    ".cbt": "application/x-cbt", ".tar": "application/x-tar",
    ".pdf": "application/pdf", ".epub": "application/epub+zip",
    ".mobi": "application/x-mobipocket-ebook", ".azw": "application/vnd.amazon.ebook",
    ".azw3": "application/vnd.amazon.mobi8-ebook", ".fb2": "application/x-fictionbook+xml",
    ".kepub": "application/kepub+zip", ".prc": "application/x-mobipocket-ebook", ".pdb": "application/vnd.palm",
    ".fb2.zip": "application/x-zip-compressed-fb2", ".djvu": "image/vnd.djvu", ".djv": "image/vnd.djvu",
    ".txt": "text/plain", ".rtf": "application/rtf", ".html": "text/html", ".htm": "text/html",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".m4b": "audio/mp4", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
}


# --- auth ------------------------------------------------------------------------------

def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def lan_hash(user_id: int, password: str) -> str:
    """0.70: a LAN-only password is stored per user (two users may pick the same short one). Its row is found by
    ``lan_key_user`` only: ``_user_for_key`` leaves these rows out."""
    return hashlib.sha256(f"lan:{user_id}:{password}".encode()).hexdigest()


LAN_MIN, LAN_MAX = 4, 64


def reading_app_key():
    """1.7: the keys of reading apps (OPDS, KOSync / CrossPoint Sync, now reading); a row made before the scope column
    has none. An AI client's key (scope "mcp", api/mcp.py) never opens the catalog, the files or the sync."""
    return or_(ApiKey.scope.is_(None), ApiKey.scope == KEY_SCOPE_OPDS)


def lan_key_user(db: Session, username: str, password: str, request: Request) -> User | None:
    """0.70: the user whose LAN-only password this is, only from a private address (services/client_ip.py)."""
    from ..services.client_ip import is_lan

    if not username or not (LAN_MIN <= len(password) <= LAN_MAX):
        return None
    hashes = [lan_hash(user.id, password) for user in accounts(db, username)]
    row = db.scalar(select(ApiKey).where(ApiKey.lan_only.is_(True), reading_app_key(), ApiKey.key_hash.in_(hashes)))
    if row is None or not is_lan(request):
        return None
    request.state.opds_exts = {e for e in (row.formats or "").split(",") if e} or None
    now = utcnow()
    if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=15):
        row.last_used_at = now
        db.commit()
    return bind_user(db, row.user)


def _user_for_key(db: Session, key: str, request: Request | None = None) -> User | None:
    """The user of a generated key. Never of a home-network password: that one counts with the user's name, from a
    private address (``lan_key_user``)."""
    row = db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(key.strip()), ApiKey.lan_only.is_not(True),
                                         reading_app_key()))
    if row is None:
        return None
    if request is not None:  # a key for an e-paper reader opens only the file types it reads (".epub")
        request.state.opds_exts = {e for e in (row.formats or "").split(",") if e} or None
    now = utcnow()
    # "last used" is informational: one write per quarter hour, not one per streamed page
    if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=15):
        row.last_used_at = now
        db.commit()
    return bind_user(db, row.user)


TOO_MANY_WRONG = "Too many wrong passwords; try again in a few minutes"


def device_user(request: Request, db: Session, session_user: User | None, keys: list[str | None]) -> User:
    """The user of a reading app's request: a generated key (one of ``keys``: from the address or a header, or the
    password of HTTP Basic), a home-network password (HTTP Basic), or the browser's session.

    0.70: an address with repeated wrong passwords or keys is refused for a while (services/client_ip.py). A
    generated key is looked up before that: it cannot be guessed, so a device that has one is never refused for the
    mistakes of another one behind the same address."""
    from ..services.client_ip import throttle

    request.state.opds_exts = None
    wrong = False
    for key in keys:
        if key:
            user = _user_for_key(db, key, request)
            if user:
                return user
            wrong = True
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            username, _, password = base64.b64decode(header[6:]).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            username, password = "", ""
        user = _user_for_key(db, password, request)
        if user and (not username or name_key(username) == name_key(user.username)):
            return user
        if throttle.blocked(request):
            raise HTTPException(429, TOO_MANY_WRONG)
        user = lan_key_user(db, username, password, request)  # 0.70: a short password, home network only
        if user:
            return user
        wrong = wrong or bool(password)
    if session_user:  # opened in a logged-in browser
        return bind_user(db, session_user)
    if wrong:
        if throttle.blocked(request):
            raise HTTPException(429, TOO_MANY_WRONG)
        throttle.failed(request)
    raise HTTPException(401, "API key required", headers={"WWW-Authenticate": f'Basic realm="{APP_NAME} OPDS"'})


def opds_user(request: Request, key: str | None = None, db: Session = Depends(get_db),
              session_user: User | None = Depends(current_user_optional)) -> User:
    return device_user(request, db, session_user, [key])


def base(key: str | None) -> str:
    return f"/opds/key/{key}" if key else "/opds"


# --- feed rendering -----------------------------------------------------------------------

def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso(dt: datetime | None) -> str:
    return (dt or datetime.now(UTC).replace(tzinfo=None)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _link(rel: str, href: str, type_: str, **attrs: str) -> str:
    extra = "".join(f" {k.replace('_', ':', 1)}={quoteattr(str(v))}" for k, v in attrs.items())
    return f"<link rel={quoteattr(rel)} href={quoteattr(href)} type={quoteattr(type_)}{extra}/>"


def _feed(feed_id: str, title: str, self_href: str, kind: str, entries: list[str], b: str,
          next_href: str | None = None) -> Response:
    links = [
        _link("self", self_href, kind),
        _link("start", f"{b}/", NAV),
        _link("search", f"{b}/opensearch.xml", "application/opensearchdescription+xml"),
    ]
    if next_href:
        links.append(_link("next", next_href, kind))
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opds="http://opds-spec.org/2010/catalog" '
        'xmlns:pse="http://vaemendis.net/opds-pse/ns" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<id>{escape(feed_id)}</id><title>{escape(title)}</title><updated>{_now()}</updated>"
        f"<author><name>{APP_NAME}</name></author>{''.join(links)}{''.join(entries)}</feed>"
    )
    return Response(xml, media_type=kind)


def _nav_entry(entry_id: str, title: str, href: str, content: str = "", kind: str = NAV,
               thumb: str | None = None) -> str:
    image = _link("http://opds-spec.org/image/thumbnail", thumb, "image/jpeg") if thumb else ""
    return (f"<entry><id>{escape(entry_id)}</id><title>{escape(title)}</title><updated>{_now()}</updated>"
            f"<content type=\"text\">{escape(content)}</content>{_link('subsection', href, kind)}{image}</entry>")


def _comic_title(c: Comic) -> str:
    number = ""
    if c.number:
        held = f"{c.number}-{c.number_last}" if c.number_last else c.number
        if c.number_kind == "vol" or c.format in VOLUME_FORMATS:
            number = f" Vol. {held}"
        else:
            number = f" Ch. {held}" if c.number_kind == "chapter" else f" #{held}"
    name = (c.series.name if c.series else c.series_name) + number
    return f"{name} — {c.title}" if c.title else name


def _formats_of(db: Session, books: list[Comic]) -> dict[int, list[Comic]]:
    """The other formats of every book of a feed page, in one query (book_files.py)."""
    ids = [c.id for c in books if c.format == "book"]
    out: dict[int, list[Comic]] = {}
    if not ids:
        return out
    rows = db.scalars(select(Comic).options(*series_page_load(), lazyload(Comic.tags)).where(
        Comic.book_id.in_(ids), Comic.file_role == ROLE_FORMAT, Comic.missing.is_(False), Comic.trashed.is_(False)))
    for f in sorted(rows, key=lambda f: f.file_name.casefold()):
        out.setdefault(f.book_id, []).append(f)
    return out


# 0.29 (an e-reader should be able to download only EPUB): a book of a Books library is offered in EPUB
# only. Its other formats (PDF, MOBI, ...) and attachments never get an acquisition link, and a book without an
# EPUB is left out of the feeds (an entry an e-reader cannot download is a dead end); comics are unchanged.
EPUB_EXTS = (".epub", ".kepub")
# 0.51 (a book can be a CBZ): what a Books library offers an e-reader: EPUB, or a book in a comic archive
# (``books.BOOK_ARCHIVE_EXTS``, read page by page, also streamed); PDF, MOBI, ... and attachments still never
OPDS_BOOK_EXTS = EPUB_EXTS + (".cbz", ".cbr", ".cb7", ".cbt")
# 0.70 (EPUB and MOBI (and AZW3) selectable, not only EPUB): a device key limited to file types may ask for
# Kindle formats too; without such a key a Books library still offers EPUB (and comic archives) only
KINDLE_EXTS = (".mobi", ".azw3", ".azw")
OFFERABLE_BOOK_EXTS = OPDS_BOOK_EXTS + KINDLE_EXTS
# what a device key may be limited to (Account -> Reading apps)
KEY_FORMATS = {".epub", ".mobi", ".azw3", ".pdf", ".cbz", ".fb2"}


def book_exts(exts: set[str] | None) -> set[str]:
    """The file types a Books library offers to this device: its key's types that a reader can take (EPUB, MOBI,
    AZW3, comic archives; a key with ".epub" also takes ".kepub", ".mobi" also ".azw"), else EPUB and comic archives."""
    if not exts:
        return set(OPDS_BOOK_EXTS)
    wanted = set(exts)
    if ".epub" in wanted:
        wanted.add(".kepub")
    if ".mobi" in wanted:
        wanted.add(".azw")
    return wanted & set(OFFERABLE_BOOK_EXTS)


def _in_books(c: Comic) -> bool:
    return c.library is not None and c.library.kind == "book" and not c.library.is_dump


def _streams(c: Comic) -> bool:
    """Page streaming needs pages: an e-book is read whole."""
    return is_page_archive(c) or (not _in_books(c) and (c.format != "book" or c.file_ext == ".pdf"))


def _comic_entry(c: Comic, b: str, progress: dict[int, ReadProgress] | None, formats: list[Comic] | None = None,
                 exts: set[str] | None = None, read_in: int | None = None) -> str:
    """One acquisition entry; ``formats``: the book's other formats (``_formats_of``), offered as more links.
    ``progress``: {file id: place}, a place belongs to its file. ``read_in``: the file the reading goes on in, offered
    first and instead of its format's default version, when this device may take it."""
    keyed = bool(exts)  # a device key limited to file types: whole files only, no page stream (0.45)
    if _in_books(c):  # EPUB only (0.29): the book's own file or its EPUB format (0.51: or its comic archive; 0.70: or
        exts = book_exts(exts)  # the Kindle formats its key asks for)
    links = [
        # 0.49: versioned like the app's covers (a comic id comes back after the highest one is deleted)
        _link("http://opds-spec.org/image", f"{b}/comics/{c.id}/cover.jpg?v={_cover_v(c)}", "image/jpeg"),
        _link("http://opds-spec.org/image/thumbnail", f"{b}/comics/{c.id}/thumb.jpg?v={_cover_v(c)}", "image/jpeg"),
    ]
    stream = c
    if _in_books(c):
        # 0.59: one acquisition link per format: its default quality version (services/book_versions.served); the
        # other versions get none (readers list acquisition links by type: two "EPUB" buttons would look the same)
        from ..services import book_versions

        offered = book_versions.served([c, *(formats or ())], c.id, exts)
        stream = next((f for f in offered if book_versions.family(f) == book_versions.family(c)), c)
    else:
        offered = [f for f in [c, *(formats or ())] if not exts or f.file_ext in exts]
    going_on = next((f for f in [c, *(formats or ())] if f.id == read_in and (not exts or f.file_ext in exts)), None)
    if going_on is not None:
        from ..services import book_versions

        same = book_versions.family(going_on)
        offered = [going_on, *(f for f in offered if f.id != going_on.id
                               and not (_in_books(c) and book_versions.family(f) == same))]
        stream = going_on if _streams(going_on) else stream
    for f in offered:  # the book's own file and its other formats: the reader picks one (book_files.py)
        links.append(_link("http://opds-spec.org/acquisition", f"{b}/comics/{f.id}/file",
                           MIME_BY_EXT.get(f.file_ext, "application/octet-stream"), length=str(f.file_size)))
    if not keyed and _streams(stream):
        last_read = {}
        if (p := (progress or {}).get(stream.id)) is not None:
            last_read = {"pse_lastRead": str(p.page), "pse_lastReadDate": _iso(p.updated_at)}
        links.append(_link("http://vaemendis.net/opds-pse/stream",
                           f"{b}/comics/{stream.id}/page/{{pageNumber}}?width={{maxWidth}}&v={file_version(stream)}",
                           "image/jpeg", pse_count=str(stream.page_count), **last_read))
    authors = ", ".join(_writers(c))
    summary = c.summary or ""
    return (
        f"<entry><id>urn:reallibrary:comic:{c.id}</id><title>{escape(_comic_title(c))}</title>"
        f"<updated>{_iso(c.updated_at)}</updated>"
        + (f"<author><name>{escape(authors)}</name></author>" if authors else "")
        + (f"<dc:identifier>urn:isbn:{escape(c.isbn)}</dc:identifier>" if c.isbn else "")  # 0.31
        + (f"<dcterms:issued>{c.year}</dcterms:issued>" if c.year else "")
        + (f"<dcterms:language>{escape(c.language)}</dcterms:language>" if c.language else "")
        + (f"<dcterms:publisher>{escape(c.publisher_name)}</dcterms:publisher>" if c.publisher_name else "")
        + f"<summary type=\"text\">{escape(summary[:2000])}</summary>{''.join(links)}</entry>"
    )


def _writers(c: Comic) -> list[str]:
    import json

    creators = json.loads(c.creators_json or "{}")
    return (creators.get("writer") or creators.get("author") or [])[:3]


def _entries(exts: set[str] | None):
    """The visible items of a feed (``_visible``), each with what its entry shows: the series in one query, not one per
    entry, and no page lists or tags."""
    return _visible(select(Comic).options(*series_page_load(), lazyload(Comic.tags), selectinload(Comic.series)), exts)


def _visible(q, exts: set[str] | None = None):
    from ..services.library import hidden_library_ids

    # a book's other formats ride on its entry; attachments are not books for an e-reader
    q = q.where(Comic.missing.is_(False), Comic.error.is_(None), Comic.library_id.not_in(hidden_library_ids()),
                Comic.book_id.is_(None), Comic.format != "attachment")
    if exts:  # a key for an e-paper reader: books it can open (their own file, or another format of the book)
        wanted = sorted(set(exts) | book_exts(exts))
        other = aliased(Comic)
        q = q.where(or_(Comic.file_ext.in_(wanted), exists(select(other.id).where(
            other.book_id == Comic.id, other.file_role == ROLE_FORMAT, other.missing.is_(False),
            other.file_ext.in_(wanted)))))
    # 0.29: a book of a Books library only with an EPUB (its own file or another format of it); 0.70: or the formats
    # its device key asks for (MOBI, AZW3)
    offered = sorted(book_exts(exts))
    books = select(Library.id).where(Library.kind == "book", Library.is_dump.is_(False))
    epub = aliased(Comic)
    q = q.where(or_(Comic.library_id.not_in(books), Comic.file_ext.in_(offered), exists(select(epub.id).where(
        epub.book_id == Comic.id, epub.file_role == ROLE_FORMAT, epub.missing.is_(False), epub.trashed.is_(False),
        epub.file_ext.in_(offered)))))
    return q


def _exts(request: Request) -> set[str] | None:
    return getattr(request.state, "opds_exts", None)


def _acq_feed(db: Session, user: User, b: str, feed_id: str, title: str, self_href: str,
              comics: list[Comic], next_href: str | None = None, exts: set[str] | None = None,
              read_in: dict[int, int] | None = None) -> Response:
    formats = _formats_of(db, comics)
    progress = progress_map(db, user.id, [f.id for c in comics for f in (c, *formats.get(c.id, ()))])
    entries = [_comic_entry(c, b, progress, formats.get(c.id), exts, (read_in or {}).get(c.id)) for c in comics]
    return _feed(feed_id, title, self_href, ACQ, entries, b, next_href)


# --- catalog -----------------------------------------------------------------------------------

@router.get("/")
@router.get("")
def root(request: Request, key: str | None = None, db: Session = Depends(get_db), user: User = Depends(opds_user)):
    b = base(key)
    exts = _exts(request)
    entries = [
        _nav_entry("urn:reallibrary:reading", "Continue reading", f"{b}/reading", "Comics you are in the middle of", ACQ),
        _nav_entry("urn:reallibrary:recent", "Recently added", f"{b}/recent", "Newest files in the library", ACQ),
    ]
    for lib in db.scalars(select(Library).where(Library.is_dump.is_(False), Library.enabled.is_(True))
                          .order_by(Library.sort_order, Library.id)):
        if lib.kind == "article":  # saved articles: their own feed, as EPUBs
            if not exts or ".epub" in exts:
                entries.append(_nav_entry("urn:reallibrary:articles", lib.name, f"{b}/articles",
                                          "Saved articles, newest first", ACQ))
            continue
        if exts and not db.scalar(_visible(select(Comic.id), exts).where(Comic.library_id == lib.id).limit(1)):
            continue  # nothing this reader opens (comics for an EPUB reader)
        entries.append(_nav_entry(f"urn:reallibrary:library:{lib.id}", lib.name, f"{b}/libraries/{lib.id}",
                                  f"{lib.kind} library"))
    return _feed("urn:reallibrary:root", APP_NAME, f"{b}/", NAV, entries, b)


@router.get("/opensearch.xml")
def opensearch(key: str | None = None, user: User = Depends(opds_user)):
    b = base(key)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">'
        f"<ShortName>{APP_NAME}</ShortName><Description>Search comics and manga</Description>"
        f'<Url type="{ACQ}" template="{b}/search?q={{searchTerms}}"/></OpenSearchDescription>'
    )
    return Response(xml, media_type="application/opensearchdescription+xml")


@router.get("/reading")
def reading(request: Request, key: str | None = None, db: Session = Depends(get_db),
            user: User = Depends(opds_user)):
    exts = _exts(request)
    rows = book_places.shelf(db, _entries(exts), user.id, completed=False, limit=50)
    b = base(key)
    return _acq_feed(db, user, b, "urn:reallibrary:reading", "Continue reading", f"{b}/reading", [c for c, _p, _file in rows],
                     exts=exts, read_in={c.id: file.id for c, _p, file in rows})


@router.get("/recent")
def recent(request: Request, key: str | None = None, page: int = 0, db: Session = Depends(get_db),
           user: User = Depends(opds_user)):
    exts = _exts(request)
    comics = list(db.scalars(_entries(exts).order_by(Comic.added_at.desc())
                             .offset(page * PAGE_SIZE).limit(PAGE_SIZE + 1)))
    b = base(key)
    nxt = f"{b}/recent?page={page + 1}" if len(comics) > PAGE_SIZE else None
    return _acq_feed(db, user, b, "urn:reallibrary:recent", "Recently added", f"{b}/recent?page={page}",
                     comics[:PAGE_SIZE], nxt, exts=exts)


@router.get("/libraries/{library_id}")
def library_feed(request: Request, library_id: PathId, key: str | None = None, page: int = 0,
                 db: Session = Depends(get_db), user: User = Depends(opds_user)):
    exts = _exts(request)
    lib = db.get(Library, library_id)
    if not open_library(lib):
        raise HTTPException(404, "Library not found")
    b = base(key)
    q = select(Series).where(Series.library_id == lib.id)
    if exts:  # only series with a book this reader opens
        q = q.where(Series.id.in_(_visible(select(Comic.series_id), exts).where(Comic.series_id.is_not(None))))
    series = list(db.scalars(q.order_by(by_name(Series.name, ignores_articles(db)), Series.id)
                             .options(selectinload(Series.publisher)).offset(page * PAGE_SIZE).limit(PAGE_SIZE + 1)))
    counts = dict(db.execute(_visible(select(Comic.series_id, func.count(Comic.id)), exts).where(
        Comic.series_id.in_([s.id for s in series])).group_by(Comic.series_id)).all())
    entries = []
    for s in series[:PAGE_SIZE]:
        if not counts.get(s.id):
            continue
        shown = _visible(select(Comic).options(*list_load()), exts).where(Comic.series_id == s.id)
        first = db.scalar(shown.order_by(Comic.number_value).limit(1))
        if s.cover_comic_id:  # 0.76: the series cover chosen by hand, while it is an entry this reader sees here
            first = db.scalar(shown.where(Comic.id == s.cover_comic_id)) or first
        publisher = s.publisher.name if s.publisher else ""
        entries.append(_nav_entry(
            f"urn:reallibrary:series:{s.id}", s.name, f"{b}/series/{s.id}",
            " · ".join(x for x in (publisher, str(s.year or ""), f"{counts[s.id]} items") if x), ACQ,
            thumb=f"{b}/comics/{first.id}/thumb.jpg?v={_cover_v(first)}" if first else None,
        ))
    nxt = f"{b}/libraries/{lib.id}?page={page + 1}" if len(series) > PAGE_SIZE else None
    return _feed(f"urn:reallibrary:library:{lib.id}", lib.name, f"{b}/libraries/{lib.id}?page={page}", NAV,
                 entries, b, nxt)


@router.get("/series/{series_id}")
def series_feed(request: Request, series_id: PathId, key: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(opds_user)):
    exts = _exts(request)
    s = db.get(Series, series_id)
    if s is None or not open_library(s.library):
        raise HTTPException(404, "Series not found")
    comics = series_order(list(db.scalars(_entries(exts).where(Comic.series_id == s.id))))
    b = base(key)
    return _acq_feed(db, user, b, f"urn:reallibrary:series:{s.id}", s.name, f"{b}/series/{s.id}", comics, exts=exts)


@router.get("/search")
def search(request: Request, q: str = "", key: str | None = None, db: Session = Depends(get_db),
           user: User = Depends(opds_user)):
    exts = _exts(request)
    from ..services import item_search

    found = item_search.find(db, q, similar=True)
    comics = item_search.best_first(db, _entries(exts).where(item_search.id_in(Comic.id, found.items)),
                                    Comic.id, found.items, 0, 100)
    b = base(key)
    title = f"Search: {q}" + (" (nothing matches exactly: similar items)" if found.similar and comics else "")
    return _acq_feed(db, user, b, f"urn:reallibrary:search:{q}", title, f"{b}/search?q={q}", comics, exts=exts)


# --- files & pages --------------------------------------------------------------------------------

# --- saved articles (services/articles.py): one EPUB each -------------------------------------------------------

def _article_entry(a, b: str, read: bool) -> str:
    author = f"<author><name>{escape(a.byline)}</name></author>" if a.byline else ""
    when = a.published_at or a.saved_at
    content = " · ".join(x for x in (a.site, f"saved {a.saved_at:%Y-%m-%d}", "read" if read else None) if x)
    return (f"<entry><id>urn:reallibrary:article:{a.uid or a.id}</id><title>{escape(a.title or 'Untitled')}</title>"
            f"<updated>{_iso(a.saved_at)}</updated>{author}<dc:language>{escape(a.language or 'en')}</dc:language>"
            f"<dcterms:issued>{when:%Y-%m-%d}</dcterms:issued><content type=\"text\">{escape(content)}</content>"
            + _link("http://opds-spec.org/acquisition", f"{b}/articles/{a.id}/file", MIME_BY_EXT[".epub"])
            + "</entry>")


@router.get("/articles")
def articles_feed(request: Request, key: str | None = None, page: int = 0, unread: bool = False,
                  db: Session = Depends(get_db), user: User = Depends(opds_user)):
    """Saved articles, newest first, 50 a page (``unread``: only those the user has not read)."""
    from ..models import Article, ArticleState

    b = base(key)
    exts = _exts(request)
    page = max(0, min(page, 100000))
    q = (select(Article, ArticleState).join(Library, Library.id == Article.library_id)
         .outerjoin(ArticleState, (ArticleState.article_id == Article.id) & (ArticleState.user_id == user.id))
         .where(Library.kind == "article", Library.enabled.is_(True), Article.trashed.is_(False),
                Article.missing.is_(False)))
    if unread:
        q = q.where(ArticleState.read_at.is_(None))
    rows = [] if exts and ".epub" not in exts else list(
        db.execute(q.order_by(Article.saved_at.desc(), Article.id.desc()).offset(page * PAGE_SIZE).limit(PAGE_SIZE + 1)))
    more = len(rows) > PAGE_SIZE
    entries = [_article_entry(a, b, bool(st and st.read_at)) for a, st in rows[:PAGE_SIZE]]
    if page == 0 and not unread:
        entries.insert(0, _nav_entry("urn:reallibrary:articles:unread", "Not read yet", f"{b}/articles?unread=true",
                                     "Saved articles you have not read", ACQ))
    suffix = "&unread=true" if unread else ""
    return _feed("urn:reallibrary:articles" + (":unread" if unread else ""), "Articles", f"{b}/articles", ACQ,
                 entries, b, f"{b}/articles?page={page + 1}{suffix}" if more else None)


@router.get("/articles/{article_id}/file")
def article_file(request: Request, article_id: PathId, key: str | None = None, db: Session = Depends(get_db),
                 user: User = Depends(opds_user)):
    """The article's EPUB: the same bytes every time (KOSync "Binary" matching finds it again)."""
    from ..models import Article
    from ..services import articles

    exts = _exts(request)
    a = db.get(Article, article_id)
    if a is None or a.trashed or a.missing or a.library is None or a.library.kind != "article" \
            or not a.library.enabled or (exts and ".epub" not in exts):
        raise HTTPException(404, "Article not found")
    try:
        path = articles.epub_for(db, a)
    except FileNotFoundError:
        raise HTTPException(404, "Article not found") from None
    return FileResponse(path, media_type=MIME_BY_EXT[".epub"], filename=a.epub_name or path.name)


def _comic(db: Session, comic_id: int, *, formats: bool = False) -> Comic:
    """0.45: only what the feeds can offer: never a Dump or switched-off library's comic, nor an attachment; a
    book's other format only for its download (``formats``, linked from the book's entry)."""
    comic = db.get(Comic, comic_id)
    if comic is None or comic.missing or comic.trashed or comic.library is None:
        raise HTTPException(404, "Comic not found")
    if comic.library.is_dump or comic.library.enabled is False:
        raise HTTPException(404, "Comic not found")
    if comic.format == FMT_ATTACHMENT or comic.file_role == ROLE_ATTACHMENT:
        raise HTTPException(404, "Comic not found")
    if comic.book_id and not (formats and comic.file_role == ROLE_FORMAT):
        raise HTTPException(404, "Comic not found")
    return comic


def _jpeg(data: bytes, width: int | None = None, quality: int = 85) -> bytes:
    img = images.open_image(data)
    if width and img.width > width:
        img = img.resize((width, max(1, round(img.height * width / img.width))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


@router.get("/comics/{comic_id}/file")
def download(request: Request, comic_id: PathId, key: str | None = None, db: Session = Depends(get_db),
             user: User = Depends(opds_user)):
    comic = _comic(db, comic_id, formats=True)
    exts = _exts(request)
    if exts and comic.file_ext not in (set(exts) | book_exts(exts)):
        raise HTTPException(404, "Comic not found")  # this device key opens other file types only
    if _in_books(comic) and (comic.file_ext not in book_exts(exts) or comic.format == "attachment"):
        # 0.29: never a PDF or attachment (0.51: a book in a comic archive is offered too; 0.70: MOBI / AZW3 to a key
        # that asks for them)
        raise HTTPException(404, "Books are offered as EPUB only (or the formats of the device key)")
    if not Path(comic.path).exists():
        raise HTTPException(404, "The file is missing from disk")
    return FileResponse(comic.path, media_type=MIME_BY_EXT.get(comic.file_ext, "application/octet-stream"),
                        filename=comic.file_name, headers={"Cache-Control": "private, no-cache"})


def _cover(comic: Comic) -> bytes:
    try:
        return pages.cover_bytes(comic)
    except (ArchiveError, OSError, IndexError, ValueError):  # unreadable, or the thumbnails disk is missing
        raise HTTPException(404, "No cover") from None


def _for_key(request: Request, db: Session, comic: Comic) -> Comic:
    """0.45: a device key limited to file types (``_exts``) gets covers only of what its feeds offer: a book whose
    own file or another format is of those types (``_visible``), never a CBZ's cover for an EPUB-only key."""
    exts = _exts(request)
    if exts and db.scalar(_visible(select(Comic.id).where(Comic.id == comic.id), exts)) is None:
        raise HTTPException(404, "Comic not found")
    return comic


def _cover_v(c: Comic) -> str:
    from .common import cover_version

    return cover_version(c)


@router.get("/comics/{comic_id}/cover.jpg")
def cover(request: Request, comic_id: PathId, key: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(opds_user)):
    comic = _for_key(request, db, _comic(db, comic_id))
    data = _cover(comic)
    return Response(_jpeg(data), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


@router.get("/comics/{comic_id}/thumb.jpg")
def thumb(request: Request, comic_id: PathId, key: str | None = None, db: Session = Depends(get_db),
                user: User = Depends(opds_user)):
    comic = _for_key(request, db, _comic(db, comic_id))
    data = _cover(comic)
    return Response(_jpeg(data, 240, 80), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


@router.get("/comics/{comic_id}/page/{index}")
@saved_at_once
def page(request: Request, comic_id: PathId, index: int, width: int | None = None, key: str | None = None,
               db: Session = Depends(get_db), user: User = Depends(opds_user)):
    """PSE page (0-based). Fetching a page also records reading progress."""
    if _exts(request):  # 0.45: a key limited to file types gets whole files only (no stream link in its feeds)
        raise HTTPException(404, "Comic not found")
    comic = _comic(db, comic_id, formats=True)  # 0.59: the default version of a CBZ book may be another format row
    if (_in_books(comic) and not is_page_archive(comic)) \
            or (comic.format == "book" and comic.file_ext != ".pdf" and not is_page_archive(comic)):
        raise HTTPException(404, "Comic not found")  # e-books are read whole (no stream link either; 0.51: a CBZ book is not one)
    try:
        data, ext = pages.read_page(comic, index, 1800)
    except IndexError:
        raise HTTPException(404, "Page not found")
    except (ArchiveError, OSError) as exc:
        raise HTTPException(500, f"Cannot read page: {pages.shown_error(comic, exc)}")
    if ext not in (".jpg", ".jpeg") or (width and width > 0):
        data = _jpeg(data, width if width and width > 0 else None)
    progress = db.get(ReadProgress, (user.id, comic.id))
    if progress is None:
        progress = ReadProgress(user_id=user.id, comic_id=comic.id, page=0)
        db.add(progress)
    finished = index >= comic.page_count - 1
    if progress.page != index or (finished and not progress.completed):  # re-fetching a page: no write
        from ..services import reading_log

        reading_log.note(db, user.id, comic, before_page=None if progress in db.new else progress.page,
                         before_share=None, page=index, share=None)  # 0.56: the reading log (stats)
        progress.percentage = reading_log.share_of(comic, progress, index, finished or bool(progress.completed))
        progress.page = index
        if finished and not progress.completed:
            progress.completed, progress.completed_at = True, utcnow()
        progress.updated_at = utcnow()
    db.commit()
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# --- API key management (web UI) ----------------------------------------------------------------------

class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    # "epub,mobi": the key opens only those file types (an e-paper reader); empty = everything
    formats: str | None = None
    # 0.70: the user's own short password instead of a generated key, accepted only from the home network
    lan_only: bool = False
    password: str | None = Field(default=None, max_length=LAN_MAX)


LAN_TOO_SHORT = "The password needs at least 4 characters"
LAN_TAKEN = "You already have a home-network password like this one"


def _key_dict(k: ApiKey) -> dict:
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "formats": k.formats or "", "lan_only": bool(k.lan_only),
            "created_at": k.created_at.isoformat() + "Z",
            "last_used_at": k.last_used_at.isoformat() + "Z" if k.last_used_at else None}


@keys_router.get("")
def list_keys(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return [_key_dict(k) for k in db.scalars(select(ApiKey).where(ApiKey.user_id == user.id, reading_app_key())
                                             .order_by(ApiKey.id))]


@keys_router.post("")
def create_key(body: KeyIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    formats = ",".join(sorted({("." + f.strip().lower().lstrip(".")) for f in (body.formats or "").split(",")
                                if f.strip()} & KEY_FORMATS))
    if body.lan_only:  # 0.70: the user's own password, home network only; never shown back (they typed it)
        password = body.password or ""
        if len(password) < LAN_MIN or password != password.strip():
            raise HTTPException(400, LAN_TOO_SHORT)
        if db.scalar(select(ApiKey.id).where(ApiKey.key_hash == lan_hash(user.id, password))) is not None:
            raise HTTPException(409, LAN_TAKEN)
        row = ApiKey(user_id=user.id, name=body.name.strip(), key_hash=lan_hash(user.id, password), prefix="LAN",
                     formats=formats or None, sync_md5=hashlib.md5(password.encode()).hexdigest(), lan_only=True)
        db.add(row)
        db.commit()
        return _key_dict(row)
    key = "rc_" + secrets.token_urlsafe(24)
    row = ApiKey(user_id=user.id, name=body.name.strip(), key_hash=hash_key(key), prefix=key[:9], formats=formats or None,
                 sync_md5=hashlib.md5(key.encode()).hexdigest())  # KOReader sync sends the MD5 of the password
    db.add(row)
    db.commit()
    return _key_dict(row) | {"key": key}  # shown once


@keys_router.delete("/{key_id}")
def delete_key(key_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = db.get(ApiKey, key_id)
    if row is None or row.user_id != user.id or (row.scope or KEY_SCOPE_OPDS) != KEY_SCOPE_OPDS:
        raise HTTPException(404, "Key not found")
    db.delete(row)
    db.commit()
    return {"ok": True}


def mount(app) -> None:
    app.include_router(router, prefix="/opds")
    app.include_router(router, prefix="/opds/key/{key}")
    app.include_router(keys_router)
