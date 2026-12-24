"""0.56: readers of exported highlights and notes (pure functions, no database): KOReader's exports and sidecar, and
a Kindle's "My Clippings.txt". ``parse(file_name, text)`` picks the reader and gives a list of ``Book``s.

KOReader does not send highlights through its sync server (kosync has only users/auth and syncs/progress), so they
come in as a file the user uploads:
- the Exporter plugin's JSON: one book ``{title, author, file, md5sum, entries: [{page, time, sort, text, note,
  chapter, drawer, color}]}`` or several under ``documents``; ``time`` is a Unix time, ``md5sum`` (optional) the MD5
  of the whole file;
- the Exporter plugin's Markdown: ``# Title``, ``##### Author``, ``## Chapter``, ``### Page N @ <date>``, the text
  (emphasised by default), a note after ``---``, an optional ``[View in book](<file://...>)`` line;
- the book's sidecar ``<book>.sdr/metadata.<ext>.lua``: a Lua table with ``annotations`` (current KOReader) or the
  older ``highlight`` + ``bookmarks``, ``doc_props`` (title, authors) and ``partial_md5_checksum`` (the same id the
  sync uses, ``services/kosync.partial_md5``). Read by a small parser of Lua table literals: nothing is executed.

A Kindle appends every highlight, note and bookmark to ``documents/My Clippings.txt``: ``Title (Author)``, a line
``- Your Highlight on page 12 | Location 170-172 | Added on Monday, 3 January 2022 10:00:00``, an empty line, the
text, ``==========``. The header's words follow the device language (Polish Kindles write other words, e.g.
"zakreślenie", "stronie", "Dodano"), so the header is read by its shape: ``|``-separated parts, a number or range
per part, the part with a weekday/year as the date; the kind (highlight / note / bookmark) by a few known words in
several languages, a note is a short entry whose location is one number. Notes are joined to the highlight they
were written on (the same book, the highlight's location range holds the note's location)."""

from __future__ import annotations

import bisect
import heapq
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import PurePosixPath, PureWindowsPath

MAX_TEXT = 20_000  # characters of one highlight kept (a Kindle clipping limit is far below)


@dataclass
class Entry:
    text: str = ""
    note: str | None = None
    chapter: str | None = None
    page: str | None = None
    location: str | None = None
    position: str | None = None
    created_at: datetime | None = None  # UTC, naive


@dataclass
class Book:
    title: str = ""
    author: str | None = None
    file_name: str | None = None  # the book's file name on the device, when the export names it
    partial_md5: str | None = None  # KOReader's document id (sidecar)
    source: str = "koreader"
    entries: list[Entry] = field(default_factory=list)


class ParseError(ValueError):
    pass


# --- shared ------------------------------------------------------------------------------------------------------

def _clean(value) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ").strip()
    return text[:MAX_TEXT]


def _short(value, limit: int) -> str | None:
    text = " ".join(_clean(value).split())
    return text[:limit] or None


def _local_to_utc(when: datetime) -> datetime:
    """A device's local time (no zone) as UTC, read with this machine's time zone (the server runs in the user's)."""
    return when.astimezone(UTC).replace(tzinfo=None)


def _epoch(value) -> datetime | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not 0 < number < 10_000_000_000:
        return None
    return datetime.fromtimestamp(number, UTC).replace(tzinfo=None)


def _iso_local(value) -> datetime | None:
    """KOReader's sidecar ``datetime`` ("2024-01-31 21:05:09", local time)."""
    if not isinstance(value, str):
        return None
    try:
        return _local_to_utc(datetime.strptime(value.strip()[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


MONTHS = {
    # English
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    # Polish: nominative and genitive ("3 stycznia 2022")
    "styczeń": 1, "stycznia": 1, "luty": 2, "lutego": 2, "marzec": 3, "marca": 3, "kwiecień": 4, "kwietnia": 4,
    "maj": 5, "maja": 5, "czerwiec": 6, "czerwca": 6, "lipiec": 7, "lipca": 7, "sierpień": 8, "sierpnia": 8,
    "wrzesień": 9, "września": 9, "październik": 10, "października": 10, "listopad": 11, "listopada": 11,
    "grudzień": 12, "grudnia": 12,
    # German, French, Spanish (Kindles in those languages)
    "januar": 1, "februar": 2, "märz": 3, "juni": 6, "juli": 7, "oktober": 10, "dezember": 12,
    "janvier": 1, "février": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7, "août": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12,
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
_MONTH_RE = "|".join(sorted((re.escape(m) for m in MONTHS), key=len, reverse=True))
_TIME = r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp]\.?\s?[Mm]\.?)?"


def parse_human_date(text: str) -> datetime | None:
    """A date written for people ("Monday, January 3, 2022 10:00:00 PM", "poniedziałek, 3 stycznia 2022 22:00:00",
    "05 November 2026 03:04:05 PM"), local time -> UTC. None when it cannot be read."""
    if not text:
        return None
    low = text.lower()
    day = month = year = None
    m = re.search(rf"\b(\d{{1,2}})\.?\s+(?:de\s+)?({_MONTH_RE})\.?\s+(?:de\s+)?(\d{{4}})", low)
    if m:
        day, month, year = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
    else:
        m = re.search(rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})", low)
        if m:
            month, day, year = MONTHS[m.group(1)], int(m.group(2)), int(m.group(3))
        else:
            m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})", low)
            if m:
                year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if day is None:
        return None
    hour = minute = second = 0
    rest = low[m.end():]
    tm = re.search(_TIME, rest)
    if tm:
        hour, minute, second = int(tm.group(1)), int(tm.group(2)), int(tm.group(3) or 0)
        meridiem = (tm.group(4) or "").replace(".", "").replace(" ", "")
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
    try:
        return _local_to_utc(datetime(year, month, day, hour, minute, second))
    except ValueError:
        return None


def _name_of(path) -> str | None:
    if not isinstance(path, str) or not path.strip():
        return None
    path = path.strip()
    if path.startswith("file://"):
        path = path[7:]
    path = path.split("?", 1)[0]
    name = PureWindowsPath(path).name if "\\" in path else PurePosixPath(path).name
    return name or None


# --- Lua table literals (KOReader sidecar) --------------------------------------------------------------------------

class _Lua:
    """Reads the Lua value KOReader's ``metadata.*.lua`` returns: tables, strings, numbers, booleans, nil. Tables
    with only 1..n keys become lists, others dicts (number keys stay numbers). Anything else (a function call, an
    operator) is a ParseError: the file is data, never code. The patterns match at a place in the text (a slice would
    copy the rest of the file for every value)."""

    MAX_DEPTH = 50  # tables inside tables; a sidecar has a handful
    NUMBER = re.compile(r"-?(?:0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
    PLAIN = {'"': re.compile(r'[^"\\\n]+'), "'": re.compile(r"[^'\\\n]+")}
    BYTE = re.compile(r"\d{1,3}")
    HEX_BYTE = re.compile(r"[0-9a-fA-F]{2}")
    CODE_POINT = re.compile(r"u\{([0-9a-fA-F]+)\}")
    LONG_OPEN = re.compile(r"\[(=*)\[")
    NAME = re.compile(r"([A-Za-z_]\w*)\s*=(?!=)")
    ESCAPES = {"n": b"\n", "t": b"\t", "r": b"\r", "a": b"\a", "b": b"\b", "f": b"\f", "v": b"\v", "\\": b"\\",
               '"': b'"', "'": b"'", "\n": b"\n"}

    def __init__(self, src: str):
        self.s = src
        self.i = 0
        self.depth = 0

    def fail(self, what: str):
        raise ParseError(f"Not a KOReader sidecar: {what} at character {self.i}")

    def skip(self):
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif s.startswith("--", self.i):
                long = re.match(r"--\[(=*)\[", s[self.i:self.i + 40])
                if long:
                    end = s.find("]" + long.group(1) + "]", self.i)
                    self.i = len(s) if end < 0 else end + len(long.group(1)) + 2
                else:
                    end = s.find("\n", self.i)
                    self.i = len(s) if end < 0 else end + 1
            else:
                break

    def value(self):
        self.skip()
        s, i = self.s, self.i
        if i >= len(s):
            self.fail("end of file")
        c = s[i]
        if c == "{":
            return self.table()
        if c in "\"'":
            return self.string()
        if c == "[" and re.match(r"\[=*\[", s[i:i + 40]):
            return self.long_string()
        m = self.NUMBER.match(s, i)
        if m:
            self.i = m.end()
            text = m.group(0)
            if "x" in text.lower():
                return int(text, 16)
            number = float(text)
            return int(number) if number.is_integer() and not re.search(r"[.eE]", text) else number
        for word, val in (("true", True), ("false", False), ("nil", None)):
            if s.startswith(word, i) and not (s[i + len(word):i + len(word) + 1].isalnum()):
                self.i += len(word)
                return val
        self.fail("unexpected text")

    def string(self) -> str:
        s = self.s
        quote = s[self.i]
        self.i += 1
        plain = self.PLAIN[quote]
        out = bytearray()
        while True:
            if run := plain.match(s, self.i):
                out += run[0].encode("utf-8", "replace")
                self.i = run.end()
            if self.i >= len(s):
                self.fail("unfinished text")
            c = s[self.i]
            if c == quote:
                self.i += 1
                return out.decode("utf-8", "replace")
            if c == "\\":
                nxt = s[self.i + 1:self.i + 2]
                if nxt.isdecimal():
                    m = self.BYTE.match(s, self.i + 1)
                    out.append(int(m.group(0)) & 0xFF)
                    self.i = m.end()
                    continue
                if nxt == "\r":  # "\" + CRLF
                    out += b"\n"
                    self.i += 3 if s[self.i + 2:self.i + 3] == "\n" else 2
                    continue
                if nxt == "x":
                    m = self.HEX_BYTE.match(s, self.i + 2)
                    if not m:
                        self.fail("a bad escape")
                    out.append(int(m.group(0), 16))
                    self.i = m.end()
                    continue
                if nxt == "u":
                    m = self.CODE_POINT.match(s, self.i + 1)
                    if m:
                        if int(m.group(1), 16) > 0x10FFFF:
                            self.fail("a bad escape")
                        out += chr(int(m.group(1), 16)).encode("utf-8", "replace")
                        self.i = m.end()
                        continue
                if nxt == "z":
                    self.i += 2
                    while self.i < len(s) and s[self.i] in " \t\r\n":
                        self.i += 1
                    continue
                out += self.ESCAPES.get(nxt, nxt.encode("utf-8", "replace"))
                self.i += 2
                continue
            self.fail("line break in text")  # the only character left that is not plain

    def long_string(self) -> str:
        m = self.LONG_OPEN.match(self.s, self.i)
        if not m:
            self.fail("unexpected text")
        close = "]" + m.group(1) + "]"
        start = m.end()
        end = self.s.find(close, start)
        if end < 0:
            self.fail("unfinished long text")
        self.i = end + len(close)
        text = self.s[start:end]
        return text[1:] if text.startswith("\n") else text

    def table(self):
        self.i += 1  # "{"
        self.depth += 1
        if self.depth > self.MAX_DEPTH:
            self.fail("too many tables inside tables")
        items: list = []
        keyed: dict = {}
        n = 0
        while True:
            self.skip()
            if self.i >= len(self.s):
                self.fail("unfinished table")
            c = self.s[self.i]
            if c == "}":
                self.i += 1
                self.depth -= 1
                break
            if c == "[" and not re.match(r"\[=*\[", self.s[self.i:self.i + 40]):
                self.i += 1
                key = self.value()
                if isinstance(key, (dict, list)):
                    self.fail("a table as a key")
                self.skip()
                if self.s[self.i:self.i + 1] != "]":
                    self.fail("']' expected")
                self.i += 1
                self.expect("=")
                keyed[key] = self.value()
            else:
                m = self.NAME.match(self.s, self.i)
                if m:
                    self.i = m.end()
                    keyed[m.group(1)] = self.value()
                else:
                    n += 1
                    keyed[n] = self.value()
            self.skip()
            if self.s[self.i:self.i + 1] in (",", ";"):
                self.i += 1
        if keyed and all(isinstance(k, int) and not isinstance(k, bool) for k in keyed) \
                and sorted(keyed) == list(range(1, len(keyed) + 1)):
            items = [keyed[k] for k in range(1, len(keyed) + 1)]
            return items
        return keyed if keyed else []

    def expect(self, ch: str):
        self.skip()
        if self.s[self.i:self.i + 1] != ch:
            self.fail(f"'{ch}' expected")
        self.i += 1


def read_lua(src: str):
    """The value a KOReader sidecar returns (``return { ... }``)."""
    src = src.lstrip("﻿")
    reader = _Lua(src)
    reader.skip()
    if src.startswith("return", reader.i):
        reader.i += len("return")
    value = reader.value()
    reader.skip()
    if reader.i < len(src):
        reader.fail("text after the table")
    return value


def _lua_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):  # a list with holes ({[1] = .., [3] = ..}): numbered entries in order, then the rest
        def number(k) -> bool:
            return isinstance(k, (int, float)) and not isinstance(k, bool)

        return [value[k] for k in sorted(filter(number, value))] + [v for k, v in value.items() if not number(k)]
    return []


_OLD_BOOKMARK_TEXT = re.compile(r"^Page \S+ .* @ \d{4}-\d{2}-\d{2}", re.S)


def parse_sidecar(text: str) -> list[Book]:
    data = read_lua(text)
    if not isinstance(data, dict):
        raise ParseError("Not a KOReader sidecar: no table")
    props = data.get("doc_props") if isinstance(data.get("doc_props"), dict) else {}
    authors = _clean(props.get("authors"))
    book = Book(title=_short(props.get("title"), 512) or "", author=_short(authors.replace("\n", ", "), 512),
                partial_md5=(str(data.get("partial_md5_checksum") or "").lower() or None), source="koreader")
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    if not book.title:
        book.title = _short(stats.get("title"), 512) or ""
    if not book.author and stats.get("authors"):
        book.author = _short(_clean(stats.get("authors")).replace("\n", ", "), 512)
    if not book.partial_md5 and isinstance(stats.get("md5"), str):
        book.partial_md5 = stats["md5"].lower()
    annotations = data.get("annotations")
    if annotations is not None:
        for item in _lua_list(annotations):
            if not isinstance(item, dict):
                continue
            text, note = _clean(item.get("text")), _clean(item.get("note")) or None
            if not text and not note:
                continue  # a bookmark (KOReader stores those in the same list, without text)
            page = item.get("pageref") or item.get("pageno")
            book.entries.append(Entry(
                text=text, note=note, chapter=_short(item.get("chapter"), 512),
                page=_short(page, 32) if page is not None else None,
                position=item.get("pos0") if isinstance(item.get("pos0"), str) else (
                    item.get("page") if isinstance(item.get("page"), str) else None),
                created_at=_iso_local(item.get("datetime"))))
        return [book]
    # KOReader before 2024: highlight = {[page] = {{text, chapter, datetime, pos0, pos1}, ...}}, bookmarks = {...}
    notes: dict[str, str] = {}
    for bm in _lua_list(data.get("bookmarks")):
        if isinstance(bm, dict) and isinstance(bm.get("datetime"), str):
            own = _clean(bm.get("text"))
            if own and own != _clean(bm.get("notes")) and not _OLD_BOOKMARK_TEXT.match(own):
                notes[bm["datetime"]] = own
    highlight = data.get("highlight")
    pages = highlight.items() if isinstance(highlight, dict) else enumerate(_lua_list(highlight), 1)
    for page, items in pages:
        for item in _lua_list(items):
            if not isinstance(item, dict):
                continue
            text = _clean(item.get("text"))
            if not text:
                continue
            book.entries.append(Entry(
                text=text, note=notes.get(item.get("datetime")), chapter=_short(item.get("chapter"), 512),
                page=_short(page, 32), position=item.get("pos0") if isinstance(item.get("pos0"), str) else None,
                created_at=_iso_local(item.get("datetime"))))
    return [book]


# --- KOReader exporter: JSON and Markdown ----------------------------------------------------------------------------

def parse_koreader_json(text: str) -> list[Book]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ParseError(f"Not a KOReader JSON export: {exc}") from None
    docs = data.get("documents") if isinstance(data, dict) and isinstance(data.get("documents"), list) else [data]
    books = []
    for doc in docs:
        if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
            raise ParseError("Not a KOReader JSON export: no entries")
        book = Book(title=_short(doc.get("title"), 512) or "", author=_short(_clean(doc.get("author")).replace("\n", ", "), 512),
                    file_name=_name_of(doc.get("file")), source="koreader")
        for item in doc["entries"]:
            if isinstance(item, list):  # older exports: a list of clippings per entry
                item = item[0] if item and isinstance(item[0], dict) else {}
            if not isinstance(item, dict) or item.get("sort") == "bookmark":
                continue
            text, note = _clean(item.get("text")), _clean(item.get("note")) or None
            if not text and not note:
                continue
            page = item.get("page")
            book.entries.append(Entry(text=text, note=note, chapter=_short(item.get("chapter"), 512),
                                      page=_short(page, 32) if page is not None else None,
                                      created_at=_epoch(item.get("time"))))
        books.append(book)
    return books


_MD_EMPHASIS = (("***", "***"), ("**", "**"), ("*", "*"), ("__", "__"), ("_", "_"), ("~~", "~~"), ("==", "=="),
                ("<u>", "</u>"), ("<mark>", "</mark>"), ("<b>", "</b>"), ("<i>", "</i>"), ("<s>", "</s>"))
_MD_PAGE = re.compile(r"###\s+(?:Page|Strona|Str\.)\s+(\S.*)", re.I)
_MD_AT = re.compile(r"\s@\s")  # "12 @ 05 November 2026 03:04:05 PM"
_MD_LINK = re.compile(r"^\[[^\]]*\]\(<?(file://[^>)]*)>?\)\s*$")


def _unemphasise(text: str) -> str:
    text = text.strip()
    for left, right in _MD_EMPHASIS:
        if len(text) > len(left) + len(right) and text.startswith(left) and text.endswith(right):
            return text[len(left):len(text) - len(right)].strip()
    return text


def parse_koreader_markdown(text: str) -> list[Book]:
    books: list[Book] = []
    book: Book | None = None
    chapter: str | None = None
    current: dict | None = None  # {"lines": [...], "note": [...] or None, "page", "date"}

    def close():
        nonlocal current
        if current is not None and book is not None:
            body = "\n".join(current["lines"]).strip()
            note = "\n".join(current["note"]).strip() if current["note"] is not None else ""
            if body or note:
                book.entries.append(Entry(text=_clean(_unemphasise(body)), note=_clean(note) or None, chapter=chapter,
                                          page=_short(current["page"], 32), created_at=parse_human_date(current["date"] or "")))
        current = None

    for raw in text.lstrip("﻿").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if line.startswith("# ") and not line.startswith("##"):
            close()
            book = Book(title=_short(line[2:], 512) or "", source="koreader")
            books.append(book)
            chapter = None
            continue
        if book is None:
            continue
        if line.startswith("##### "):
            close()
            book.author = _short(line[6:], 512)
            continue
        m = _MD_PAGE.match(line)
        if m:
            close()
            at = _MD_AT.search(m[1])
            page, date = (m[1][:at.start()].rstrip(), m[1][at.end():].lstrip()) if at else (m[1], None)
            current = {"lines": [], "note": None, "page": page, "date": date}
            continue
        if line.startswith("## ") or line.strip() == "##":
            close()
            chapter = _short(line[3:], 512) if line.startswith("## ") else None
            continue
        if re.match(r"^_Generated at: .*_$", line.strip()):
            close()
            continue
        link = _MD_LINK.match(line.strip())
        if link:
            book.file_name = book.file_name or _name_of(link.group(1))
            continue
        if current is None:
            continue
        if line.strip() == "---" and current["note"] is None:
            current["note"] = []
            continue
        (current["note"] if current["note"] is not None else current["lines"]).append(line)
    close()
    if not books or not any(b.entries for b in books):
        raise ParseError("Not a KOReader Markdown export (no '# Title' with '### Page' entries)")
    return books


# --- Kindle "My Clippings.txt" ----------------------------------------------------------------------------------------

SEPARATOR = re.compile(r"^={8,}\s*$", re.M)
# the kind of a clipping by the words of the device language; unknown words: decided by the entry's shape
_KIND_WORDS = {
    "bookmark": ("bookmark", "zakładk", "lesezeichen", "signet", "marcador", "segnalibro"),
    "note": ("note", "notatk", "notiz", "nota "),
    "highlight": ("highlight", "zakreśl", "wyróżn", "podkreśl", "markierung", "surlign", "subrayado", "evidenziazione"),
}
_PAGE_WORDS = ("page", "stron", "str.", "seite", "página", "pagina")
_LOC_WORDS = ("location", "loc.", "lokalizac", "pozycj", "poz.", "position", "posición", "posizione")
_DATE_HINT = re.compile(r"\d{4}")
_NUMBER = re.compile(r"(\d+)(?:\s*[-–]\s*(\d+))?")


def _kind_of(header: str) -> str | None:
    low = header.lower()
    for kind, words in _KIND_WORDS.items():  # bookmark first: "zakładka" never reads as a note
        if any(w in low for w in words):
            return kind
    return None


def _split_title(line: str) -> tuple[str, str | None]:
    """"Title (Author)" -> (title, author); the author is the last bracketed group (titles hold brackets too)."""
    line = line.strip().lstrip("﻿").strip()
    if line.endswith(")"):
        depth = 0
        for i in range(len(line) - 1, -1, -1):
            if line[i] == ")":
                depth += 1
            elif line[i] == "(":
                depth -= 1
                if depth == 0:
                    title, author = line[:i].strip(), line[i + 1:-1].strip()
                    if title and author:
                        return title, author
                    break
    return line, None


def _header_parts(header: str) -> dict:
    """page, location, date and kind from the "- Your Highlight on page 12 | Location 170-172 | Added on ..." line."""
    out: dict = {"page": None, "location": None, "date": None, "kind": _kind_of(header)}
    parts = [p.strip() for p in header.lstrip("-–— ").split("|")]
    loose: list[str] = []
    for part in parts:
        low = part.lower()
        if _DATE_HINT.search(part) and (parse_human_date(part) or re.search(r"\d{1,2}:\d{2}", part)):
            out["date"] = parse_human_date(part)
            continue
        m = _NUMBER.search(part)
        if not m:
            continue
        value = m.group(0).replace(" ", "").replace("–", "-")
        if any(w in low for w in _LOC_WORDS):
            out["location"] = value
        elif any(w in low for w in _PAGE_WORDS):
            out["page"] = value
        else:
            loose.append(value)
    for value in loose:  # words not known: a range is a location, a single number a page
        if out["location"] is None and ("-" in value or out["page"] is not None):
            out["location"] = value
        elif out["page"] is None:
            out["page"] = value
    return out


def _range(value: str | None) -> tuple[int, int] | None:
    if not value or len(value) > 40:  # no location has twenty digits
        return None
    m = _NUMBER.fullmatch(value.strip())
    if not m:
        return None
    first, last = m.group(1), m.group(2) or m.group(1)
    if len(last) < len(first):  # "1701-02": older devices write the digits that change
        last = first[:-len(last)] + last
    return int(first), max(int(first), int(last))


class _Places:
    """Which highlight of a book a note was written on: the last one that holds its location, or without a location
    the last one on its page. Prepared once per book: going over all highlights for every note takes minutes in a
    file with many of both."""

    def __init__(self, entries: list[Entry]):
        self.by_page = {entry.page: entry for entry in entries if entry.page}
        spans = sorted((*span, n) for n, entry in enumerate(entries) if (span := _range(entry.location)))
        # the places where a range begins or has ended, each with the last highlight that holds it (None: no one)
        self.borders = sorted({at for start, end, _ in spans for at in (start, end + 1)})
        self.holders: list[Entry | None] = []
        begun: list[tuple[int, int]] = []  # a heap of (-number, end), the last highlight first
        spans.reverse()
        for border in self.borders:
            while spans and spans[-1][0] <= border:
                _, end, n = spans.pop()
                heapq.heappush(begun, (-n, end))
            while begun and begun[0][1] < border:
                heapq.heappop(begun)
            self.holders.append(entries[-begun[0][0]] if begun else None)

    def find(self, loc: tuple[int, int] | None, page: str | None) -> Entry | None:
        if not loc:
            return self.by_page.get(page)
        at = bisect.bisect_right(self.borders, loc[0]) - 1
        return self.holders[at] if at >= 0 else None


def parse_kindle(text: str) -> list[Book]:
    chunks = SEPARATOR.split(text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n"))
    books: dict[tuple[str, str | None], Book] = {}
    pending_notes: list[tuple[Book, dict, str]] = []
    seen = 0
    for chunk in chunks:
        lines = chunk.strip().split("\n")
        if len(lines) < 2 or not lines[1].lstrip().startswith(("-", "–", "—")):
            continue
        seen += 1
        title, author = _split_title(lines[0])
        head = _header_parts(lines[1])
        body = _clean("\n".join(lines[2:]))
        book = books.setdefault((title, author), Book(title=_short(title, 512) or "", author=_short(author, 512),
                                                      source="kindle"))
        kind = head["kind"]
        if kind is None:  # words not known: a short text on one location is a note, an empty one a bookmark
            loc = _range(head["location"])
            kind = "bookmark" if not body else ("note" if loc and loc[0] == loc[1] and len(body) < 400 and book.entries else "highlight")
        if kind == "bookmark" or not body:
            continue
        if kind == "note":
            pending_notes.append((book, head, body))
            continue
        book.entries.append(Entry(text=body, page=_short(head["page"], 32), location=_short(head["location"], 64),
                                  created_at=head["date"]))
    places = {id(book): _Places(book.entries) for book in books.values()}
    for book, head, body in pending_notes:
        loc, page = _range(head["location"]), head["page"]
        target = places[id(book)].find(loc, page)
        if target is not None and not target.note:
            target.note = body
        else:  # a note on its own (no highlight under it)
            book.entries.append(Entry(text="", note=body, page=_short(page, 32), location=_short(head["location"], 64),
                                      created_at=head["date"]))
    if not seen:
        raise ParseError("Not a Kindle 'My Clippings.txt' (no '==========' entries)")
    return [b for b in books.values() if b.entries]


# --- one entry point ---------------------------------------------------------------------------------------------------

def parse(file_name: str, text: str) -> list[Book]:
    """Books with their highlights from an uploaded export, by its name and content. ParseError when it is none of
    the known formats, or a damaged one."""
    try:
        return _parse(file_name, text)
    except ParseError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:  # a number or a nesting nobody writes
        raise ParseError(f"The file is damaged: {str(exc)[:200]}") from None


def _parse(file_name: str, text: str) -> list[Book]:
    name = (file_name or "").lower()
    body = text.lstrip("﻿")
    head = body.lstrip()[:200]
    if name.endswith(".lua") or head.startswith(("return", "-- we can read Lua syntax")):
        return parse_sidecar(body)
    if name.endswith(".json") or head.startswith(("{", "[")):
        return parse_koreader_json(body)
    if SEPARATOR.search(body) and not name.endswith(".md"):
        return parse_kindle(body)
    if name.endswith((".md", ".markdown")) or re.search(r"^### ", body, re.M):
        return parse_koreader_markdown(body)
    raise ParseError("Unknown file: upload KOReader's JSON or Markdown export, a metadata.*.lua sidecar or a "
                     "Kindle's My Clippings.txt")
