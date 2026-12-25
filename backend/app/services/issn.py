"""The ISSN of a magazine issue, read from its file (no online lookup here).

An ISSN identifies a periodical (the magazine, not the issue): eight characters ``NNNN-NNNC``, the last one a check
digit (weights 8..2 over the first seven, modulo 11, 10 written as X). Only a valid one is kept, always in the
hyphenated form: the National Library's catalogue (``isbn_lookup._bn_issn_fetch``) finds a serial only by that form
(checked at the time of writing: ``isbnIssn=1426-2916`` found CD-Action, ``isbnIssn=14262916`` nothing).

Where one comes from (the ISBN rules of services/isbn.py, ISSN-sized):

* a PDF: its document info, the text of its first and last pages (the scan reads the first four anyway), then the
  XMP packet (``prism:issn``, ``prism:eIssn``, ``urn:issn:``) in the file's first and last MB;
* an EPUB: the package's ``dc:identifier`` (``opf:scheme="ISSN"``, ``urn:issn:``), then the text of its
  masthead / contents / copyright pages (named like those, and the first and last three of the spine);
* other files (comic archives, MOBI): none.

Only a number after an "ISSN" label counts ("ISSN 1425-1698", "e-ISSN: 2299-3398", "ISSN (online) ..."): eight
digits alone are far too common. The first one found is the issue's ``Comic.issn``; ``issn_checked`` marks a file
read for it (scan, or the one-time job ``issn_read`` for magazines scanned before). A user's edit locks "issn".
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from posixpath import dirname, join, normpath

from ..models import Comic
from .archive import ArchiveError, zip_read_capped

# "ISSN 1425-1698", "ISSN: 1425 1698", "e-ISSN 2299-3398", "pISSN", "ISSN (online) ...", "ISSN-L ...", "ISSN nr ...",
# "ISSN Print: ...", "issn=..."
_LABEL = re.compile(r"(?<![A-Za-z])(?:[ep]-?)?ISSN(?:-L)? ?(?:\([^)]{0,32}\) ?)?"
                    r"(?:(?:n[ro°º]|numer|number|print(?:ed)?|druk|online|web|digital|edition|version)(?![^\W\d_])\.? ?){0,3}"
                    r"[:：=#‐‑‒–—-]? ?(\d{4}) ?[-‐‑‒–—]? ?(\d{3}[\dXx])(?![\dXx])", re.IGNORECASE)
_URN = re.compile(r"urn:issn:\s*(\d{4})\s*-?\s*(\d{3}[\dXx])", re.IGNORECASE)
_TAGS = re.compile(r"<[^<>]+>")


def check_digit(first7: str) -> str:
    total = sum(int(d) * w for d, w in zip(first7, range(8, 1, -1)))
    value = (11 - total % 11) % 11
    return "X" if value == 10 else str(value)


def normalize_issn(value) -> str | None:
    """"14251698", "1425 1698", "1425-1698" -> "1425-1698"; None when it is not eight characters with a valid check
    digit. "0000-0000" passes the check digit but names no periodical: refused."""
    if not isinstance(value, str):
        return None
    compact = re.sub(r"[\s\-‐‑‒–—]", "", value).upper()
    if not re.fullmatch(r"\d{7}[\dX]", compact) or compact == "00000000":
        return None
    if check_digit(compact[:7]) != compact[7]:
        return None
    return f"{compact[:4]}-{compact[4:]}"


def find_all(text: str | None) -> list[str]:
    """Every valid ISSN after an "ISSN" label (or in an ``urn:issn:``), in order of appearance, no repeats. HTML/XML
    tags are dropped first (an EPUB page puts the number in another span than the label)."""
    if not text:
        return []
    text = " ".join(_TAGS.sub(" ", text).split())
    found: list[tuple[int, str]] = []
    for rx in (_LABEL, _URN):
        for m in rx.finditer(text):
            if (issn := normalize_issn(m.group(1) + m.group(2))) is not None:
                found.append((m.start(), issn))
    out: list[str] = []
    for _, issn in sorted(found):
        if issn not in out:
            out.append(issn)
    return out


# --- reading the files ------------------------------------------------------------------------------------------

_XMP_START, _XMP_END = b"<x:xmpmeta", b"</x:xmpmeta>"
_XMP_ISSN = re.compile(r"<([^<>]*)>\s*([^<\s][^<]{7,19})(?=<)|issn\s*=\s*\"([^\"]{8,20})\"", re.IGNORECASE)
_XMP_WINDOW = 1024 * 1024
PDF_TEXT_PAGES = 4


def _packets(data: bytes) -> list[str]:
    out, at = [], data.find(_XMP_START)
    while at >= 0 and (end := data.find(_XMP_END, at)) >= 0:
        out.append(data[at:end].decode("utf-8", "ignore"))
        at = data.find(_XMP_START, end)
    return out


def _said_in(packet: str) -> list[str | None]:
    """The values of the packet's ISSN elements and attributes."""
    return [normalize_issn(m[3] or m[2]) for m in _XMP_ISSN.finditer(packet) if m[3] or "issn" in m[1].lower()]


def xmp(path: Path) -> list[str]:
    """ISSNs in a PDF's XMP packet (``prism:issn``, ``prism:eIssn``, ``urn:issn:``), searched in the first and the
    last MB of the file only."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            head = fh.read(_XMP_WINDOW)
            tail = b""
            if size > _XMP_WINDOW:
                fh.seek(max(_XMP_WINDOW, size - _XMP_WINDOW))
                tail = fh.read(_XMP_WINDOW)
    except OSError:
        return []
    out: list[str] = []
    for text in _packets(head) + _packets(tail):
        for issn in _said_in(text) + find_all(text):
            if issn and issn not in out:
                out.append(issn)
    return out


def from_pdf_scan(meta: dict[str, str] | None, text: str | None, path: Path) -> list[str]:
    """At a scan: the document info and the first pages' text the scan read anyway; the XMP packet only when they
    named none (two small reads of a file that was just opened)."""
    out: list[str] = []
    for value in list((meta or {}).values()) + [text or ""]:
        for issn in find_all(value):
            if issn not in out:
                out.append(issn)
    return out or xmp(path)


def _page_text(container, index: int) -> str:
    try:
        return container.page_text(index) or ""
    except Exception:  # noqa: BLE001 - a broken text layer: the other pages still count
        return ""


def pdf(path: Path) -> list[str]:
    """The backfill's reading of a PDF: document info, the first and last PDF_TEXT_PAGES pages' text, the XMP."""
    from .archive import PdfContainer

    out: list[str] = []
    try:
        with PdfContainer(path) as container:
            values = list(container.metadata().values())
            count = container.page_count()
            pages = list(range(min(PDF_TEXT_PAGES, count)))
            pages += [i for i in range(max(0, count - PDF_TEXT_PAGES), count) if i not in pages]
            values += [_page_text(container, i) for i in pages]
    except Exception:  # noqa: BLE001 - an unreadable PDF: only the raw XMP bytes
        values = []
    for value in values:
        for issn in find_all(value):
            if issn not in out:
                out.append(issn)
    return out + [i for i in xmp(path) if i not in out]


_PAGE_NAMES = re.compile(r"copyright|colophon|imprint|impressum|masthead|stopka|redakc|wydawc|spis|contents|toc|"
                         r"legal|info|title|front", re.IGNORECASE)
_MAX_MEMBER = 512 * 1024
_IDENTIFIER = re.compile(r"<dc:identifier([^<>]*)>([^<]*)<", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"(?<![\w:-])([\w:-]+)\s*=\s*\"([^\"]*)\"")


def _opf(zf: zipfile.ZipFile) -> tuple[str | None, str]:
    try:
        container = zip_read_capped(zf, "META-INF/container.xml", _MAX_MEMBER).decode("utf-8", "ignore")
    except (KeyError, ArchiveError):
        return None, ""
    m = re.search(r"full-path\s*=\s*\"([^\"]+)\"", container)
    if not m:
        return None, ""
    try:
        info = zf.getinfo(m.group(1))
    except KeyError:
        return None, ""
    if info.file_size > _MAX_MEMBER:
        return m.group(1), ""
    return m.group(1), zf.read(info).decode("utf-8", "ignore")


def _spine(opf_path: str, opf: str) -> list[str]:
    manifest = {}
    for item in re.finditer(r"<item\b([^<>]*)>", opf, re.IGNORECASE):
        attrs = dict(_ATTRIBUTE.findall(item.group(1)))
        if attrs.get("id") and attrs.get("href"):
            manifest[attrs["id"]] = normpath(join(dirname(opf_path), attrs["href"].split("#")[0]))
    refs = [dict(_ATTRIBUTE.findall(ref)).get("idref") for ref in
            re.findall(r"<itemref\b([^<>]*)>", opf, re.IGNORECASE)]
    return [manifest[i] for i in refs if i in manifest]


def epub(path: Path) -> list[str]:
    """An EPUB's ISSN: the package identifiers first, then the text of its masthead / contents pages."""
    out: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            opf_path, opf = _opf(zf)
            for attrs, value in _IDENTIFIER.findall(opf):
                if "issn" in attrs.lower() or "issn" in value.lower():
                    issn = normalize_issn(re.sub(r"(?i)^urn:issn:", "", value.strip()))
                    if issn and issn not in out:
                        out.append(issn)
            if out or opf_path is None:
                return out
            spine = _spine(opf_path, opf)
            named = [s for s in spine if _PAGE_NAMES.search(Path(s).name)]
            for name in dict.fromkeys(spine[:3] + named + spine[-3:]):
                try:
                    info = zf.getinfo(name)
                except KeyError:
                    continue
                if info.file_size > _MAX_MEMBER:
                    continue
                for issn in find_all(zf.read(info).decode("utf-8", "ignore")):
                    if issn not in out:
                        out.append(issn)
                if out:
                    break  # the masthead names the magazine's ISSN; an ad page further on may name another one
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, KeyError):
        return out
    return out


def read_file(comic: Comic) -> list[str]:
    """The backfill's reading of one magazine file (read only, no lock): PDF or EPUB; other types have none."""
    from .books import file_ext

    path = Path(comic.path)
    ext = file_ext(comic.file_name or path.name)
    if ext == ".pdf":
        return pdf(path)
    if ext in (".epub", ".kepub"):
        return epub(path)
    return []


def apply(comic: Comic, found: list[str]) -> bool:
    """Stores what a reading found (the first valid ISSN) and marks the file read. Never over the user's edit
    ("issn" locked); a reading that finds none keeps an ISSN read earlier (the text layer may be gone after a
    replace, the periodical is the same). A changed ISSN is looked up again (``isbn_lookup`` of a magazine holds the
    state of its ISSN lookup). Returns whether the ISSN changed."""
    from .library import locked_fields

    comic.issn_checked = True
    if "issn" in locked_fields(comic):
        return False
    issn = next((i for i in (normalize_issn(v) for v in found or []) if i), None)
    if issn is None or issn == comic.issn:
        return False
    comic.issn = issn
    comic.isbn_lookup = None
    return True


def unread_ids(db) -> list[int]:
    """Library magazine issues not read for an ISSN yet (Dump issues are read by their scan) (PDF / EPUB only: other types have none), an
    unreadable file waiting for its retry left out."""
    from sqlalchemy import func, or_, select

    from ..models import Library

    # (their ids: ``db_statistics``)
    libraries = db.scalars(select(Library.id).where(Library.kind == "magazine", Library.enabled.is_(True))).all()
    return list(db.scalars(
        select(Comic.id)
        .where(Comic.library_id.in_(libraries),
               Comic.issn_checked.is_(False),
               Comic.missing.is_(False), Comic.trashed.is_(False), Comic.error.is_(None),
               Comic.file_role != "attachment",
               or_(*(func.lower(Comic.file_name).like(f"%{ext}") for ext in (".pdf", ".epub", ".kepub"))))
        .order_by(Comic.id)))
