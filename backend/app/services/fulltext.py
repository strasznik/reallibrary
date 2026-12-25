"""0.56 ("search inside books"): full-text search in the text of EPUB and PDF books.

Where the index lives: its own SQLite file, ``<data>/fulltext.db``, never the main database. The text of a book is
bigger than everything else the app keeps about it (a novel: ~0.5-1 MB of text, its FTS5 index about as much
again), the main database of a large library is over 100 MB and in every backup (``services/backup.py`` zips
``reallibrary.db`` only), and the index is a cache that can be rebuilt from the files at any time: deleting
``fulltext.db`` loses nothing but the time to read the books again. Its writes (one book in one transaction) never
take the main database's write lock either.

Layout: ``chunk_text`` holds the text (one row per PDF page / per piece of an EPUB chapter, ~``CHUNK`` characters),
``chunks`` is an FTS5 index over it (external content, ``unicode61 remove_diacritics 2``). Polish: the tokenizer
folds "ą ę ó ś ż ź ć ń" by itself but not "ł" (no Unicode decomposition), so the INDEX is fed ``fold(text)`` ("ł" ->
"l", one character for one, so the token boundaries stay the same) while ``chunk_text`` keeps the original text:
``snippet()`` re-tokenizes the original and highlights the right words. The index is therefore never "rebuilt" from
its content table (that would index unfolded text); it is filled and emptied only here (``_replace``). Japanese and
Chinese write no spaces and the tokenizer would take a whole clause for one word: both the text and the index get an
invisible break around every such character (``spaced``), a word of them is searched as a phrase of its characters.

Which files: the book's own file in a switched-on Books library (not the Dump), else one of its other formats, when
it is an EPUB or a PDF; never attachments, never unreadable files (``unreadable.readable()``). A PDF without a text
layer (a scan) is recorded as ``no_text`` and has no rows: no OCR here.

The job (``fulltext_index``, main lane, tier 3, so the user's pause and urgent jobs stop it between two books) reads
only what changed: ``docs.stamp`` = path, size and mtime of the file that was read; a scan, an accept, a replace or a
move changes it, a trashed or deleted book drops out of ``candidates`` and its rows go. ``pending`` compares the two
databases only (no disk), so the scheduler and the follow-up of a scan ask it freely. A file that is not there when its
turn comes (a disk or share that is away, a book moved a moment ago) was not read, so nothing is noted about it: a
later pass tries again (``AWAY_PAUSE``).

A damaged file (a power cut, a full disk) is emptied where it lies as soon as a statement meets the damage, and what
was asked is asked again of the empty index (``renews``); the next pass of the job reads the books again.
"""

from __future__ import annotations

import errno
import functools
import html
import json
import logging
import re
import sqlite3
import threading
import time
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import FMT_ATTACHMENT, KIND_BOOK, Comic, Library
from . import book_xml
from .archive import ArchiveError, zip_read_capped

log = logging.getLogger(__name__)

DB_NAME = "fulltext.db"
SCHEMA_VERSION = "1"  # another table layout: every book is read again
TEXT_VERSION = "2"  # another form of the stored text: ``renew_old_rows``, without reading a book
INDEX_EXTS = (".epub", ".kepub", ".pdf")
EPUB_EXTS = (".epub", ".kepub")
CHUNK = 3000  # characters per piece of an EPUB chapter: a hit names its chapter, a snippet needs only its words
MAX_CHARS = 20_000_000  # a book's text is cut here (a 10,000-page reference work); nothing real comes close
MAX_MEMBER = 16 * 1024 * 1024  # an XHTML file larger than this is skipped (a broken or hostile EPUB)
STANDARD_PAGE = 1800  # characters of a "strona znormalizowana" (Polish standard page): EPUB pages are estimated
MAX_HITS = 400  # matching pieces looked at per search (best first); grouped into books afterwards
HITS_PER_BOOK = 5
OPEN, CLOSE = "\x02", "\x03"  # snippet markers: never in book text (control characters are dropped)

# letters unicode61 does not fold (no decomposition): one character for one, so token positions stay the same
_FOLD = str.maketrans({"ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ø": "o", "Ø": "O", "ħ": "h", "Ħ": "H"})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES = re.compile(r"\n\s*\n+")

# Japanese and Chinese: every character is a word of its own for the index
_HAN = "\u3005-\u3007\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_BREAK = "\u200b"  # zero width space: a separator for the tokenizer, nothing to the eye; taken out of the snippets
_HAN_EDGE = re.compile(rf"(?<=[{_HAN}])(?=\w)|(?<=\w)(?=[{_HAN}])")
# a word broken at the end of a line; PDFium joins the lines itself and leaves U+0002 in the hyphen's place
_LINE_END_HYPHEN = re.compile("(?<=([^\\W\\d_]))(?:\x02|[-\u2010\u00ad][ \t]*\n[ \t]*)(?=([^\\W\\d_]))")

_write_lock = threading.Lock()  # one writer at a time (the job; tests)
_schema_ready: set[str] = set()
_renewed = 0  # how many times a damaged index was emptied since the start (``renews``)
AWAY_PAUSE = 3600.0  # seconds
_away: dict[str, float] = {}  # path -> when it was looked for and not there (``time.monotonic``)


def fold(text: str) -> str:
    return text.translate(_FOLD)


def spaced(text: str) -> str:
    """Breaks around the characters of scripts without spaces: "猫の本 2" -> 猫|の|本 2 (``|`` = zero width space)."""
    return _HAN_EDGE.sub(_BREAK, text)


def joined_lines(text: str) -> str:
    """The text of a PDF page with the words broken at a line end in one piece ("lan-" / "terns" -> "lanterns"); a
    capital after a small letter begins a name of its own ("Smith-Jones")."""
    text = _LINE_END_HYPHEN.sub(lambda m: "" if m[1].isupper() == m[2].isupper() else "-", text)
    return text.replace("\x02", "-")


def db_path() -> Path:
    return get_config().data_dir / DB_NAME


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        if str(path) not in _schema_ready:
            _schema(conn)
            _schema_ready.add(str(path))
    except BaseException:
        conn.close()
        raise
    return conn


def _damaged(exc: sqlite3.DatabaseError) -> bool:
    return (getattr(exc, "sqlite_errorcode", 0) & 0xFF) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _renew(seen: int, exc: sqlite3.DatabaseError) -> None:
    """Empties the damaged file in place (SQLite's own way, safe while other connections have it open), unless another
    thread did since ``seen``. Nothing is lost but the time to read the books again."""
    global _renewed
    with _write_lock:
        if _renewed != seen:
            return
        path = db_path()
        conn = sqlite3.connect(str(path), timeout=30)
        try:
            try:
                conn.execute("PRAGMA user_version").fetchone()  # opens the file; the reset needs that tried first
            except sqlite3.DatabaseError:
                pass
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, True)
            try:
                conn.execute("VACUUM")
            finally:
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_RESET_DATABASE, False)
        finally:
            conn.close()
        _schema_ready.discard(str(path))
        _renewed += 1
    log.warning("Full-text index: %s was damaged (%s): it is empty now and the books are read again", path, exc)


def renews(fn):
    """For everything that uses the index: a damaged one is emptied and ``fn`` called once more. Every other error is
    the caller's (a busy or full disk is no damage)."""
    @functools.wraps(fn)
    def call(*args, **kwargs):
        seen = _renewed
        try:
            return fn(*args, **kwargs)
        except sqlite3.DatabaseError as exc:
            if not _damaged(exc):
                raise
            _renew(seen, exc)
        return fn(*args, **kwargs)
    return call


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    if row is not None and row[0] != SCHEMA_VERSION:  # another layout: the index is a cache, read the books again
        for table in ("chunks", "chunk_text", "docs"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.executescript(f"""
        CREATE TABLE IF NOT EXISTS docs (
            comic_id INTEGER PRIMARY KEY, stamp TEXT NOT NULL, kind TEXT, status TEXT NOT NULL,
            chars INTEGER NOT NULL DEFAULT 0, units INTEGER NOT NULL DEFAULT 0, note TEXT, indexed_at TEXT);
        CREATE TABLE IF NOT EXISTS chunk_text (
            id INTEGER PRIMARY KEY, comic_id INTEGER NOT NULL, unit INTEGER NOT NULL, label TEXT, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS chunk_text_comic ON chunk_text (comic_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
            body, content='chunk_text', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
        INSERT OR REPLACE INTO meta (key, value) VALUES ('schema', '{SCHEMA_VERSION}');
    """)
    # files once noted as failed because they were not there (``_not_there``): read them when they are
    conn.execute("DELETE FROM docs WHERE status = 'error' AND note LIKE ?", (f"[Errno {errno.ENOENT}]%",))
    conn.commit()


def reset_for_tests() -> None:
    _schema_ready.clear()


# --- which files ---------------------------------------------------------------------------------------------------

@dataclass
class Target:
    comic_id: int  # the file that is read (the book's row, or one of its other formats)
    book_id: int  # the book it belongs to (what search results name)
    path: str
    ext: str
    stamp: str


def stamp_of(path: str, size: int | None, mtime: float | None) -> str:
    return f"{int(size or 0)}:{int(mtime or 0)}:{path}"


def _rank(ext: str) -> int:
    return 0 if ext in EPUB_EXTS else 1


def candidates(db: Session, again: frozenset[int] = frozenset()) -> dict[int, Target]:
    """The file to index per book (key: the file's comic id). ``again``: files to try once more although a reader
    failed on them. Database only."""
    from .unreadable import readable

    libs = list(db.scalars(select(Library.id).where(  # (ids: ``db_statistics``)
        Library.kind == KIND_BOOK, Library.is_dump.is_(False), Library.enabled.is_(True))))
    from .book_versions import family_of_ext, score_of

    rows = db.execute(
        select(Comic.id, Comic.book_id, Comic.path, Comic.file_size, Comic.file_mtime, Comic.file_ext,
               Comic.quality_label, Comic.quality_owner, Comic.version_default)
        .where(Comic.library_id.in_(libs), Comic.missing.is_(False), Comic.trashed.is_(False),
               Comic.format != FMT_ATTACHMENT, Comic.file_ext.in_(INDEX_EXTS),
               or_(Comic.id.in_(again), and_(*readable())))
    ).all()
    # 0.59: the family of each book's own file (its quality versions share it): one of them is read, the default
    main_family = {cid: family_of_ext(ext) for cid, book_id, _p, _s, _m, ext, *_q in rows if book_id is None}
    best: dict[int, tuple] = {}
    for cid, book_id, path, size, mtime, ext, auto, owner, default in rows:
        book = book_id or cid
        # the book's own format first (0.59: its default version, else the best one; quality versions of one book
        # are one book for search), then an EPUB before a PDF, then the book's own row, the larger file, the lower id
        key = (family_of_ext(ext) != main_family.get(book, family_of_ext(ext)), _rank(ext), not default,
               -score_of(owner or auto), book_id is not None, -(size or 0), cid)
        if book not in best or key < best[book][0]:
            best[book] = (key, Target(cid, book, path, ext, stamp_of(path, size, mtime)))
    return {t.comic_id: t for _key, t in best.values()}


def _docs(conn: sqlite3.Connection) -> dict[int, tuple[str, str]]:
    return {cid: (stamp, status) for cid, stamp, status in conn.execute("SELECT comic_id, stamp, status FROM docs")}


@renews
def pending(db: Session, again: frozenset[int] = frozenset()) -> tuple[list[Target], list[int]]:
    """(files to read, ids whose rows go). ``again``: only these, whatever is noted about them ("retry failed
    items"). Both databases only, no disk."""
    want = candidates(db, again)
    conn = connect()
    try:
        have = _docs(conn)
    finally:
        conn.close()
    todo = sorted((t for cid, t in want.items() if (cid in again if again else have.get(cid, ("",))[0] != t.stamp)),
                  key=lambda t: t.comic_id)
    gone = sorted(cid for cid in have if cid not in want)
    return todo, gone


def enabled(db: Session) -> bool:
    from .. import settings_store

    return bool(settings_store.get_setting(db, "fulltext_index"))


def queue_if_due() -> int | None:
    """Queue ``fulltext_index`` when a book waits for it (or rows wait to go) and the setting is on. Books that were
    not there a moment ago do not count for ``AWAY_PAUSE`` (a disk away for a day is not a job every few minutes)."""
    from .. import jobs
    from ..db import session_scope

    with session_scope() as db:
        if not enabled(db):
            return None
        todo, gone = pending(db)
    due = any(time.monotonic() - _away.get(t.path, -AWAY_PAUSE) >= AWAY_PAUSE for t in todo)
    if not due and not gone and not _old_rows():
        return None
    return jobs.enqueue("fulltext_index")


# --- reading the text ----------------------------------------------------------------------------------------------

class TextOnly(Exception):
    """The file has no text to index (a scanned PDF): recorded, not an error."""


_BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "section", "article",
          "dd", "dt", "pre", "hr", "table", "ul", "ol", "aside", "header", "footer", "figcaption"}
_SKIP = {"script", "style", "head", "title", "svg", "math", "noscript"}
_HEADINGS = {"h1", "h2", "h3"}


class _Text(HTMLParser):
    """The visible text of one XHTML document, a line break per block; the first heading."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.heading: list[str] | None = None
        self.first_heading: str | None = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower().split(":")[-1]
        if tag in _SKIP:
            self.skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")
        if tag in _HEADINGS and self.first_heading is None and self.heading is None:
            self.heading = []

    def handle_startendtag(self, tag, attrs):
        if tag.lower().split(":")[-1] in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower().split(":")[-1]
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")
        if tag in _HEADINGS and self.heading is not None:
            text = " ".join("".join(self.heading).split())
            self.first_heading = text[:200] or None
            self.heading = None

    def handle_data(self, data):
        if self.skip:
            return
        self.parts.append(data)
        if self.heading is not None:
            self.heading.append(data)


def tidy(text: str) -> str:
    text = _CONTROL.sub(" ", text.replace("­", ""))  # soft hyphens split words for the tokenizer
    lines = [_WS.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def xhtml_text(raw: bytes) -> tuple[str, str | None]:
    parser, markup = _Text(), book_xml.decode(raw)
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # noqa: BLE001 - html.parser is lenient; a document it still cannot take is plain text
        return tidy(html.unescape(re.sub(r"<[^<>]+>", " ", markup))), None
    return tidy("".join(parser.parts)), parser.first_heading


def split(text: str, size: int = CHUNK) -> list[str]:
    """Pieces of about ``size`` characters, cut at a paragraph or a space (never inside a word)."""
    out: list[str] = []
    while len(text) > size:
        cut = text.rfind("\n", size // 2, size)
        if cut < 0:
            cut = text.rfind(" ", size // 2, size)
        if cut < 0:
            cut = size
        out.append(text[:cut].strip())
        text = text[cut:].lstrip()
    if text.strip():
        out.append(text.strip())
    return [p for p in out if p]


_NS = {"c": "urn:oasis:names:tc:opendocument:xmlns:container", "opf": "http://www.idpf.org/2007/opf",
       "ncx": "http://www.daisy.org/z3986/2005/ncx/"}


class _Links(HTMLParser):
    """The links of an EPUB's nav document with their texts, in order. A link that is never closed ends at the next."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self.href: str | None = None
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.split(":")[-1] == "a":
            self.close_link()
            self.href = dict(attrs).get("href")
        elif self.href:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag.split(":")[-1] == "a":
            self.close_link()

    def handle_data(self, data):
        if self.href:
            self.parts.append(data)

    def close_link(self) -> None:
        if self.href and (text := " ".join("".join(self.parts).split())):
            self.found.append((self.href, text))
        self.href, self.parts = None, []


def _nav_links(raw: str) -> list[tuple[str, str]]:
    parser = _Links()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:  # noqa: BLE001 - what was read before the broken place counts
        pass
    parser.close_link()
    return parser.found


def _toc_labels(zf: zipfile.ZipFile, opf, base: PurePosixPath, manifest: dict, names: set[str]) -> dict[str, str]:
    """Chapter names from the EPUB 3 nav document or the EPUB 2 NCX, by content document (fragment dropped)."""
    def full(href: str, rel: PurePosixPath) -> str:
        path = unquote(href.split("#")[0])
        return str(PurePosixPath(str(rel / path) if str(rel) != "." else path))

    labels: dict[str, str] = {}
    nav = next((i for i in manifest.values() if "nav" in (i.get("properties") or "").split()), None)
    if nav is not None and full(nav.get("href", ""), base) in names:
        nav_path = full(nav.get("href", ""), base)
        try:
            raw = book_xml.decode(zip_read_capped(zf, nav_path))
        except (KeyError, OSError, zipfile.BadZipFile, ArchiveError):
            raw = ""
        for href, text in _nav_links(raw):
            labels.setdefault(full(href, PurePosixPath(nav_path).parent), text[:200])
    if labels:
        return labels
    spine = opf.find("opf:spine", _NS)
    ncx_item = manifest.get(spine.get("toc")) if spine is not None else None
    if ncx_item is None:
        return labels
    ncx_path = full(ncx_item.get("href", ""), base)
    try:
        ncx = book_xml.parse(zip_read_capped(zf, ncx_path))
    except (KeyError, ET.ParseError, OSError, zipfile.BadZipFile, ArchiveError):
        return labels
    for point in ncx.iter(f"{{{_NS['ncx']}}}navPoint"):
        text_el = point.find("ncx:navLabel/ncx:text", _NS)
        content = point.find("ncx:content", _NS)
        if text_el is None or content is None or not (text_el.text or "").strip():
            continue
        key = full(content.get("src", ""), PurePosixPath(ncx_path).parent)
        labels.setdefault(key, " ".join(text_el.text.split())[:200])
    return labels


def read_epub(path: Path) -> list[tuple[int, str | None, str]]:
    """(spine index, chapter name, text) per content document with text. The spine index is what the reader's
    position names (``ReadProgress.page``, epub.js ``book.spine.get(index)``)."""
    from .books import BookError

    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise BookError(f"Cannot open EPUB: {exc}") from exc
    out: list[tuple[int, str | None, str]] = []
    with zf:
        names = set(zf.namelist())
        try:
            container = book_xml.parse(zip_read_capped(zf, "META-INF/container.xml"))
            rootfile = container.find(".//c:rootfile", _NS)
            opf_path = rootfile.get("full-path") if rootfile is not None else None
            opf = book_xml.parse(zip_read_capped(zf, opf_path)) if opf_path in names else None
        except (KeyError, ET.ParseError, ArchiveError) as exc:
            raise BookError(f"EPUB without a readable package document: {exc}") from exc
        if opf is None:
            raise BookError("EPUB without a package document (OPF)")
        base = PurePosixPath(opf_path).parent
        manifest = {i.get("id"): i for i in opf.findall("opf:manifest/opf:item", _NS)}
        labels = _toc_labels(zf, opf, base, manifest, names)
        total = 0
        for index, ref in enumerate(opf.findall("opf:spine/opf:itemref", _NS)):
            item = manifest.get(ref.get("idref"))
            href = item.get("href") if item is not None else None
            if not href:
                continue
            member = str(PurePosixPath(str(base / unquote(href)) if str(base) != "." else unquote(href)))
            if member not in names:
                continue
            info = zf.getinfo(member)
            if info.file_size > MAX_MEMBER:
                continue
            text, heading = xhtml_text(zf.read(info))
            if not text:
                continue
            out.append((index, labels.get(member) or heading, text))
            total += len(text)
            if total >= MAX_CHARS:
                break
    return out


def read_pdf(path: Path) -> list[tuple[int, str | None, str]]:
    """(page index, None, text) per page with text. Each page is read under ``archive.PDF_LOCK`` on its own (the
    reader renders pages between two of them). Fewer than ~5 letters per page over the whole file: a scan
    (``TextOnly``)."""
    from .archive import PdfContainer

    out: list[tuple[int, str | None, str]] = []
    letters = 0
    with PdfContainer(path) as pdf:
        count = pdf.page_count()
        total = 0
        for index in range(count):
            text = tidy(joined_lines(pdf.page_text(index).replace("\r\n", "\n").replace("\r", "\n")))
            if not text:
                continue
            letters += sum(ch.isalnum() for ch in text)
            out.append((index, None, text))
            total += len(text)
            if total >= MAX_CHARS:
                break
    if letters < max(1, 5 * count):
        raise TextOnly(f"{letters} letters on {count} pages: no text layer (a scan?)")
    return out


def read_text(path: Path, ext: str) -> list[tuple[int, str | None, str]]:
    return read_epub(path) if ext in EPUB_EXTS else read_pdf(path)


# --- writing the index ---------------------------------------------------------------------------------------------

def _drop(conn: sqlite3.Connection, comic_id: int) -> None:
    rows = conn.execute("SELECT id, body FROM chunk_text WHERE comic_id = ?", (comic_id,)).fetchall()
    conn.executemany("INSERT INTO chunks (chunks, rowid, body) VALUES ('delete', ?, ?)",
                     [(rid, fold(body)) for rid, body in rows])
    conn.execute("DELETE FROM chunk_text WHERE comic_id = ?", (comic_id,))
    conn.execute("DELETE FROM docs WHERE comic_id = ?", (comic_id,))


def _replace(conn: sqlite3.Connection, target: Target, units: list[tuple[int, str | None, str]], status: str,
             note: str | None = None) -> None:
    from ..models import utcnow

    _drop(conn, target.comic_id)
    chars = 0
    for unit, label, text in units:
        for piece in split(text):
            body = spaced(piece)
            cur = conn.execute("INSERT INTO chunk_text (comic_id, unit, label, body) VALUES (?, ?, ?, ?)",
                               (target.comic_id, unit, label, body))
            conn.execute("INSERT INTO chunks (rowid, body) VALUES (?, ?)", (cur.lastrowid, fold(body)))
            chars += len(piece)
    conn.execute("INSERT INTO docs (comic_id, stamp, kind, status, chars, units, note, indexed_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (target.comic_id, target.stamp, "epub" if target.ext in EPUB_EXTS else "pdf", status, chars,
                  len(units), note, utcnow().isoformat()))


@renews
def _old_rows() -> bool:
    """Whether the index may hold text of before ``TEXT_VERSION``."""
    conn = connect()
    try:
        return conn.execute("SELECT value FROM meta WHERE key = 'text'").fetchone() != (TEXT_VERSION,) \
            and bool(conn.execute("SELECT 1 FROM chunk_text LIMIT 1").fetchone())
    finally:
        conn.close()


@renews
def renew_old_rows() -> int:
    """Once per ``TEXT_VERSION``: older rows get the breaks new ones have (``spaced``), from the text kept in the index
    - no file is read. Returns how many changed. (The words a PDF broke cannot be told from two words there.)"""
    with _write_lock:
        conn = connect()
        try:
            if conn.execute("SELECT value FROM meta WHERE key = 'text'").fetchone() == (TEXT_VERSION,):
                return 0
            with conn:
                ids = [r[0] for r in conn.execute(f"SELECT id FROM chunk_text WHERE body GLOB '*[{_HAN}]*'")]
                changed = 0
                for rid in ids:
                    old = conn.execute("SELECT body FROM chunk_text WHERE id = ?", (rid,)).fetchone()[0]
                    if (new := spaced(old)) == old:
                        continue
                    conn.execute("INSERT INTO chunks (chunks, rowid, body) VALUES ('delete', ?, ?)", (rid, fold(old)))
                    conn.execute("UPDATE chunk_text SET body = ? WHERE id = ?", (new, rid))
                    conn.execute("INSERT INTO chunks (rowid, body) VALUES (?, ?)", (rid, fold(new)))
                    changed += 1
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('text', ?)", (TEXT_VERSION,))
        finally:
            conn.close()
    return changed


@renews
def index_one(target: Target) -> str:
    """Read one file and put its text into the index (one transaction). Returns the status ("ok", "no_text").
    A read failure is raised for the caller (it records it); the index is left as it was."""
    from .. import iostats

    iostats.record("archive_open")
    try:
        units, status, note = read_text(Path(target.path), target.ext), "ok", None
    except TextOnly as exc:
        units, status, note = [], "no_text", str(exc)
    with _write_lock:
        conn = connect()
        try:
            with conn:
                _replace(conn, target, units, status, note)
        finally:
            conn.close()
    return status


@renews
def record_failure(target: Target, error: BaseException) -> None:
    """A file that could not be read for a reason other than a broken file: kept with its stamp, so it is not read
    again until it changes (never retried on every pass)."""
    with _write_lock:
        conn = connect()
        try:
            with conn:
                _replace(conn, target, [], "error", str(error)[:300])
        finally:
            conn.close()


@renews
def forget(comic_ids: list[int]) -> int:
    if not comic_ids:
        return 0
    with _write_lock:
        conn = connect()
        try:
            with conn:
                for cid in comic_ids:
                    _drop(conn, cid)
        finally:
            conn.close()
    return len(comic_ids)


@renews
def follow_moves(moves: list[tuple[int, str, str]]) -> int:
    """Files renamed or moved by the app ((comic id, old path, new path)): an indexed file keeps its rows,
    its stamp names the new path (same bytes: no second read). Nothing when there is no index yet."""
    if not moves or not db_path().exists():
        return 0
    changed = 0
    with _write_lock:
        conn = connect()
        try:
            with conn:
                for cid, old, new in moves:
                    row = conn.execute("SELECT stamp FROM docs WHERE comic_id = ?", (cid,)).fetchone()
                    if row and row[0].endswith(":" + old):
                        conn.execute("UPDATE docs SET stamp = ? WHERE comic_id = ?",
                                     (row[0][:len(row[0]) - len(old)] + new, cid))
                        changed += 1
        finally:
            conn.close()
    return changed


def run(ctx, params: dict) -> str:
    """The ``fulltext_index`` job: rows of books that are gone are removed, then every new or changed file is read,
    one transaction per book. A yield point before each book (tier 3: urgent jobs and the user's pause)."""
    from .. import jobs
    from ..db import session_scope

    renew_old_rows()
    again = frozenset(params.get("comic_ids") or ())  # "retry failed items"
    with session_scope() as db:
        todo, gone = pending(db, again)
    removed = forget(gone)
    ids = jobs.rest_only(params, [t.comic_id for t in todo])
    by_id = {t.comic_id: t for t in todo}
    ctx.update(total=len(ids))
    done = no_text = failed = away = 0
    for i, cid in enumerate(ids):
        jobs.yield_point(ctx, ids[i:], None, None, {"indexed": done, "no_text": no_text, "failed": failed,
                                                          "away": away})
        target = by_id[cid]
        ctx.update(progress=i, message=Path(target.path).name)
        try:
            status = index_one(target)
        except Exception as exc:  # noqa: BLE001 - one file must not stop the job
            if _not_there(Path(target.path)):
                if not away:
                    log.warning("Full-text index: %s is not there now (and perhaps more): read next time", target.path)
                away += 1
                _away[target.path] = time.monotonic()
                continue
            failed += 1
            ctx.fail_item(cid, str(exc))
            log.warning("Full-text index: cannot read %s: %s", target.path, exc)
            _note_failure(cid, target, exc)
            continue
        if cid in again:
            _forget_failure(cid)
        _away.pop(target.path, None)
        done += status == "ok"
        no_text += status == "no_text"
    ctx.update(progress=len(ids))
    n = jobs.tally(ctx, indexed=done, no_text=no_text, failed=failed, away=away)
    parts = [f"Books indexed: {n['indexed']}"]
    if n["no_text"]:
        parts.append(f"without a text layer: {n['no_text']}")
    if n["failed"]:
        parts.append(f"failed: {n['failed']}")
    if n["away"]:
        parts.append(f"not on the disk now, tried again later: {n['away']}")
    if removed:
        parts.append(f"removed: {removed}")
    return ", ".join(parts)


def _not_there(path: Path) -> bool:
    """The file is gone or out of reach (an unplugged disk, a share that is away): a failed read of it says nothing
    about the file."""
    try:
        path.stat()
    except OSError:
        return True
    return False


def _note_failure(comic_id: int, target: Target, exc: BaseException) -> None:
    """A broken file goes to "Unreadable files" (``jobs.note_unreadable``: it then leaves ``candidates`` until the
    user's retry or a new file); any other failure is kept in the index with the file's stamp."""
    from .. import jobs
    from ..db import session_scope
    from ..models import Comic as ComicRow

    marked = False
    try:
        with session_scope() as db:
            comic = db.get(ComicRow, comic_id)
            if comic is not None:
                marked = jobs.note_unreadable(comic, exc, "fulltext")
    except Exception:  # noqa: BLE001 - a busy database: kept in the index instead
        log.exception("Full-text index: cannot record the failure of %s", target.path)
    if not marked:
        record_failure(target, exc)


def _forget_failure(comic_id: int) -> None:
    """A retry read the file: this reader's own mark on it goes (another reader's stays, ``unreadable``)."""
    from ..db import session_scope
    from .unreadable import clear

    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        if comic is not None and comic.read_where == "fulltext":
            clear(comic)


# --- search --------------------------------------------------------------------------------------------------------

_TERM = re.compile(r'"([^"]+)"|(\S+)')
_WORD = re.compile(r"\w+", re.UNICODE)
MAX_TERMS = 12
SNIPPET_WORDS = 14
SNIPPET_CHARACTERS = 40  # of a text without spaces, where every character counts as a word


def build_query(text: str) -> str | None:
    """The FTS5 query for what the user typed: every word must occur (a word of 3+ letters also as the start of a
    longer one, so "kot" finds "kota", "kotem"); "quoted words" as a phrase. Diacritics do not matter ("zolw" =
    "żółw"); a Japanese or Chinese word is a phrase of its characters, found anywhere; FTS5 syntax typed by the user is
    plain text."""
    parts: list[str] = []
    for phrase, word in _TERM.findall(text or ""):
        if phrase:
            words = _WORD.findall(spaced(fold(phrase)))
            if words:
                parts.append('"' + " ".join(words) + '"')
        else:
            for w in _WORD.findall(fold(word)):
                if _BREAK in (characters := spaced(w)):
                    parts.append('"' + characters.replace(_BREAK, " ") + '"')
                else:
                    parts.append(f'"{w}"*' if len(w) >= 3 else f'"{w}"')
        if len(parts) >= MAX_TERMS:
            break
    return " ".join(parts[:MAX_TERMS]) or None


def _pieces(snippet: str) -> list[list]:
    """A snippet with markers as [text, matched] pieces: the browser marks the matches, nothing is sent as HTML."""
    out: list[list] = []
    for i, part in enumerate(re.split(f"[{OPEN}{CLOSE}]", snippet.replace(_BREAK, ""))):
        if part:
            out.append([part, i % 2 == 1])
    return out


def _readable(conn: sqlite3.Connection, readable_ids) -> list[int]:
    """The indexed files ``readable_ids`` lets through (asked in parts: SQLite takes a limited number of values)."""
    ids = [r[0] for r in conn.execute("SELECT comic_id FROM docs ORDER BY comic_id")]
    return [cid for i in range(0, len(ids), 900) for cid in sorted(readable_ids(ids[i:i + 900]))]


@renews
def search(db: Session, text: str, *, readable_ids, limit: int = 30) -> dict:
    """Books whose text matches, best first, with up to ``HITS_PER_BOOK`` places each: the chapter (EPUB spine index)
    or page (PDF), its name, and a snippet. ``readable_ids(ids)`` keeps the files the user may see now (switched-off
    libraries, trashed books and the Dump drop out here even before the next index pass). It is asked about every
    indexed file before the search, not about the hits after it: hits the user may not see must not use up MAX_HITS."""
    query = build_query(text)
    if query is None:
        return {"query": text, "books": [], "total_books": 0}
    length = SNIPPET_CHARACTERS if re.search(f"[{_HAN}]", text) else SNIPPET_WORDS
    conn = connect()
    try:
        allowed = _readable(conn, readable_ids)
        try:
            rows = conn.execute(
                "SELECT t.comic_id, t.unit, t.label, snippet(chunks, 0, ?, ?, '…', ?), d.kind "
                "FROM chunks JOIN chunk_text t ON t.id = chunks.rowid JOIN docs d ON d.comic_id = t.comic_id "
                "WHERE chunks MATCH ? AND t.comic_id IN (SELECT value FROM json_each(?)) ORDER BY bm25(chunks) LIMIT ?",
                (OPEN, CLOSE, length, query, json.dumps(allowed), MAX_HITS)).fetchall()
        except sqlite3.OperationalError as exc:  # a query FTS5 cannot take after all: no results, not a 500
            log.info("Full-text search: %r -> %r failed: %s", text, query, exc)
            rows = []
    finally:
        conn.close()
    books: dict[int, dict] = {}
    for cid, unit, label, snip, kind in rows:
        entry = books.setdefault(cid, {"comic_id": cid, "kind": kind, "hits": [], "more": 0})
        if len(entry["hits"]) >= HITS_PER_BOOK:
            entry["more"] += 1
            continue
        pieces = _pieces(snip)
        entry["hits"].append({"unit": unit, "label": label, "snippet": pieces,
                              "match": next((p[0] for p in pieces if p[1]), None)})
    ordered = list(books.values())
    return {"query": text, "books": ordered[:limit], "total_books": len(ordered), "capped": len(rows) >= MAX_HITS}


@renews
def status(readable_ids=None) -> dict:
    """What is indexed; with ``readable_ids`` (``search``) only the books the user may see are counted."""
    conn = connect()
    try:
        where, args = "", ()
        if readable_ids is not None:
            where = " WHERE comic_id IN (SELECT value FROM json_each(?))"
            args = (json.dumps(_readable(conn, readable_ids)),)
        counts = dict(conn.execute(f"SELECT status, COUNT(*) FROM docs{where} GROUP BY status", args).fetchall())
        chars = conn.execute(f"SELECT COALESCE(SUM(chars), 0) FROM docs{where}", args).fetchone()[0]
    finally:
        conn.close()
    path = db_path()
    size = sum(p.stat().st_size for p in (path, path.with_name(path.name + "-wal")) if p.exists())
    return {"indexed": counts.get("ok", 0), "no_text": counts.get("no_text", 0), "failed": counts.get("error", 0),
            "chars": chars, "size": size}


@renews
def chars_of(comic_ids: list[int]) -> dict[int, int]:
    """Characters of text per indexed file (the stats page estimates an e-book's pages from them)."""
    if not comic_ids or not db_path().exists():
        return {}
    conn = connect()
    try:
        out: dict[int, int] = {}
        for i in range(0, len(comic_ids), 500):
            part = comic_ids[i:i + 500]
            marks = ",".join("?" * len(part))
            out.update(conn.execute(f"SELECT comic_id, chars FROM docs WHERE status = 'ok' AND comic_id IN ({marks})",
                                    part).fetchall())
        return out
    finally:
        conn.close()
