"""E-books: metadata and the cover read from the file itself (no online source).

EPUB  — the OPF package: Dublin Core fields, Calibre / EPUB 3 series, the cover image, the spine (chapters).
PDF   — document info (Title, Author, CreationDate) and the first page as the cover.
MOBI / AZW / AZW3 / PRC / PDB — the PalmDB container: the MOBI header (full title, encoding) and EXTH records
        (author, publisher, description, ISBN, date, language, cover record). A PDB that is not MOBI
        (eReader, plain PalmDOC) keeps what the file name says.
FB2 / FB2.ZIP — the FictionBook XML description (title, authors, sequence, annotation, embedded cover).
KEPUB — a Kobo EPUB: read like an EPUB.
DJVU  — scanned books: the first page as the cover and the page count (djvulibre, when installed).
DOCX / ODT — the document properties (title, author, date). HTML — the <title>. TXT / RTF — the file name.

Each reader opens the file once and reads only what it needs: the MOBI reader seeks to record 0, the cover record and
a bounded number of text records, the EPUB reader pulls the package, the cover and the chapters' text out of the zip.
"""

import base64
import hashlib
import io
import logging
import re
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import zipfile
from collections.abc import Container
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

from .. import iostats
from . import book_xml, images, person_names
from .archive import MAX_PAGE_BYTES, ArchiveError, check_member_size, zip_read_capped

if TYPE_CHECKING:
    from .book_readings import Seen
    from .isbn_pages import Own

log = logging.getLogger(__name__)

BOOK_EXTS = {".epub", ".kepub", ".pdf", ".mobi", ".azw", ".azw3", ".prc", ".pdb", ".fb2", ".fb2.zip", ".djvu", ".djv",
             ".txt", ".rtf", ".docx", ".odt", ".html", ".htm"}
# e-books the browser cannot show: offered for download (and through OPDS) only
DOWNLOAD_ONLY_EXTS = BOOK_EXTS - {".epub", ".kepub", ".pdf"}
# Files that only ever go with a book (extras, maps, audio, scans): never a book of their own. A PDF can be
# either: it is a book until the user (or a matching name) makes it an attachment.
ATTACHMENT_EXTS = {".zip", ".rar", ".7z", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp3", ".m4a", ".m4b", ".flac",
                   ".ogg", ".opus"}
# Double extensions: the part after the last dot is not the file type ("Title.fb2.zip" is an FB2 book)
_DOUBLE_EXTS = (".fb2.zip",)


# Archives of page images (CBZ, CBR, ...): never an e-book, whatever the format says (an artbook's format is "book"
# since 0.28; its pages are read like a comic's)
PAGE_ARCHIVE_EXTS = {".cbz", ".zip", ".cbr", ".rar", ".cb7", ".7z", ".cbt", ".tar"}


# 0.51: a book can be a comic archive. The comic-only archive types are a book
# of their own in a Books library, read page by page like a comic; a plain ZIP/RAR/7z there stays a book's
# attachment (ATTACHMENT_EXTS), as before.
BOOK_ARCHIVE_EXTS = {".cbz", ".cbr", ".cb7", ".cbt"}


def is_book_archive_name(name) -> bool:
    """A comic archive type a book may have (``BOOK_ARCHIVE_EXTS``)."""
    return file_ext(str(name)) in BOOK_ARCHIVE_EXTS


def is_page_archive(comic) -> bool:
    """A comic-style archive read page by page: everywhere, except a plain ZIP/RAR/7z/TAR in a Books library (a
    book's attachment there); 0.51: a CBZ/CBR/CB7/CBT in Books is a book read page by page."""
    library = getattr(comic, "library", None)
    if comic.file_ext not in PAGE_ARCHIVE_EXTS:
        return False
    return not (library is not None and library.kind == "book") or comic.file_ext in BOOK_ARCHIVE_EXTS


def is_ebook(comic) -> bool:
    """A file read as an e-book (chapters, no page images): the format "book" and not a page archive in Artbooks."""
    return comic.format == "book" and not is_page_archive(comic)


def file_ext(name: str | Path) -> str:
    """The file type of a name, lower case: ".fb2.zip" for a zipped FB2, else the last suffix."""
    lower = str(name).lower()
    for ext in _DOUBLE_EXTS:
        if lower.endswith(ext):
            return ext
    return Path(lower).suffix


@lru_cache(maxsize=50_000)
def file_stem(name: str | Path) -> str:
    """The name without its file type ("Title.fb2.zip" -> "Title")."""
    name = Path(name).name
    return name[:len(name) - len(file_ext(name))] if file_ext(name) else name

_NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "fb": "http://www.gribuser.ru/xml/fictionbook/2.0",
    "xl": "http://www.w3.org/1999/xlink",
}
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"RIFF", b"BM")
_TAGS = re.compile(r"<[^<>]+>")  # without "<" inside: text full of "<" is read once, not once per "<"
_WS = re.compile(r"\s+")
MAX_TEXT = 100_000  # characters of one value of a file's metadata that are looked at


class BookError(Exception):
    pass


@dataclass
class BookInfo:
    title: str | None = None
    authors: list[str] = field(default_factory=list)
    publisher: str | None = None
    year: int | None = None
    language: str | None = None
    description: str | None = None
    series: str | None = None
    series_index: str | None = None
    isbn: str | None = None
    # 0.31: every valid ISBN found in the file's metadata (ISBN-13, in the file's order)
    isbns: list[str] = field(default_factory=list)
    cover: bytes | None = None
    # EPUB: content documents in reading order (the "pages" of an e-book are its chapters)
    spine: list[str] = field(default_factory=list)
    page_count: int = 0
    source: str = "file"
    # the ISBNs the pages print, the book's own apart from other books' (``isbn_pages.Own``), read in the same open as the
    # metadata: EPUB, MOBI/AZW3, PDF. None: a type whose text is not read
    printed: "Own | None" = None
    # characters of text in a reflowable e-book (EPUB, MOBI/AZW3, FB2), counted in the same open: its pages are
    # estimated from it (services/book_pages.py). None: not counted (a type without it); 0: nothing usable
    text_chars: int | None = None
    # 0.79: every language the metadata declares (EPUB dc:language, in order; ``language`` is the first) and the
    # verdict of the body text (``language.from_book_text``: EPUB, PDF, MOBI/AZW3; None: not clear or not read)
    languages: list[str] = field(default_factory=list)
    text_language: str | None = None
    # the year of the work's first publication when the metadata states it apart from the edition's date (EPUB 2
    # ``<dc:date opf:event="original-publication">``); ``year`` stays the first date the file names
    original_year: int | None = None


TEXT_MAX = 512  # = the title column; an EPUB dc:title can be megabytes, a PDF Title unbounded


def read_book(path: Path) -> BookInfo:
    """The e-book's metadata, its names capped (``TEXT_MAX``): what follows (title clean-up, cycle and magazine
    patterns) never works on megabytes of untrusted text. Their letters are composed and mojibake is undone
    (``clean_text``), as in the file name. A cover that cannot be shown (cut short, no picture, too large) is no cover:
    the rest of the book is whole."""
    info = clean_info(_read_any(path))
    if info.cover and not images.whole(info.cover):
        log.warning("The cover inside %s is damaged; a drawn one is used", Path(path).name)
        info.cover = None
    return info


def clean_info(info: BookInfo) -> BookInfo:
    """``info`` with its names capped and cleaned (``read_book``), in place."""
    info.title = _cap(info.title)
    info.series = _cap(info.series, 255)
    info.publisher = _cap(info.publisher, 255)
    info.authors = [a for a in (_cap(a, 255) for a in info.authors) if a][:20]
    return info


def _cap(text: str | None, size: int = TEXT_MAX) -> str | None:
    if not isinstance(text, str):
        return text
    return clean_text(text[:size]).strip() or None


def _read_any(path: Path) -> BookInfo:
    ext = file_ext(path)
    if ext in (".epub", ".kepub"):
        return read_epub(path)
    if ext == ".pdf":
        return read_pdf(path)
    if ext in (".mobi", ".azw", ".azw3", ".prc"):
        return read_mobi(path)
    if ext == ".pdb":
        try:
            return read_mobi(path)
        except BookError:  # eReader / plain PalmDOC: no metadata we can read, the file name says the rest
            return BookInfo(source="filename", page_count=1)
    if ext == ".fb2":
        return read_fb2(path)
    if ext == ".fb2.zip":
        return read_fb2_zip(path)
    if ext in (".djvu", ".djv"):
        return read_djvu(path)
    if ext in (".docx", ".odt"):
        return read_office(path)
    if ext in (".html", ".htm"):
        return read_html(path)
    if ext in (".txt", ".rtf"):
        return BookInfo(source="filename", page_count=1)
    raise BookError(f"Not an e-book format: {ext}")


# --- helpers ---------------------------------------------------------------------------------

def _clean(text: str | None) -> str | None:
    if not text:
        return None
    text = _WS.sub(" ", _TAGS.sub(" ", text[:MAX_TEXT])).strip()
    return text or None


# EPUB 2 ``opf:event`` values of a dc:date that dates the work, not the e-book (its creation, modification or
# publication as an edition)
ORIGINAL_EVENTS = ("original-publication", "first-publication")
# a year in brackets in a book's file name ("Title (1912)"): stated by the name, so it is the book's year
_BRACKET_YEAR = re.compile(r"[\(\[]\s*(1[5-9]\d\d|2[01]\d\d)\s*[\)\]]")


def bracket_year(stem: str | None) -> int | None:
    """The year a book's file name states in brackets ("Title (1912)", "Author - Title [1887]"), else None. A bare
    number is no such year ("Orwell - 1984", "2001 A Space Odyssey")."""
    m = _BRACKET_YEAR.search(stem or "")
    return int(m.group(1)) if m and int(m.group(1)) <= _this_year() + 1 else None


def _year(value: str | None) -> int | None:
    m = re.search(r"(?<!\d)(1[5-9]\d\d|20\d\d|21\d\d)(?!\d)", value or "")
    return int(m.group(1)) if m else None


def _index(value: str | None) -> str | None:
    """Series position as the app writes numbers: "3", "2.5" (never "3.0")."""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    try:
        f = float(v)
    except ValueError:
        return v[:32]
    return str(int(f)) if f.is_integer() else str(f)


def _is_image(data: bytes | None) -> bool:
    return bool(data) and data[:4].startswith(_IMAGE_MAGIC)


# Anna's Archive names: "Title -- Author(s) -- Edition, place, Year -- Publisher -- isbn13 N -- <md5> --
# Anna's Archive", each field cut by the file-name length limit ("Anna's A", an md5 of 30 hex digits), ":" written "_"
_HASH = re.compile(r"^[0-9a-f]{16,32}$", re.I)
_ANNAS = re.compile(r"anna.?s.?archive|annas-archive|libgen|z-library", re.I)
_ANNAS_CUT = re.compile(r"^anna.?s(?:\s+a\w*)?(?:\s*\(\d+\))?$", re.I)  # "Anna's A", "Anna's Arch", "Anna's Archive (1)"
_ISBN_PART = re.compile(r"^(?:isbn(?:1[03])?[:\s]*)?[\dXx][\d\s-]{8,16}[\dXx]$", re.I)
_EMPTY = {"none", "null", "unknown", "n/a", "[n.p.]", "[s.l.]", "[b.m.]"}
_CORPORATE = re.compile(r"\b(?:inc|ltd|llc|publishing|publishers?|press|books|wydawnictwo|verlag|editions?|media|"
                        r"company|corporation|group)\b\.?", re.I)
_ROLE = re.compile(r"^(?:author|editor|ed\.|illustrator|translator|translated|introduction|foreword|and|with)$", re.I)
# what shops, sites and converters add in brackets: "[KSIĄŻKA]", "(Z-Library)", "(v5.0)", "(300dpi)", "[2019, EPUB]"
_TAG = re.compile(r"\s*[\[\(](?:ksi[^\]\)]{0,8}ka|e-?book|pdf|epub|mobi|azw3?|retail|scan|skan|polish|pl|pol|en|eng|de|ger|fr|es|ru|"
                  r"v\d{1,2}\.\d{1,3}|\d{2,4}\s?dpi|\d{4},\s*(?:epub|pdf|mobi|azw3)|"
                  r"(?:z-?lib(?:rary)?|1lib|libgen)\b[^\]\)]{0,60})[\]\)]\s*", re.I)
# the sites that name a file "Title (Author)" or "Title by Author"
_SITE_TAG = re.compile(r"[\[\(](?:z-?lib(?:rary)?|1lib|libgen)\b", re.I)
# a second copy of a file: "Title (1)", "Title (kopia)", "Title - Copy", "Title - Kopie (2)"
_COPY_MARK = re.compile(r"(?:\s+-\s+(?:copy|kopia|kopie)(?:\s*\(\d{1,2}\))?|\s+\((?:\d{1,2}|copy|kopia|kopie)\))$", re.I)
# the end of a release name, its dots already spaces: "Title 2019 Retail EPUB-GROUP"
_RELEASE_TAIL = re.compile(r"(?:\s+(?:retail|e-?book|epub|mobi|pdf|azw3|scan|polish|pl))+(?:-\w+)?$", re.I)


def clean_text(text: str) -> str:
    """A name with its letters composed (a file from a Mac writes "ó" as two characters) and its mojibake undone."""
    return fix_mojibake(unicodedata.normalize("NFC", text))


def fix_mojibake(text: str) -> str:
    """UTF-8 read as Windows-1250/1252 ("MichaĹ‚" -> "Michał", "donâ€™t" -> "don’t"); left as it is when it does not
    decode."""
    if not re.search(r"[ĹÄĂÃÅÂâ]", text):
        return text
    for enc in ("cp1250", "cp1252"):
        try:
            fixed = text.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if fixed != text:
            return fixed
    return text


def _isbn_part(part: str) -> str | None:
    """A field that is only an ISBN ("isbn13 9780000000026", "9780000000033"): its ISBN-13, else None."""
    return normalize_isbn(re.sub(r"(?i)^isbn(?:1[03])?[:\s]*", "", part)) if _ISBN_PART.match(part) else None


def _annas_marker(part: str) -> bool:
    return bool(_ANNAS.search(part) or _ANNAS_CUT.match(part) or _HASH.match(part) or _isbn_part(part))


def _part_year(text: str) -> int | None:
    """The last plausible year in an edition/place part ("Bath, United Kingdom, 2020" -> 2020), ISBNs left out."""
    text = re.sub(r"\d[\d-]{8,}[\dXx]", " ", text)
    years = [int(y) for y in re.findall(r"(?<!\d)(1[4-9]\d\d|20\d\d)(?!\d)", text)]
    years = [y for y in years if y <= _this_year() + 1]
    return years[-1] if years else None


def _this_year() -> int:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).year


def _dots(text: str) -> str:
    """"_" in an author or publisher field: "." after an initial or an abbreviation ("Henry D_ Smith", "Inc_",
    "sp_ z o_o_"), "/" between two words ("Books_Fortress"); an unclosed bracket cut by the length limit goes."""
    text = re.sub(r"\bsp_\s*z\s*o_o_?", "sp. z o.o.", text, flags=re.I)
    text = re.sub(r"\s_(?=\s|$)", " ", text)  # "Poznań _": a ":" with nothing after it
    text = re.sub(r"_(?=\s|$|[A-Z]_)", ".", text)
    text = re.sub(r"(?<=\w)_(?=\w)", "/", text).replace("_", " ")
    text = re.sub(r"\s*[\(\[][^\)\]]*$", "", text)  # "DK Publishing (Dorling" -> "DK Publishing"
    return _WS.sub(" ", text).strip(" ,;:")


def _publisher(text: str | None) -> str | None:
    if not text:
        return None
    text = re.sub(r"\[\s*[A-Za-z]_?\s*[a-z]_?\s*\]", " ", text)  # "[N_p_]", "[S_l_]": no place
    # " _ " between two parts is the catalogue's ":" ("Munich ; New York _ Prestel"): kept as ":", so
    # clean_name sees "Place : Publisher" and keeps "Prestel" (it was dropped: "Munich ; New York Prestel")
    text = re.sub(r"\s_\s+(?=\S)", " : ", text)
    text = re.sub(r"(?<=\w)_(com|net|org|info|pl|co_uk|io)$", lambda m: "." + m.group(1).replace("_", "."), text.strip())
    text = _dots(text)
    if re.match(r"(?i)lightning source\b", text):  # the print-on-demand printer the edition part names
        return None
    return None if not text or text.casefold() in _EMPTY else text


# a bare role tag ("(tran_)", "(translator)": the piece is a translator) or a piece that starts with the role; never
# "Author (Translated by X)" (the author stays, the bracket goes)
_TRANSLATOR = re.compile(r"\(\s*(?:tran|trans|transl|translator|tłum|tlum)[._\s]*\)|^\s*(?:translated\s+by|tłum\.|"
                         r"tłumaczenie|przekład)(?=\s|$)", re.I)


def split_authors(text: str | None) -> list[str]:
    """0.79: an author field as people ("Moreland, Ellen Grace; Hayashi, Kenjirō" -> "Ellen Grace Moreland",
    "Kenjirō Hayashi"): the Anna's Archive reading (";" between people, "Family, Given" only with a comma, role tags and
    translators out, a cut last name dropped). Never a name with ";" in it."""
    return [n for n in _annas_authors(text or "") if ";" not in n]


# --- ("Surname; Given; Surname; Given" is two people, not four): one rule for a book's authors, wherever they are read

# a name's academic title ("dr Jan Nowak"); only before a name of 2+ words
_NAME_TITLE = re.compile(r"^(?:dr|prof|mgr|inż|hab)\.?\s+(?=\S+\s+\S)", re.I)
# "słowo wstępne: X", "Wstęp: X": a contributor, no author (kept only when nobody else is named)
_CONTRIBUTOR = re.compile(r"^\s*(?:słowo\s+wstępne|przedmowa|wstęp|posłowie|wybór|ilustracje|ilustrował[a]?|redakcja|"
                          r"red\.|foreword|introduction|preface|afterword|illustrations?|illustrated|edited|editor|"
                          r"translation|translated|tłumaczenie|przekład)\b[^:]{0,40}:\s*", re.I)
_LABEL = re.compile(r"^\s*[^:,;]{1,40}:\s+(?=\S)")  # any other "label: Name"
# life years with a role word, nothing else ("1973- author"); never a name's last word ("Folda Author")
_ROLE_TAIL = re.compile(r"^[\d\s,?–-]*\b(?:author|autor|autorka|editor|ed\.|red\.|illustrator|ilustrator)\.?\s*$",
                        re.I)
_LIFE_YEARS = re.compile(r"^(?:ca\.?\s*)?\d{3,4}\s*[-–]?\s*(?:\d{2,4})?\s*\??$")
_MAIL = re.compile(r"\s*<[^<>\s]*@[^<>\s]*>")
_NAME_SUFFIX = re.compile(r"^(?:jr|sr|ii|iii|iv)\.?$", re.I)  # "Jan Nowak, Jr.": one person
# a whole entry that stands for several people, never split or turned round ("Opracowanie zbiorowe")
_COLLECTIVE = re.compile(r"^(?:opracowanie\s+zbiorowe|praca\s+zbiorowa|polscy\s+fani\b|various(?:\s+authors)?\b|"
                         r"różni\s+autorzy|anonim\b|anonymous\b)", re.I)
_LATIN_WORD = re.compile(r"[A-Za-zÀ-ɏḀ-ỿ'’.\-]+")
_ROLE_BRACKET = re.compile(r"\s*(?:auth?|author|autor|tran|trans|transl|ed|eds|editor|ill|ilustr|text\s+by|red|"
                           r"translated\s+by.*)[._\s]*", re.I)
# 0.90: dotted initials are a person's given names ("Tolkien, J.R.R."), never an organisation's acronym
_INITIALS = re.compile(r"^(?:[^\W\d_]\.\s?){1,4}$")
# 0.90: "et al", "i inni", "i in." after a name, "red." before or after it: no part of the name
_OTHERS = re.compile(r"(?:^|[\s,]+)(?:et\s+al|i\s+inni|i\s+in|and\s+others)\.?$", re.I)
_EDITOR_WORD = re.compile(r"^red\.\s+(?=\S)|\s+red\.?$", re.I)
# 0.90: a translator's role written as a word after the name ("Jan Nowak tłum."), as "(tłum.)" already is
_TRANSLATOR_TAIL = re.compile(r"\S\s+(?:tłum|tlum)\.?$", re.I)


def _acronym(name: str) -> bool:
    """"ACME", "PZWL", "UNESCO": one word in capitals, an organisation as it writes itself."""
    if _INITIALS.match(name.strip()):
        return False
    word = name.strip(" .")
    return " " not in word and len(word) >= 2 and word.isupper() and any(ch.isalpha() for ch in word)


def _body(name: str) -> bool:
    """An organisation, not a person: an acronym, a collective name or a company ("X Books")."""
    return _acronym(name) or bool(_COLLECTIVE.match(name)) or bool(_CORPORATE.search(name))


def _one_word(name: str) -> bool:
    """One word, a particle before it allowed ("de Souza")."""
    words = name.split()
    return len(words) == 1 or (len(words) == 2 and words[0].casefold() in _PARTICLES)


def _hint_words(text: str | None) -> str:
    from .authors import name_words

    return f" {' '.join(name_words(text or ''))} " if text else ""


def _side_by_side(hint: str, a: str, b: str) -> bool:
    """The hint (a file name, a title) writes these two next to each other, in either order."""
    from .authors import name_words

    wa, wb = " ".join(name_words(a)), " ".join(name_words(b))
    return bool(hint and wa and wb) and (f" {wa} {wb} " in hint or f" {wb} {wa} " in hint)


def _in_hint(hint: str, name: str) -> bool:
    from .authors import name_words

    words = " ".join(name_words(name))
    return bool(hint and words) and f" {words} " in hint


def _pairs(tokens: list[str], hint: str = "", listed: bool = False) -> list[str] | None:
    """"Family, Given[, Family, Given...]" -> "Given Family" names; None when the tokens do not read that way.
    ``listed``: separate list entries (a list an older build split on its commas), paired only when it is clear: two
    entries unless the hint names both apart, or 4+ whose every family part is one word.
    An odd last word of 5+ is a name the length limit cut ("...; Oka")."""
    n = len(tokens)
    if n < 2 or any(_body(t) for t in tokens):
        return None
    if listed and not all(_LATIN_WORD.fullmatch(w) for t in tokens for w in t.split()):
        return None  # "山田花子", "田中一郎": names written without spaces are never pairs of words
    if n == 2:
        family, given = tokens
        if len(family.split()) > 3 or len(given.split()) > 4:
            return None
        if not (_one_word(family) or _one_word(given) or family.split()[0].casefold() in _PARTICLES):
            return None  # "Jan Nowak, Anna Kowalska": two people
        # the hint names both apart ("Zorn and Brandt - ..."): two people; it names them together, or not at all
        # (a list cut from a longer name): one person
        clear = person_names.is_given(given.split()[0]) and not person_names.is_given(family)
        if listed and not (_side_by_side(hint, family, given) or clear) \
                and _in_hint(hint, family) and _in_hint(hint, given):
            return None
        if listed and (not _one_word(family) or len(given.split()) > 2) and not _side_by_side(hint, family, given):
            return None  # "Qjan Zqnowak", "Zqhouse": a full name and another entry, unless the hint pairs them
        return [_turned(family, given)]
    if n % 2 and n >= 5 and _one_word(tokens[-1]):
        tokens, n = tokens[:-1], n - 1
    if n % 2 == 0 and n >= 4 and all(_one_word(t) for t in tokens[::2]) \
            and all(len(t.split()) <= 3 for t in tokens[1::2]):
        return [_turned(tokens[i], tokens[i + 1]) for i in range(0, n, 2)]
    return None


def _turned(family: str, given: str) -> str:
    """"Given Family"; a suffix joined to the given part goes after the family name ("King", "Martin Luther Jr." ->
    "Martin Luther King Jr.")."""
    words = given.split()
    if len(words) >= 2 and (_NAME_SUFFIX.match(words[-1]) or person_names.is_degree(words[-1])):
        return f"{' '.join(words[:-1])} {family} {words[-1]}"
    return f"{given} {family}"


def _role_pairs(parts: list[str]) -> bool:
    """"Family, Given" pairs of single words, some of them role words ("Translator, Zq;
    Author, Zq"): there the role words are names (Zq Translator, Zq Author), not roles."""
    words = [p.strip(" .") for p in parts if p.strip(" .")]
    return len(words) >= 2 and len(words) % 2 == 0 and all(" " not in w for w in words) \
        and any(_ROLE.match(w) for w in words) and not all(_ROLE.match(w) for w in words)


def _token(text: str, name_part: bool = False) -> tuple[str, bool, bool]:
    """One comma part of an author field -> (name, contributor, a name in brackets: "Zqmystery (Jan Nowak)");
    the name is "" when nothing is left (life years, a role word). ``name_part``: a role word here is a part of a
    name (``_role_pairs``)."""
    if name_part and _ROLE.match(text.strip(" .")):
        return text.strip(" ."), False, False
    named = any(re.search(r"[^\W\d_]{2,}", b) and not _ROLE_BRACKET.fullmatch(b)
                for b in re.findall(r"\(([^)]*)\)", text))
    text = re.sub(r"\s*\([^)]*\)", " ", text)
    text = re.sub(r"\s*[(\[][^)\]]*$", " ", text)  # "Anna Kowalska (Tra": a bracket the length limit cut
    text = re.sub(r"\b([A-Z]):(?=\s|$)", r"\1.", text)  # "Jan K: Nowak", "Nowak J:" (a file name's ".")
    contributor = bool(_CONTRIBUTOR.match(text))
    text = _LABEL.sub("", _CONTRIBUTOR.sub("", text))
    text = re.sub(r"(?i)^(?:.*?\b)?by\s+(?=\S)", "", text)  # "illustrated by X", "By X"
    text = _ROLE_TAIL.sub("", _WS.sub(" ", text).strip())
    text = re.sub(r"[\s,]*\b\d{3,4}\s*[-–]\s*(?:\d{2,4})?\s*$", "", text)  # "Paula 1973-"
    text = text.strip()
    while True:  # 0.90: "prof. dr hab. Jan Nowak" -> "Jan Nowak"; "Jan Nowak et al", "red. Jan Nowak" -> "Jan Nowak"
        cut = _EDITOR_WORD.sub("", _OTHERS.sub("", _NAME_TITLE.sub("", text))).strip()
        if cut == text or not cut:
            break
        text = cut
    if _OTHERS.fullmatch(" " + text):
        return "", contributor, named
    text = text.strip(" ,;:") if re.search(r"\b(?:[A-Z]|Jr|Sr)\.$", text) else text.strip(" .,;:")
    if not text or _LIFE_YEARS.fullmatch(text) or _ROLE.match(text) or text.casefold() in _EMPTY:
        return "", contributor, named
    return text, contributor, named


def _and_parts(piece: str) -> list[str]:
    """A piece split on "&" and "/" (always) and on " and " / " i " / " und " / " et " when every part is a full name
    or holds a comma ("Jan i Anna" is no list)."""
    out = []
    for part in (p for p in re.split(r"\s*&\s*|\s+/\s*|\s*/\s+", piece) if p.strip(" ,")):
        subs = [s for s in re.split(r"\s+(?:and|i|und|et)\s+", part) if s.strip(" ,")]
        if len(subs) > 1 and all("," in s or len(s.strip(" ,").split()) >= 2 for s in subs):
            out += subs
        else:
            out.append(part)
    return out


def _translator(token: str) -> bool:
    return bool(_TRANSLATOR.search(token) or _TRANSLATOR_TAIL.search(token.strip()))


def _without_translators(piece: str) -> str:
    """A ";" piece without its translators: "" when the piece is one ("Moreland, Ellen Grace (tran_)"); 0.90: only
    the translator's comma part when the others are full names ("Olga Tokarczuk, Jennifer Croft (Translator)" ->
    "Olga Tokarczuk"). A piece that starts with the role ("Translated by X, Y") goes whole."""
    tokens = piece.split(",")
    if not any(_translator(t) for t in tokens):
        return piece
    if _translator(tokens[0]):
        return ""
    kept = [t for t in tokens if not _translator(t) and t.strip()]
    names = [t.strip() for t in kept]
    if names and (all(len(t.split()) >= 2 for t in names) or _pairs(names) is not None):
        return ",".join(kept)
    return ""


def _entry_names(entry: str, typed: bool = False) -> list[tuple[str, bool, bool, bool]]:
    """One stored or read author entry -> [(name, contributor, organisation, written "Family, Given")]. A degree after a
    name ("Jan Nowak, M.D.") is no person: it goes, or stays behind the name when the user ``typed`` it."""
    text = _WS.sub(" ", entry).strip()
    if not text or text.casefold() in _EMPTY:
        return []
    if _COLLECTIVE.match(text):
        return [(text.strip(" ,;"), False, True, False)]
    pieces = [p for p in re.split(r"\s*;\s*", text) if p.strip(" ,")]
    # Anna's Archive cut the list mid-name: "Moreland, Ellen Grace; Hayashi, Kenjirō; Ogawa"
    if len(pieces) >= 2 and _one_word(pieces[-1].strip(" ,")) and all("," in p for p in pieces[:-1]) \
            and not _body(pieces[-1].strip(" ,")):
        pieces = pieces[:-1]
    out: list[tuple[str, bool, bool, bool]] = []
    for piece in pieces:
        piece = _without_translators(piece)
        if not piece:
            continue  # "Ellen Grace Moreland (tran_)": a translator is no author
        for sub in _and_parts(piece):
            tokens: list[tuple[str, bool, bool]] = []
            as_names = _role_pairs(sub.split(","))
            for name, contributor, named in (_token(t, as_names) for t in sub.split(",")):
                if not name:
                    continue
                # behind a whole name or a "Family, Given" pair; after a family name alone it is initials ("Nowak, M.A.")
                degree = bool(tokens) and person_names.is_degree(name) \
                    and (not _one_word(tokens[-1][0]) or len(tokens) % 2 == 0)
                if (_NAME_SUFFIX.match(name) and tokens) or (degree and typed):  # "Jan Nowak, Jr."
                    tokens[-1] = (f"{tokens[-1][0]} {name}", tokens[-1][1], tokens[-1][2])
                    continue
                if degree:
                    continue
                tokens.append((name, contributor, named))
            persons = [t for t in tokens if not _body(t[0])]
            paired = _pairs([t[0] for t in persons]) if len(persons) >= 2 and not any(t[2] for t in persons) else None
            if paired:
                contributor = any(t[1] for t in persons)
                out += [(n, contributor, False, True) for n in paired]
            else:
                out += [(n, c, False, False) for n, c, _ in persons]
            out += [(n, c, True, False) for n, c, _ in tokens if _body(n)]
    return out


def _caps_words(name: str) -> str:
    """"NOWAK JAN" -> "Nowak Jan", "SAPKOWSKI Andrzej" -> "Sapkowski Andrzej": a catalogue's capitals,
    no word order changed. Initials stay: "JQ Zorn", and "JRR Zorn" when another word is not in capitals
    (``authors.glued_initials``); "JAN Zorn" is a name."""
    from .authors import glued_initials

    words = name.split()
    if len(words) < 2:
        return name
    initials = glued_initials(words)
    return " ".join(w.capitalize() if len(w) > 2 and w.isupper() and w.isalpha() and not person_names.is_degree(w)
                    and w not in initials else w for w in words)


def _person_entries(name: str, known: Container[str]) -> list[str]:
    """One person's name as metadata or a file name wrote it -> the clean name(s): its degree gone, capitals made
    normal, two people written as one apart, the given name first (``person_names``)."""
    names = person_names.two_people(_caps_words(person_names.drop_degrees(name)), known)
    return [person_names.given_first(n) for n in names]


def people(names: list[str] | None, *, publisher: str | None = None, hint: str | None = None,
           publishers: set[str] | None = None, typed: bool = False, known: Container[str] = frozenset()) -> list[str]:
    """A book's authors as a list of people, each "Given Family", always the same way, whatever
    wrote them (file name, EPUB/PDF/MOBI metadata, sidecar, AI, ISBN catalogue, the user's Author field, data of
    older builds):

    * split on ";", "&", "/", on " and " / " i " between full names and on ", " between full names;
    * "Family, Given" -> "Given Family"; a list an older build split on its commas ("Kowalska", "Anna", "Nowak",
      "Jan") paired again (``_pairs``; ``hint``: the file name and title confirm a pair of two entries);
    * life years, role words, brackets, translators, trailing ";", empty parts and duplicates (``authors.author_key``)
      go; a contributor ("słowo wstępne: X") goes when an author is named;
    * a company, the book's ``publisher`` or a known publisher (``publishers``: their ``author_key``, only for a name
      that does not read as a person) goes when a person is named; acronyms ("ACME") and collective names
      ("Opracowanie zbiorowe") stay;
    * a catalogue's capitals made normal case; degrees, placeholders ("Unknown author"), computer accounts and addresses
      go; two people written as one are two; the given name first where the words say which it is (``person_names``;
      ``known``: ``author_key`` of the library's authors).
    ``typed``: the user's own field: split, "Family, Given" turned round and cleaned, nobody dropped, no other order
    changed."""
    from .authors import author_key

    entries = [" ".join(n.split()) for n in names or [] if isinstance(n, str)]
    if not typed:  # "Mara Ellwood <mara@example.org>", "<MARA>"
        entries = [_MAIL.sub("", n).strip(" <>") for n in entries]
    entries = [n for n in entries if n]
    # a list an older build split on its commas: plain words (a bracket with words is a role of a real list:
    # "Sun-Zq (Author)", "Qralph Zqsaw (Translator)")
    if len(entries) >= 2 and not any("," in e or ";" in e or re.search(r"\([^)]*[^\W\d_]", e) for e in entries):
        pub = author_key(publisher or "")
        cleaned = [n for n in (_token(e)[0] for e in entries) if n and (typed or not pub or author_key(n) != pub)
                   and (typed or person_names.is_initial(n) or not person_names.no_person(n))]
        paired = _pairs([e for e in cleaned if not _body(e)], _hint_words(hint), listed=True)
        if paired:
            entries = paired + [e for e in cleaned if _body(e)]
    read: list[tuple[str, bool, bool, bool]] = []
    for entry in entries:
        read += _entry_names(entry, typed)
    if typed:
        found = [(n if body else _caps_words(n), c, body) for n, c, body, _ in read]
    else:
        found = [(n, c, body) for name, c, body, ordered in read if not person_names.no_person(name)
                 for n in ([name] if body else [_caps_words(name)] if ordered else _person_entries(name, known))]
        if any(not body and not c for _, c, body in found):
            found = [f for f in found if not f[1]]
        if any(not body for _, _, body in found) and len(found) > 1:
            pub_keys = {k for k in [author_key(publisher or "")] if k}

            def publisher_like(name: str, body: bool) -> bool:
                key = author_key(name)
                return (body and bool(_CORPORATE.search(name))) or key in pub_keys \
                    or (bool(publishers) and key in publishers and not looks_like_name(name))

            found = [f for f in found if not publisher_like(f[0], f[2])] or found
    out: list[str] = []
    seen: set[str] = set()
    for name, _, _ in found:
        name = name[:255]
        key = author_key(name) or name.casefold()
        if name and key not in seen:
            seen.add(key)
            out.append(name)
    return out


def _annas_authors(text: str) -> list[str]:
    """"Tom Avery; Nick Moss; Tom" / "Mori, Hana & Lee, Adam" / "Grant, Paul, Novak, Lisa Marie" /
    "Zieliński, Michał, 1901-1980" / "Mary Lane; illustrated by Aiko Tanaka" -> names, given name first.
    A company next to people ("Sam Holt; Pixel Press") is left out; a last single given name cut by the length
    limit ("...; Mike") goes."""
    if not text or text.strip().casefold() in _EMPTY:
        return []
    names: list[tuple[str, bool]] = []  # (name, company)
    pieces = re.split(r"\s*;\s*", _dots(text.replace("[", " ")))
    # 0.79: Anna's Archive cuts a long list mid-name: "...; Hayashi, Kenjirō; Ogawa,"
    raw = re.split(r"\s*;\s*", text.strip())
    if len(pieces) > 1 and len(raw) == len(pieces) and re.fullmatch(r"[^\s,;]+\s*,", raw[-1].strip()):
        pieces = pieces[:-1]
    for piece in pieces:
        if _TRANSLATOR.search(piece):
            continue  # 0.79: "Ellen Grace Moreland (tran_)": a translator is no author (no translator role)
        piece = re.sub(r"\s*\([^)]*\)", "", piece)  # "(auth_)", "(1956- )", "(Text by)", "(Translated by X)"
        piece = re.sub(r"(?i)^.*?\bby\s+(?=\S)", "", piece)  # "illustrated by X", "By X"
        for sub in re.split(r"\s+(?:&|and|with)\s+", piece, flags=re.I):
            tokens = [t.strip(" .") if not re.search(r"\b[A-Z]\.$", t.strip()) else t.strip()
                      for t in sub.split(",")]
            tokens = [t for t in tokens if t and not re.fullmatch(r"[\d\s?-]+", t) and t.casefold() not in _EMPTY]
            # a role word is a role only next to a full name ("Zq Smith, author") or alone;
            # in "Family, Given" pairs it is a name ("Translator, Zq; Author, Zq": Zq Translator, Zq Author). The
            # real role markers ("(auth_)", "(tran_)", "Translated by") were handled above.
            if not _role_pairs(tokens):
                tokens = [t for t in tokens if not _ROLE.match(t)]
            people = [t for t in tokens if not _CORPORATE.search(t)]
            if not people:
                names += [(", ".join(tokens), True)] if tokens else []
                continue
            if (len(people) % 2 == 0 and all(" " not in t for t in people[::2])) or (  # "Surname, Given[, Surname, Given]"
                    len(people) == 2 and person_names.is_given(people[1])  # "Moreland Tanaka, Ellen"
                    and not person_names.is_given(people[0].split()[0])):
                found = [f"{people[i + 1]} {people[i]}" for i in range(0, len(people), 2)]
            else:  # "William Scott Wilson, Steven Heine"
                found = people
            names += [(n, False) for n in found]
    names = [(_WS.sub(" ", n).strip(" ,;"), c) for n, c in names]
    names = [(n, c) for n, c in names if n and n[0].isupper()]
    if any(not c for _, c in names):
        names = [(n, c) for n, c in names if not c]
    out = [n for n, _ in names]
    if len(out) >= 2 and " " not in out[-1] and person_names.is_given(out[-1]) and all(" " in n for n in out[:-1]):
        out = out[:-1]  # "...; Zane Quill; Mike": a given name cut by the length limit
    return list(dict.fromkeys(out))


def _annas_archive(text: str) -> dict | None:
    """An Anna's Archive name -> {authors, title, year, publisher, isbn, edition}; None for any other shape (an "Author -
    Title" name never has " -- " parts ending in the tag, an md5 or an ISBN)."""
    if " -- " not in text:
        return None
    parts = [p.strip() for p in text.split(" -- ") if p.strip()]
    if len(parts) < 2 or not any(_annas_marker(p) for p in parts[1:]):
        return None
    isbn = next((i for p in parts[1:] if (i := _isbn_part(p))), None)
    while len(parts) > 1 and _annas_marker(parts[-1]):
        parts.pop()
    title = parts[0]
    author_part = parts[1] if len(parts) > 1 else None
    if author_part and re.search(r"(?:^\(?|,\s*)(?:1[4-9]|20)\d\d\)?\s*$", author_part):
        author_part = None  # "Title -- 2004 -- Publisher": no author field
    middle = parts[2 if author_part else 1:]
    year, publisher = None, None
    at = next((i for i in range(len(middle) - 1, -1, -1) if _part_year(middle[i])), None)
    if at is not None:
        year = _part_year(middle[at])
        publisher = next((p for p in map(_publisher, middle[at + 1:]) if p), None)
    elif middle:  # "Third Edition, None -- Pixel Press", "Penguin Random House LLC, [N_p_],"
        publisher = _publisher(middle[-1])
    isbn = isbn or find_isbn(" ".join(parts[1:]))
    # "Second Edition, London, 2020", "2nd ed_, 2019": the edition part starts with it
    editions = (read_edition(chunk.replace("_", ".")) for part in middle for chunk in re.split(r"[,;]", part)[:2])
    edition = next((label for found, label in editions if found), None)
    return {"authors": _annas_authors(author_part or ""), "title": title, "year": year, "publisher": publisher,
            "isbn": isbn, "edition": edition}


_PARTICLES = {"de", "da", "di", "del", "van", "von", "der", "den", "la", "le", "du", "y", "bin", "ibn"}
# 0.56: a cycle in brackets after the title, with a word, "#" or a comma before the volume: "Krew elfów (Wiedźmin #3)",
# "Krew elfów [Wiedźmin, tom 3]", "Dune (Dune Chronicles, Book 1)", "(Wiedźmin, 3)"; never a bare "(2001)"
CYCLE_TAIL = re.compile(r"^(?P<title>.*?\S)\s*[\(\[](?P<series>[^()\[\]]*?[^\s,])\s*(?:,\s*|,?\s*(?:#\s*|vol\.?\s*|tome?\s+|tomo\s+|"
                        r"t\.\s*|book\s+|band\s+|buch\s+|libro\s+|livre\s+|księga\s+|część\s+|cz\.\s*|том\s+|книга\s+))"
                        r"(?P<number>\d{1,3}(?:\.\d)?(?:\s?[-–]\s?\d{1,3})?)\s*[\)\]]$", re.I)


def looks_like_name(text: str) -> bool:
    """"Marek Zalewski", "Zalewski Marek", "J. R. R. Tolkien", "Ursula K. Le Guin": 2-4 words (initials and
    particles allowed), each capitalised, no digits, no comma. "Nowy wIek" or "Cyfrowy umysł 2.0, czyli..." are not."""
    text = text.strip()
    if not text or re.search(r"[\d,;:!?]", text) or len(text) > 60:
        return False
    words = text.split()
    real = [w for w in words if w.lower() not in _PARTICLES]
    if not 2 <= len(words) <= 5 or not 2 <= len(real) <= 4:
        return False
    return all(w[0].isupper() and (len(w) == 1 or w[1:].replace(".", "").replace("-", "").replace("'", "").islower()
                                   or re.fullmatch(r"(?:[A-ZĄĆĘŁŃÓŚŹŻ]\.)+", w)) for w in real)


def _isbn13_check(first12: str) -> str:
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(first12))
    return str((10 - total % 10) % 10)


_ISBN_JOINTS = re.compile(r"[\s\-\u00ad\u2010-\u2015\u2212]")  # spaces, a soft hyphen, hyphens and dashes
_ISBN_VALUE = re.compile(r"(?:(?:URN:)?E?ISBN(?:1[03])?:?)?(97[89][0-9]{10}|[0-9]{9}[0-9X])")


def normalize_isbn(value: str | None) -> str | None:
    """A valid ISBN-13 or ISBN-10 (check digit verified) as the bare digits of its ISBN-13 ("978-1-5461-4378-9" ->
    "9780000000019"; 0.31: an ISBN-10 is stored as its ISBN-13, "0-306-40615-2" -> "9780306406157"); anything else
    -> None. Digits of another script are stored as 0-9."""
    if not value:
        return None
    digits = "".join(str(int(ch)) if ch.isdecimal() else ch for ch in _ISBN_JOINTS.sub("", str(value))).upper()
    m = _ISBN_VALUE.fullmatch(digits)
    if m is None:
        return None
    digits = m.group(1)
    if len(digits) == 13:
        return digits if _isbn13_check(digits[:12]) == digits[12] else None
    total = sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(digits))
    if total % 11:
        return None
    return "978" + digits[:9] + _isbn13_check("978" + digits[:9])


# an ISBN in a name: in brackets ("Title (9780000000019)", "[ISBN 978-1-...]") or at the end ("Title - 0306406152")
_ISBN_CANDIDATE = r"(?:ISBN(?:-1[03])?[:\s]*)?(?P<isbn>\d[\d-]{8,15}[\dXx])"
_ISBN_BRACKETED = re.compile(r"\s*[\(\[]\s*" + _ISBN_CANDIDATE + r"\s*[\)\]]", re.IGNORECASE)
_ISBN_TRAILING = re.compile(r"(?:\s+-\s+|\s+|_)" + _ISBN_CANDIDATE + r"\s*$", re.IGNORECASE)
_ISBN_LEADING = re.compile(_ISBN_CANDIDATE + r"(?=[\s_]|$)", re.IGNORECASE)


def strip_isbn(text: str, trailing: bool = True) -> tuple[str, str | None]:
    """Takes a valid ISBN (checksum verified) out of a title or file name: "Robo Pals - Stats (9780000000019)
    (2024)" -> ("Robo Pals - Stats (2024)", "9780000000019"). A number that is not a valid ISBN stays (a year, an
    issue number, "(12345678)"). ``trailing=False``: only an ISBN in brackets. Returns the cleaned text and the
    first ISBN found."""
    found: str | None = None

    def take(m: re.Match) -> str:
        nonlocal found
        isbn = normalize_isbn(m.group("isbn"))
        if isbn is None:
            return m.group(0)
        found = found or isbn
        return " "

    cleaned = _ISBN_BRACKETED.sub(take, text)
    if trailing:
        cleaned = _ISBN_TRAILING.sub(take, cleaned)
    if found is None:
        return text, None
    return _WS.sub(" ", cleaned).strip(" -_,"), found


def find_isbn(text: str) -> str | None:
    """The first valid ISBN anywhere in a name (Anna's Archive names list it among other fields)."""
    for m in re.finditer(r"(?<![\dX])(?:97[89][\d-]{10,14}|\d[\d-]{8,11}[\dXx])(?![\dX])", text, re.IGNORECASE):
        if (isbn := normalize_isbn(m.group(0))) is not None:
            return isbn
    return None


def _leading_isbn(text: str) -> tuple[str, str | None]:
    """"9780306406157 - Quiet Rooms" -> ("Quiet Rooms", ISBN); a name that is only an ISBN stays its own title."""
    m = _ISBN_LEADING.match(text)
    isbn = normalize_isbn(m.group("isbn")) if m else None
    return (text[m.end():].strip(" -_,") or text, isbn) if isbn else (text, None)


def _dots_to_spaces(stem: str) -> str | None:
    """A release name with its spaces back and its tail off ("Mara.Ellwood.-.Quiet.Rooms.2019.EPUB" -> "Mara Ellwood -
    Quiet Rooms"); None when the dots of a name are no spaces."""
    if " " in stem or stem.count(".") < (4 if re.search(r"\d\.\d", stem) else 3):
        return None
    text = stem.replace(".-.", " - ")
    text = re.sub(r"(?<=[^\W\d_]{2})\.(?=\S)|(?<=\d)\.(?=[^\W\d_])|(?<=[#+])\.(?=\w)", " ", text)
    text = re.sub(r"(?<=\b[^\W\d_])\.(?=[^\W\d_]{2})", ". ", text)
    if " " not in text:
        return None
    return re.sub(r"(?<=\w)\s+(?:19|20)\d\d$", "", _RELEASE_TAIL.sub("", text))


def parse_book_filename(stem: str, known_authors: Container[str] | None = None, *,
                        seen: "Seen | None" = None) -> dict:
    """What a book's file name says (0.29, "by name and AI"): {author, authors, title, series, number, year, isbn,
    publisher}, None (authors: []) when the name does not say; "author" is the first of "authors". "unsure": True when only
    the shape of the name says who the author is, "volume": a volume number without a cycle ("02 - Title"). Which side of
    "A - B" is the author, "Author - Series NN - Title" and the like: ``book_readings``, with what else is known about
    the book (``seen``; ``known_authors``: only the ``authors.author_key`` of the library's authors).

    Also read: names from Anna's Archive (every author, the publisher, the year of the edition part and the ISBN, also
    from names cut by the length limit), tags such as "[KSIĄŻKA]", copy marks, release names with dots for spaces and
    UTF-8 shown as Windows-1250. A title cut short by the file name ("granica n") is kept as written: the AI may complete
    it. An ISBN in the name ("Title (9780000000019)", "9780000000019 - Title") is taken out of the title and returned as
    "isbn" (check digit verified). A shop slug ("historia-sztuki-dla-kazdego-anna-zielinska-ebookpoint") is read by
    ``slug_reading`` ("slug": True, "edition"), its last words as authors when they are known."""
    from .book_readings import Seen, read_text

    seen = seen or Seen(known=known_authors or frozenset())
    stem = clean_text(stem)
    if (slug := read_slug(stem)) is not None:
        return slug_reading(slug, seen)
    whole, stem = stem, _TAG.sub(" ", stem).strip()
    out = {"author": None, "authors": [], "title": stem, "series": None, "number": None, "year": None,
           "isbn": None, "publisher": None}
    if (annas := _annas_archive(stem)) is not None:  # its fields read apart ("_" means "." in an author's name)
        title = re.sub(r"(?<!\d)(\d)_(\d)(?!\d)", r"\1.\2", annas["title"])  # "2_0" -> "2.0"
        title = re.sub(r"\b(Mt|St|Dr|Mr|Mrs|Ms|Jr|Sr|Vol|No|vs)_", r"\1.", title)  # "Mt_ Fuji" -> "Mt. Fuji"
        title = re.sub(r"\s*[\(\[][^\)\]]*$", "", re.sub(r"(?<=\w)\s?_(?:\s+|$)", ": ", title))
        title = re.sub(r"\s+;\s+|(?<=\w);\s+", ": ", title)  # newer names write ":" as ";"
        slash = " " if title.count("_") >= 3 else "/"  # "SNES_Super Famicom" vs "surname_name_title_2013"
        title = _WS.sub(" ", re.sub(r"(?<=\w)_(?=\w)", slash, title).replace("_", " ")).strip(" :,") or annas["title"]
        out["title"], isbn = strip_isbn(title)
        out["authors"], out["year"], out["publisher"] = annas["authors"], annas["year"], annas["publisher"]
        out["author"] = out["authors"][0] if out["authors"] else None
        out["isbn"] = annas["isbn"] or isbn
        return {**out, "edition": annas["edition"]} if annas["edition"] else out
    dotted = _dots_to_spaces(stem)
    stem = _COPY_MARK.sub("", dotted or stem).strip() or stem
    stem = re.sub(r"(?<=\w)\s?_\s(?=\S)", ": ", stem)  # "_" written for ":" ("Jan Kowalski _ portret")
    stem, out["isbn"] = strip_isbn(stem)
    if out["isbn"] is None:
        stem, out["isbn"] = _leading_isbn(stem)
    out["year"] = _year(whole)
    text = re.sub(r"[\(\[]\s*(1[5-9]\d\d|2[01]\d\d)\s*[\)\]]", " ", stem)
    text = _WS.sub(" ", text.replace("_", " ")).strip(" -")
    read = read_text(text or stem, seen, tagged=bool(_SITE_TAG.search(whole)), dotted=dotted is not None)
    out["title"], out["series"], out["number"] = read["title"] or text or stem, read["series"], read["number"]
    out["authors"] = [person_names.given_first(_caps_words(n)) for n in read["authors"]]
    out["author"] = out["authors"][0] if out["authors"] else None
    out.update({key: read[key] for key in ("unsure", "volume", "bare") if read[key]})
    return _cycle_in_title(out)


# --- shop slugs (book names from such files were read poorly) --------------------------------------------
# Polish e-book shops name their files after the book page's URL: "historia-sztuki-dla-kazdego-anna-zielinska-
# ebookpoint", "niemiecki_slownictwo_w_praktyce-lingo", "...-wydanie-2-piotr-zawadzki-ebookpoint (1)": no Polish
# letters, no capitals, no punctuation, the author(s) at the end, then the shop. What such a name says is the weakest
# source of a title: the book's own metadata, a sibling format, the ISBN catalogue and the AI all come first
# (services/book_titles.py); ``read_slug`` + ``_slug_reading`` are the deterministic fallback.


def shop_suffixes() -> frozenset[str]:
    """The shops' words at the end of such names: ``app/data/shop_suffixes.json`` + the install's
    ``extra_shop_suffixes`` (services/data_lists.py)."""
    from .data_lists import merged_set

    return merged_set("shop_suffixes")


# the type and creator of a Palm database that holds a book: Mobipocket, PalmDOC, eReader, zTXT, iSilo, Plucker, TealDoc,
# TomeRaider, WordSmith
_PALM_BOOKS = frozenset({b"BOOKMOBI", b"TEXtREAd", b"PNRdPPrs", b"PNPdPPrs", b"zTXTGPlm", b"ToGoToGo", b"SDocSilX",
                         b"DataPlkr", b"TEXtTlDc", b"ToRaTRPW", b"BDOCWrdS"})


@lru_cache(maxsize=4096)
def _palm_header(path: str, _size: int, _mtime: int) -> bool:
    iostats.record("file_read", read=68)
    with open(path, "rb") as handle:
        return handle.read(68)[60:68] in _PALM_BOOKS


def palm_book(path: Path) -> bool:
    """A ``.pdb`` file that is a Palm e-book, by the 8 bytes that say so in its header, and not a program's debug symbols
    (the same file type). Read once per file version while the app runs; True when it cannot be read (unknown is not
    "no")."""
    try:
        st = path.stat()
        return _palm_header(str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return True


_SLUG = re.compile(r"^(?P<body>[a-z0-9]+(?:[-_][a-z0-9]+)+)(?:\s*\((?P<copy>\d{1,3})\))?$")
# the same with the shop's address before or after it: "quiet-rooms-mara-ellwood-Shop.pl", "Shop.pl-quiet-rooms"
_SHOP_ADDRESS = r"[A-Za-z][A-Za-z0-9]{2,30}\.(?:pl|com|net|org|eu|de|at|ch|fr|es|it|pt|cz|sk|ru|ua|nl|be|se|no|dk|fi|co\.uk)"
_ADDRESS_SLUG = re.compile(rf"^(?:(?P<shop1>{_SHOP_ADDRESS})-)?(?P<body>[a-z0-9]+(?:[-_][a-z0-9]+)+?)(?:-(?P<shop2>{_SHOP_ADDRESS}))?"
                           r"(?:\s*\((?P<copy>\d{1,3})\))?$")
_EDITION_WORD = re.compile(r"^(?:\d{1,2}|[ivx]{1,5}|rozszerzone|poprawione|uzupelnione|zaktualizowane|"
                           r"kolekcjonerskie|specjalne|jubileuszowe)$")
_SMALL = {"i", "a", "w", "z", "o", "u", "na", "do", "od", "po", "za", "ze", "we", "dla", "czy", "jak", "the", "of",
          "and", "to", "in", "on", "for", "tom", "cz", "wydanie"}
# a book title's tail that is no part of the title: Helion's metadata ends titles with ". eBook. ePub" / ". eBook. Pdf"
# only after a separator (". eBook", ", eBook", " - ebook, mobi") or followed by a format word
# ("Title eBook. ePub"): "Zarób na eBook" and "Jak wydać własny e-book" are titles
_EBOOK_FORMAT = r"[\s.,;:–-]+(?:e-?pub|pdf|mobi|azw3?)"
_EBOOK_TAIL = re.compile(r"(?:\s*[.,;:]\s*|\s+[–-]\s*)e-?book(?:" + _EBOOK_FORMAT + r")?[\s.]*$"
                         r"|\s+e-?book" + _EBOOK_FORMAT + r"[\s.]*$", re.I)
# an edition as titles, file names and catalogues write it, a whole text
_EDITION = re.compile(
    # "Wydanie II", "Wydanie.VI", "wyd. 2", "Wydanie II rozszerzone i uzupełnione", "Wydanie poprawione"
    r"(?P<pl>(?:wydanie|wyd\.?)[\s.]*(?P<pl_no>[ivxlc]{1,6}(?![^\W\d_])|\d{1,2}(?!\d))?"
    r"(?P<pl_more>(?:[\s.,]*(?<![^\W\d_])(?:i|rozszerzone|poprawione|uzupe[łl]nione|zaktualizowane|"
    r"zmienione|kolekcjonerskie|specjalne|jubileuszowe)(?![^\W\d_]))*))"
    r"|(?P<pl_name>edycja\s+polska)"
    # "2nd ed.", "Second Edition", "3rd revised edition", "Revised Edition"
    r"|(?:(?P<en_no>\d{1,2})(?:st|nd|rd|th)|(?P<en_word>first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth))?"
    r"\s*(?P<en_more>(?:(?:revised|updated|expanded|enlarged|extended|international|and|&)\s+)*)(?P<en>edition|edn?\.?)"
    # "2. Auflage", "2., überarbeitete Auflage", "2e édition", "3ª edición", "2-е издание"
    r"|(?P<no>\d{1,2})(?:\.|re|e|ère|ème|[ªaº]\.?|-?[её]|-?ое)?,?\s*(?:(?:überarbeitete|erweiterte|aktualisierte|korrigierte|und)\s+)*"
    r"(?P<word>auflage|aufl\.?|édition|edición|edizione|edição|vydání|uitgave|druk|издание|изд\.?)", re.I)
_EDITION_TAIL = re.compile(r"[\s.,;:–\-(\[]+(?P<ed>" + re.sub(r"\?P<\w+>", "", _EDITION.pattern) + r")[\s.)\]]*$", re.I)
_TAIL_MAX = 120  # how much of a title's end is searched for such a tail: long separators cost no time
_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")


def read_edition(text: str) -> tuple[bool, str | None]:
    """(is an edition, its label): "wyd. ii" -> "Wydanie II", "Second Edition" and "2nd ed." -> "2nd Edition", "2. Auflage"
    as written. A first edition is one, but says nothing: no label (only a Polish shop's "Wydanie 1" is kept)."""
    m = _EDITION.fullmatch(" ".join(text.split()).strip(" .,;:"))
    if m is None:
        return False, None
    if m.group("pl_name"):
        return True, "Edycja polska"
    if m.group("pl"):
        number, more = m.group("pl_no") or "", " ".join(re.findall(r"[^\W\d_]+", m.group("pl_more") or "")).lower()
        label = " ".join(x for x in ("Wydanie", number.upper(), more) if x)
        return (True, label) if number or len(more) > 1 else (False, None)
    if m.group("en"):
        word = (m.group("en_word") or "").casefold()
        number = int(m.group("en_no") or (_ORDINALS.index(word) + 1 if word else 0))
        more = " ".join(m.group("en_more").split()).title()
        if not number and not more:
            return False, None  # "Edition" alone
        nth = f"{number}{'th' if 10 < number < 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')}" if number else ""
        return True, " ".join(x for x in (nth if number != 1 or more else "", more, "Edition") if x) \
            if number != 1 or more else None
    return True, None if int(m.group("no")) == 1 else m.group(0)


def read_slug(stem: str) -> dict | None:
    """A shop slug -> {"words", "shop", "copy"}; None for any other name. A name ending in a known shop
    (``shop_suffixes``) or with a shop's address on one end ("...-Shop.pl") is one; without a shop it needs three or more
    hyphen-separated parts ("opowiastki-z-dalekich-stron"), so "title_2" or "abc-1" are not."""
    stem = (stem or "").strip()
    m = _SLUG.match(stem)
    address = None
    if not m and (m := _ADDRESS_SLUG.match(stem)) and (address := m.group("shop1") or m.group("shop2")) is None:
        return None
    if not m:
        return None
    tokens = m.group("body").split("-")
    if address:
        shop = address.split(".")[0].lower()
        tokens = [t for t in tokens if t != "ebook"]
    else:
        shop = tokens.pop() if len(tokens) > 1 and tokens[-1] in shop_suffixes() else None
    words = [w for t in tokens for w in t.split("_") if w]
    if (shop is None and (len(tokens) < 3 or len(words) < 3)) or not any(len(w) >= 3 and w.isalpha() for w in words):
        return None
    return {"words": words, "shop": shop, "copy": int(m.group("copy")) if m.group("copy") else None}


def _person(words: list[str]) -> str:
    return " ".join(w.upper() + "." if len(w) == 1 else w.capitalize() for w in words)


def _trailing_authors(words: list[str], known: Container[str]) -> tuple[list[str], list[str]]:
    """Authors at the end of a slug's words -> (rest, authors in name order). A span of 2-4 words is an author when its
    ``authors.author_key`` is in ``known`` (the library's authors, the book's own metadata), or when it reads "given
    surname" / "given initial surname" with a listed given name (``person_names``). Two words of the title always stay."""
    from .authors import author_key

    authors: list[str] = []
    end = len(words)
    while end >= 4:
        size = next((n for n in (4, 3, 2) if end - n >= 2 and author_key(" ".join(words[end - n:end])) in known), 0)
        if not size:
            last = words[end - 1]
            if last in _SMALL or not last.isalpha() or len(last) < 2:
                break
            if person_names.is_given(words[end - 2], strict=True) and words[end - 2] not in _SMALL:
                size = 2
                if end >= 6 and _given_name(words[end - 3]) and not _given_name(words[end - 4]):
                    size = 3  # "... Jan Adam Nowak", not "... Jan Adam, Piotr Nowak"
            elif end >= 5 and len(words[end - 2]) == 1 and words[end - 2].isalpha() \
                    and person_names.is_given(words[end - 3], strict=True):
                size = 3
        if not size:
            break
        authors.insert(0, _person(words[end - size:end]))
        end -= size
    return words[:end], authors


def _given_name(word: str) -> bool:
    return person_names.is_given(word, strict=True) and not person_names.is_family_too(word) and word not in _SMALL


def _sentence(words: list[str]) -> str:
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def slug_reading(slug: dict, known: Container[str] = frozenset()) -> dict:
    """The deterministic reading of a slug (``read_slug``): the edition ("wydanie-2", "wydanie-ii", "edycja-polska")
    and a volume ("tom-2") taken out, trailing authors cut off (``_trailing_authors``), hyphens to spaces, the first
    letter a capital. No Polish letters come back: metadata, a sibling, the catalogue or the AI must do better."""
    from .authors import author_key

    words = list(slug["words"])
    edition = None
    for i, w in enumerate(words[:-1]):
        if (w == "wydanie" and _EDITION_WORD.match(words[i + 1])) or (w == "edycja" and words[i + 1] == "polska"):
            edition, words = read_edition(" ".join(words[i:i + 2]))[1], words[:i] + words[i + 2:]
            break
    words, authors = _trailing_authors(words, known)
    out = {"author": authors[0] if authors else None, "authors": authors, "title": _sentence(words), "series": None,
           "number": None, "year": None, "isbn": None, "publisher": None, "edition": edition, "slug": True}
    if any(author_key(a) not in known for a in authors):
        out["unsure"] = True  # a listed given name says where the author begins, not whether another stands before it
    if "tom" in words[1:]:
        at = words.index("tom", 1)
        if at + 1 < len(words) and words[at + 1].isdecimal():
            out["series"], out["number"] = _sentence(words[:at]), _index(words[at + 1])
            out["title"] = _sentence(words[at + 2:]) if words[at + 2:] else f"{out['series']} {out['number']}"
    return out


def clean_book_title(title: str | None) -> tuple[str | None, str | None]:
    """A book title from metadata, the AI or a catalogue -> (title, edition): Helion's ". eBook. ePub" / ". eBook. Pdf"
    / ". eBook" tail goes, a trailing "Wydanie II" / "2nd Edition" / "2. Auflage" becomes the edition (``read_edition``).
    Books only: in a comic's name "eBook" is a release tag the comic parsers handle. A title that would be empty stays."""
    if not title:
        return title, None
    text = title.strip()
    m = _EBOOK_TAIL.search(text, max(0, len(text) - _TAIL_MAX))
    text = (text[:m.start()] if m else text).strip(" .,;:-–") or text
    edition = None
    m = _EDITION_TAIL.search(text, max(0, len(text) - _TAIL_MAX))
    rest = text[:m.start()].strip(" .,;:-–([") if m else ""
    if rest and rest.casefold() not in ("the", "a", "an"):
        found, edition = read_edition(m.group("ed"))
        text = rest if found else text
    return text, edition


def slug_like(name: str | None, stem: str) -> bool:
    """``name`` (a stored title or series) is only the file's shop slug: the slug itself, or its words with spaces
    (all of them, or the first two or more: "98 dni rowerem przez gory i doliny wydanie 2"), plain ASCII
    without punctuation and without a capital after the first letter. A real title ("Made in Japan", "Angielski.
    Superkurs") is not."""
    slug = read_slug(fix_mojibake(stem or ""))
    if not slug or not name:
        return False
    text = name.strip()
    if text.casefold() == stem.strip().casefold():
        return True
    if re.search(r"[^a-zA-Z0-9\s_-]", text) or any(ch.isupper() for ch in text[1:]):
        return False
    words = [w for w in re.split(r"[\s_-]+", text.casefold()) if w]
    full = slug["words"] + (slug["shop"].split("_") if slug["shop"] else [])
    # at least as long as the file name's own reading: a real title without Polish letters that is only the start of
    # the slug ("Sztuka pieknego pisania" of "sztuka-pieknego-pisania-czyli-o-...") stays a real title
    least = max(2, len(slug_reading(slug)["title"].split()))
    return len(words) >= least and words == full[:len(words)]


def junk_meta_title(title: str | None, stem: str) -> bool:
    """A title in a slug-named file's metadata that is no real title: the slug again, or all lower case ("ciagi",
    "geometria analityczna": a working title of the PDF)."""
    if not title or not read_slug(fix_mojibake(stem or "")):
        return False
    return slug_like(title, stem) or bool(re.fullmatch(r"[a-z0-9 ]*[a-z][a-z0-9 ]*", title.strip()))


# --- cycles in a title (the series name of a book in a cycle is often left empty) ------------------------
# "<Cycle> tom|t.|część|# N <Title>", "<Title> (t.N)" and a leading zero ("<Cycle> 02 - <Title>", "<Cycle> 02 <Title>") say
# it alone (``strong``); "<Cycle> N. <Title>", "<Cycle> N - <Title>", "<Cycle> II <Title>", a slug's "<cycle> N <title>" and
# "<Cycle> N" / "<Cycle> III" only together with another book of the same cycle (services/book_titles.py ``cycles``):
# "Python 3. Podstawy" or "Windows 10 - Guide" are no cycles.
_VOL_MARK = r"(?:tom[eo]?|t\.|część|czesc|cz\.|#|vol\.?|volume|księga|ksiega|том|т\.|книга)"
# "Book N" is a volume mark only after a separator ("Xanth. Book 2") or in brackets ("(Book 2)"):
# "The Jungle Book 2" and "The Little Book 2 of Calm" are titles
_BOOK_MARK = r"(?:\s*[.,:;]\s*|\s+-\s+)(?:book|buch|band|bd\.?|libro|livre)"
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
_STRONG_MID = re.compile(r"^(?P<series>.*?\w.*?)(?:[\s.,:;-]+(?<!\w)" + _VOL_MARK + "|" + _BOOK_MARK + r")"
                         r"\s*(?P<n>\d{1,3}|[ivxlc]{1,6})(?![\w])\.?[\s.,:;-]+(?P<title>\w.*)$", re.I)
_STRONG_TAIL = re.compile(r"^(?P<title>.*?\w.*?)\s*[\(\[]\s*(?:" + _VOL_MARK + r"|book)\s*(?P<n>\d{1,3}|[ivxlc]{1,6})"
                          r"\s*[\)\]]$", re.I)
_MARK_END = re.compile(r"^(?P<series>.*?\w.*?)(?:(?:\s*[.,:;]\s*|\s+-\s+|\s+)(?<!\w)" + _VOL_MARK + "|" + _BOOK_MARK
                       + r")\s*(?P<n>\d{1,3}|[ivxlc]{1,6})\.?$", re.I)
# a volume at the end of one part of a file name ("Valdor 02", "Valdor, Band 2", "Valdor T02", "Valdor#2"); ``soft``: a word
# that a title may hold too ("The Jungle Book 2") unless a separator stands before it
PART_CYCLE = re.compile(r"(?:(?P<sep>[\s.,:;(\[-]+)(?:(?P<mark>" + _VOL_MARK + r"|t(?=\d))|(?P<soft>book|buch|band|bd\.?|libro|livre))"
                        r"\s*|(?P<hash>\s*#\s*)|\s+|(?<=[^\W\d])\.(?=0\d$))(?P<n>\d{1,3}(?:[.,]\d)?(?:\s?[-–]\s?\d{1,3})?|[ivxlc]{1,6})$", re.I)
# the text a cycle is looked for in is capped (an EPUB title can be megabytes; the patterns above
# backtrack quadratically): the database keeps 512 characters of a title anyway
CYCLE_TEXT_MAX = 512
_WEAK_DOT = re.compile(r"^(?P<series>[^\d.:;]*[^\W\d][^\d.:;]*?)\s+(?P<n>\d{1,2})\.\s+(?P<title>\w.*)$")
_PADDED = re.compile(r"^(?P<series>[^\d]*[^\W\d][^\d]*?)(?:\s+|(?<=[^\W\d])\.)(?P<n>0\d)(?![\d.,]\d|\d)[\s.,:;–-]+(?P<title>\w.*)$")
_WEAK_DASH = re.compile(r"^(?P<series>[^\d]*[^\W\d][^\d]*?)\s+(?P<n>\d{1,2})(?:\s+[-–]|\s*:)\s+(?P<title>\w.*)$")
_WEAK_ROMAN = re.compile(r"^(?P<series>[^\d]*[^\W\d]{3}[^\d]*?)\s+(?P<n>[IVX]{1,5})[.:]?\s+(?:[-–]\s+)?(?P<title>[^\W\d_].*)$")
_JOINING = re.compile(r"(?:and|i|und|et|y|e|a|и|en)\s")  # "<Cycle> 02 and the <Rest>": the cycle's name opens the title
_NUMBERED = frozenset(("war", "wojna", "wojny", "krieg", "guerre", "guerra"))  # "World War II", like "Henry IV", is no volume
_WEAK_TAIL = re.compile(r"^(?P<series>[^\d]*[^\W\d][^\d]*?)\s+(?P<n>\d{1,2}|[IVX]{1,5})$")
_TITLE_SPLIT = re.compile(r"\s*(?:\.|:|\s-)\s+")


def roman_or_int(text: str) -> int | None:
    text = text.strip().lower()
    if text.isdecimal():
        return int(text)
    if not re.fullmatch(r"[ivxlc]+", text):
        return None
    total, prev = 0, 0
    for ch in reversed(text):
        value = _ROMAN_VALUES[ch]
        total, prev = (total - value, prev) if value < prev else (total + value, value)
    return total if 0 < total < 400 else None


def fold_chars(text: str) -> str:
    """Folds letter by letter, keeping the length ("Złoty" -> "zloty"): a prefix found in the folded text is the same
    prefix of the original."""
    out = []
    for ch in text:
        low = ch.lower()
        base = {"ł": "l", "ø": "o", "đ": "d"}.get(low) or unicodedata.normalize("NFKD", low)[:1] or low
        out.append(base if len(base) == 1 else low)
    return "".join(out)


def fold_words(text: str) -> str:
    """The words of a title or cycle name, folded, one space between them: "Dziady, cz. III" == "dziady cz iii"."""
    return re.sub(r"[\W_]+", " ", fold_chars(text)).strip()


def _plain(text: str) -> str:
    return _WS.sub(" ", text.replace("_", " ")).strip(" .,;:-")


def cycle_pattern(text: str | None) -> dict | None:
    """A cycle in a book title or file stem -> {"series", "number", "title", "strong"} (``title`` None: the volume has
    no title of its own); None when the text shows none. Underscores count as spaces ("Mlody_samuraj__Tom_1__Droga")."""
    if not text:
        return None
    plain = _plain(text[:CYCLE_TEXT_MAX])
    if (m := _MARK_END.match(plain)) and (n := roman_or_int(m.group("n"))):  # "Baśnie leśne. Tom 2"
        return {"series": m.group("series").strip(" .,;:-"), "number": str(n), "title": None, "strong": True}
    if (m := _STRONG_MID.match(plain)) and (n := roman_or_int(m.group("n"))):
        return {"series": m.group("series").strip(" .,;:-"), "number": str(n), "title": m.group("title").strip(" .,;:-"),
                "strong": True}
    if (m := _STRONG_TAIL.match(plain)) and (n := roman_or_int(m.group("n"))):
        parts = _TITLE_SPLIT.split(m.group("title").strip(), maxsplit=1)
        if len(parts) == 2 and parts[0] and parts[1] and not re.search(r"(?<!\w)" + _VOL_MARK + "$", parts[0], re.I):
            return {"series": parts[0], "number": str(n), "title": parts[1], "strong": True}
        return {"series": None, "number": str(n), "title": m.group("title").strip(), "strong": True}
    from .book_titles import distinctive_cycle

    if (m := _PADDED.match(plain)) and re.search(r"[^\W\d_]{2}", m.group("title")) and distinctive_cycle(m.group("series")):
        series, title = m.group("series").strip(" .,;:-–"), m.group("title").strip(" .,;:-")
        return {"series": series, "number": str(int(m.group("n"))), "strong": True,
                "title": f"{series} {title}" if _JOINING.match(title) else title}
    if (m := _WEAK_DOT.match(plain) or _WEAK_DASH.match(plain)) and distinctive_cycle(m.group("series")):
        return {"series": m.group("series").strip(" .,;:-"), "number": str(int(m.group("n"))),
                "title": m.group("title").strip(" .,;:-"), "strong": False}
    if (m := _WEAK_TAIL.match(plain)) and (n := roman_or_int(m.group("n"))) \
            and not re.search(r"(?<!\w)" + _VOL_MARK + r"$", m.group("series"), re.I):  # "... Opowieści Tom 1": AI
        return {"series": m.group("series").strip(" .,;:-"), "number": str(n), "title": None, "strong": False}
    if (m := _WEAK_ROMAN.match(plain)) and (n := roman_or_int(m.group("n"))) and distinctive_cycle(m.group("series")) \
            and not (person_names.is_given(last := m.group("series").split()[-1]) or last.casefold() in _NUMBERED):
        return {"series": m.group("series").strip(" .,;:-"), "number": str(n), "title": m.group("title").strip(" .,;:-"),
                "strong": False}
    return None


def slug_cycle(stem: str) -> dict | None:
    """A shop slug's "<cycle> N <title>" ("zamczysko-7-smok-na-wiezy-zorn-adam-ebookpoint"): weak; its "tom-N" is
    read by ``slug_reading`` (strong)."""
    slug = read_slug(fix_mojibake((stem or "")[:CYCLE_TEXT_MAX]))
    if slug is None:
        return None
    named = slug_reading(slug)
    if named["series"]:
        return {"series": named["series"], "number": named["number"], "title": named["title"], "strong": True}
    words = named["title"].split()
    at = next((i for i, w in enumerate(words) if i and w.isdecimal() and len(w) <= 2), None)
    if at is None or at + 1 >= len(words):
        return None
    return {"series": " ".join(words[:at]), "number": str(int(words[at])), "title": _sentence(words[at + 1:]),
            "strong": False}


def spelled_like(name: str, text: str | None) -> tuple[str, str | None] | None:
    """When ``text`` starts with ``name`` (folded: "Zloty smok" in "Złoty smok. Droga miecza"): (the prefix as
    ``text`` writes it, the rest after a separator or None); else None."""
    if not text or not name:
        return None
    folded, want = fold_chars(_plain(text)), fold_chars(_plain(name))
    plain = _plain(text)
    if not folded.startswith(want) or (len(folded) > len(want) and folded[len(want)].isalnum()):
        return None
    rest = plain[len(want):].strip(" .,;:-")
    return plain[:len(want)], (rest or None)


def _cycle_in_title(out: dict) -> dict:
    """0.56: "Title (Cycle #3)" -> title "Title", series "Cycle", number "3" (when the name gave no cycle yet)."""
    if out.get("author") and not out.get("authors"):
        out["authors"] = [out["author"]]
    if out.get("series") or not out.get("title"):
        return out
    m = CYCLE_TAIL.match(out["title"])
    if m:
        out["title"], out["series"] = m.group("title").strip(" -"), m.group("series").strip(" -,")
        out["number"] = _index(re.sub(r"\s", "", m.group("number")).replace("–", "-"))
    return out


def parse_book_name(stem: str) -> tuple[str | None, str, int | None]:
    """"Author - Title (2001)" -> (author, title, year); plain stems give (None, stem, year). The whole reading:
    ``parse_book_filename``."""
    parsed = parse_book_filename(stem)
    return parsed["author"], parsed["title"], parsed["year"]


# --- EPUB -------------------------------------------------------------------------------------

def read_epub(path: Path) -> BookInfo:
    info = BookInfo(source="epub")
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise BookError(f"Cannot open EPUB: {exc}") from exc
    with zf:
        names = set(zf.namelist())
        try:
            container = book_xml.parse(zip_read_capped(zf, "META-INF/container.xml"))  # 0.74: size first
        except (KeyError, ET.ParseError, ArchiveError) as exc:
            raise BookError(f"EPUB without a readable container.xml: {exc}") from exc
        rootfile = container.find(".//c:rootfile", _NS)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        if not opf_path or opf_path not in names:
            raise BookError("EPUB without a package document (OPF)")
        try:
            opf = book_xml.parse(zip_read_capped(zf, opf_path))
        except (ET.ParseError, ArchiveError) as exc:
            raise BookError(f"EPUB package document is broken: {exc}") from exc
        base = PurePosixPath(opf_path).parent
        meta = opf.find("{*}metadata")
        manifest = {item.get("id"): item for item in opf.findall("opf:manifest/opf:item", _NS)}

        def href(item) -> str | None:
            h = item.get("href") if item is not None else None
            if not h:
                return None
            full = str(base / h) if str(base) != "." else h
            full = str(PurePosixPath(full))
            if full in names:
                return full
            # some packages URL-encode the href
            from urllib.parse import unquote

            return unquote(full) if unquote(full) in names else None

        if meta is not None:
            _epub_metadata(meta, info)
        # spine: the content documents in reading order
        for ref in opf.findall("opf:spine/opf:itemref", _NS):
            h = href(manifest.get(ref.get("idref")))
            if h:
                info.spine.append(h)
        info.page_count = len(info.spine)
        from . import book_pages, isbn_pages

        sample: list[str] = []
        imprint: list[str] = []
        info.text_chars = book_pages.epub_chars(zf, info.spine, sample, imprint)  # the estimated pages: in this open
        from .language import from_book_text

        info.text_language = from_book_text(" ".join(sample))  # 0.79: checks the declared language(s)
        info.printed = isbn_pages.own(imprint)
        # cover: <meta name="cover">, EPUB 3 properties="cover-image", or an item that calls itself a cover
        cover_item = None
        if meta is not None:
            for m in meta.findall("opf:meta", _NS):
                if (m.get("name") or "").lower() == "cover" and m.get("content") in manifest:
                    cover_item = manifest[m.get("content")]
                    break
        if cover_item is None:
            cover_item = next((i for i in manifest.values() if "cover-image" in (i.get("properties") or "").split()), None)
        if cover_item is None:
            cover_item = next((i for i in manifest.values()
                               if (i.get("media-type") or "").startswith("image/")
                               and "cover" in (i.get("id", "") + i.get("href", "")).lower()), None)
        info.cover = _epub_cover(zf, cover_item, href, names, base)
    return info


def _flat_metadata(meta) -> None:
    """Old packages (OEB 1) wrap the fields in ``<dc-metadata>`` / ``<x-metadata>``, write "dc:Title" and use another
    version of the namespace: brought to the shape of today's, in place."""
    for wrapper in [e for e in meta if isinstance(e.tag, str) and e.tag.rpartition("}")[2].lower() in ("dc-metadata", "x-metadata")]:
        meta.extend(list(wrapper))
        meta.remove(wrapper)
    for e in meta:
        space, _, name = e.tag.rpartition("}") if isinstance(e.tag, str) else ("", "", "")
        if space.startswith("{http://purl.org/dc/elements/") or space.lower() == "{http://purl.org/metadata/dublin_core":
            e.tag = f"{{{_NS['dc']}}}{name.lower()}"
        elif name.lower() == "meta":
            e.tag = f"{{{_NS['opf']}}}meta"


def _filed_name(name: str, filed: str | None) -> str:
    """A creator with the given name first, when ``file-as`` ("Ellwood, Mara") holds the same words and so says which is the
    family name ("Ellwood Mara" -> "Mara Ellwood"); else the name as written. "Family, Given" where the name lists would
    turn the right order round."""
    from .authors import name_words

    if not filed or filed.count(",") != 1 or "," in name or sorted(name_words(filed)) != sorted(name_words(name)):
        return name
    family, given = (" ".join(part.split()) for part in filed.split(","))
    right = f"{given} {family}"
    return right if person_names.given_first(right) == right else f"{family}, {given}"


def _epub_metadata(meta, info: BookInfo) -> None:
    _flat_metadata(meta)

    def texts(tag: str) -> list[str]:
        return [_clean(e.text) for e in meta.findall(f"dc:{tag}", _NS) if _clean(e.text)]

    refines: dict[str, dict[str, str]] = {}
    # every role refinement of an element: a creator may carry several ("aut" plus "ann", "dto"...), and one value
    # per property would keep only the last of them
    roles: dict[str, set[str]] = {}
    for m in meta.findall("opf:meta", _NS):
        target, prop = m.get("refines"), m.get("property")
        if target and prop:
            refines.setdefault(target.lstrip("#"), {})[prop] = _clean(m.text) or ""
            if prop == "role" and (value := (_clean(m.text) or "").lower()):
                roles.setdefault(target.lstrip("#"), set()).add(value)
    # title: the one refined as the main title (EPUB 3), else the first
    titles = meta.findall("dc:title", _NS)
    main = next((t for t in titles if refines.get(t.get("id") or "", {}).get("title-type") == "main"), None)
    info.title = _clean(main.text) if main is not None else (texts("title") or [None])[0]
    for c in meta.findall("dc:creator", _NS):
        # an author when any of its roles is "aut" (EPUB 2 attribute, EPUB 3 refinements), or when it has no role
        own = set(roles.get(c.get("id") or "", ()))
        if (attr := (c.get(f"{{{_NS['opf']}}}role") or "").strip().lower()):
            own.add(attr)
        filed = c.get(f"{{{_NS['opf']}}}file-as") or c.get("file-as") or refines.get(c.get("id") or "", {}).get("file-as")
        name = _filed_name(_clean(c.text) or "", _clean(filed))
        if name and (not own or "aut" in own) and name not in info.authors:
            info.authors.append(name)
    info.publisher = (texts("publisher") or [None])[0]
    info.languages = texts("language")
    info.language = (info.languages or [None])[0]
    info.description = (texts("description") or [None])[0]
    for d in texts("date"):
        if (y := _year(d)):
            info.year = y
            break
    for d in meta.findall("dc:date", _NS):
        event = (d.get(f"{{{_NS['opf']}}}event") or d.get("event") or "").strip().lower().replace("_", "-")
        if event in ORIGINAL_EVENTS and (y := _year(_clean(d.text))):
            info.original_year = y
            break
    for ident in meta.findall("dc:identifier", _NS):
        value = (_clean(ident.text) or "").replace("-", "")
        scheme = (ident.get(f"{{{_NS['opf']}}}scheme") or ident.get("scheme") or "").lower()
        id_type = refines.get(ident.get("id") or "", {}).get("identifier-type", "")
        if (scheme == "isbn" or id_type in ("15", "isbn") or value.lower().startswith(("urn:isbn:", "isbn:"))
                or re.fullmatch(r"97[89]\d{10}|\d{9}[\dXx]", value)):
            if info.isbn is None:
                info.isbn = value.split(":")[-1]
            # 0.31: every valid ISBN of the package, in its order (the first is the book's, the rest alternates)
            if (isbn := normalize_isbn(value.split(":")[-1])) and isbn not in info.isbns:
                info.isbns.append(isbn)
    # series: Calibre's meta, else EPUB 3 belongs-to-collection
    named = {(m.get("name") or "").lower(): m.get("content") for m in meta.findall("opf:meta", _NS) if m.get("name")}
    if named.get("calibre:series"):
        info.series = _clean(named["calibre:series"])
        info.series_index = _index(named.get("calibre:series_index"))
    else:
        for m in meta.findall("opf:meta", _NS):
            if m.get("property") == "belongs-to-collection" and _clean(m.text):
                sub = refines.get(m.get("id") or "", {})
                if sub.get("collection-type", "series") in ("series", ""):
                    info.series = _clean(m.text)
                    info.series_index = _index(sub.get("group-position"))
                    break


def _epub_cover(zf: zipfile.ZipFile, item, href, names: set[str], base: PurePosixPath) -> bytes | None:
    if item is None:
        return None
    full = href(item)
    if not full:
        return None
    try:
        data = zip_read_capped(zf, full, MAX_PAGE_BYTES)
    except (KeyError, zipfile.BadZipFile, ArchiveError):
        return None
    if _is_image(data):
        return data
    # the "cover" is an XHTML page: take the image it shows
    m = re.search(r"""(?:src|xlink:href|href)\s*=\s*["']([^"']+\.(?:jpe?g|png|gif|webp))["']""", data.decode("utf-8", "ignore"), re.I)
    if not m:
        return None
    from urllib.parse import unquote

    rel = unquote(m.group(1))
    candidate = str((PurePosixPath(full).parent / rel))
    candidate = str(PurePosixPath(*[p for p in PurePosixPath(candidate).parts if p != "."]))
    parts: list[str] = []
    for p in PurePosixPath(candidate).parts:  # resolve ".."
        if p == "..":
            if parts:
                parts.pop()
        else:
            parts.append(p)
    candidate = "/".join(parts)
    if candidate not in names:
        return None
    try:
        data = zip_read_capped(zf, candidate, MAX_PAGE_BYTES)
    except (KeyError, zipfile.BadZipFile, ArchiveError):
        return None
    return data if _is_image(data) else None


# --- PDF --------------------------------------------------------------------------------------

def read_pdf(path: Path) -> BookInfo:
    from . import isbn as isbn_svc
    from .archive import PdfContainer

    with PdfContainer(path) as container:
        meta = container.metadata()
        info = BookInfo(source="pdf", page_count=container.page_count())
        if len(title := meta.get("Title") or "") > 2:  # what is no title goes with the file name (book_readings.junk_title)
            info.title = _clean(title)
        if meta.get("Author"):  # 0.79: "Moreland, Ellen Grace; Hayashi, Kenjirō" is two people, not five
            # never split on every comma ("Kowalska, Anna, Nowak, Jan" was four people)
            info.authors = people([meta["Author"]])[:5]
        info.year = _year(meta.get("CreationDate"))
        if info.page_count:
            info.cover = container.render(0, 900)
        # 0.32: the ISBNs too, in this same open (the scan opened every PDF book a second time for them)
        info.isbns, info.printed = isbn_svc.pdf_in(container, path)
        info.text_language = _pdf_language(container)
    return info


def _pdf_language(container) -> str | None:
    """The language of a PDF's text layer (``language.from_book_text``; a PDF declares none) by a few inside pages. A
    scan has no text: the OCR job reads it."""
    from .book_pages import LANGUAGE_SAMPLE
    from .language import from_book_text
    from .text_pdf import sample_pages

    texts = []
    for index in sample_pages(container.page_count()):
        try:
            texts.append(container.page_text(index)[:LANGUAGE_SAMPLE])
        except Exception:  # noqa: BLE001 - a broken page (PDFium errors): the others tell
            continue
    return from_book_text(" ".join(texts))


# --- MOBI / AZW / AZW3 ------------------------------------------------------------------------

MOBI_COVER_MAX = 32 * 1024 * 1024
_EXTH_TEXT = {100: "author", 101: "publisher", 103: "description", 104: "isbn", 106: "date", 503: "title",
              524: "language"}


def read_mobi(path: Path) -> BookInfo:
    """A MOBI / AZW / AZW3: its EXTH metadata and cover, and what a bounded number of its text records says
    (``book_pages.mobi_text``). A damaged file gives a BookError or what is readable of it, never a read of the whole file."""
    from . import book_pages, isbn_pages
    from .language import from_book_text

    info = BookInfo(source="mobi")
    with open(path, "rb") as fh:
        head = fh.read(78)
        if len(head) < 78:
            raise BookError("Not a MOBI file (too short)")
        if head[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
            raise BookError("Not a MOBI file" + (" (Topaz format)" if head[:4] == b"TPZ0" else ""))
        count = struct.unpack(">H", head[76:78])[0]
        if count < 1:
            raise BookError("MOBI file without records")
        entries = fh.read(count * 8)
        if len(entries) < count * 8:
            raise BookError("MOBI file cut off in its record table")
        offsets = [struct.unpack(">I", entries[i * 8:i * 8 + 4])[0] for i in range(count)]
        fh.seek(0, 2)
        end = fh.tell()

        def record(i: int, limit: int = book_pages.MOBI_RECORD_MAX + 1) -> bytes:
            """At most ``limit`` bytes of a record: a damaged table may name one as long as the file."""
            if i < 0 or i >= count:
                return b""
            stop = offsets[i + 1] if i + 1 < count else end
            fh.seek(offsets[i])
            return fh.read(min(max(0, stop - offsets[i]), limit))

        rec0 = record(0)
        if len(rec0) < 24 or rec0[16:20] != b"MOBI":
            raise BookError("MOBI header missing (old PalmDOC text)")
        header_len = struct.unpack(">I", rec0[20:24])[0]
        encoding = "utf-8"
        if len(rec0) >= 32 and struct.unpack(">I", rec0[28:32])[0] == 1252:
            encoding = "cp1252"
        if len(rec0) >= 92:
            off, ln = struct.unpack(">II", rec0[84:92])
            name = rec0[off:off + ln].decode(encoding, "ignore") if 0 < ln < 2048 and off + ln <= len(rec0) else ""
            info.title = _clean(name)
        first_image = struct.unpack(">I", rec0[108:112])[0] if len(rec0) >= 112 else None
        exth_flags = struct.unpack(">I", rec0[128:132])[0] if len(rec0) >= 132 else 0
        cover_offset = None
        if exth_flags & 0x40:
            start = 16 + header_len
            if rec0[start:start + 4] == b"EXTH" and len(rec0) >= start + 12:
                n = struct.unpack(">I", rec0[start + 8:start + 12])[0]
                pos = start + 12
                fields: dict[str, list[str]] = {}
                for _ in range(n):
                    if pos + 8 > len(rec0):
                        break
                    rtype, rlen = struct.unpack(">II", rec0[pos:pos + 8])
                    if rlen < 8 or pos + rlen > len(rec0):
                        break
                    data = rec0[pos + 8:pos + rlen]
                    pos += rlen
                    if rtype in _EXTH_TEXT:
                        fields.setdefault(_EXTH_TEXT[rtype], []).append(data.decode(encoding, "ignore"))
                    elif rtype == 201 and len(data) == 4:
                        cover_offset = struct.unpack(">I", data)[0]
                if fields.get("title"):
                    info.title = _clean(fields["title"][0]) or info.title
                info.authors = [a for a in (_clean(x) for x in fields.get("author", [])) if a and a not in info.authors]
                info.publisher = _clean((fields.get("publisher") or [None])[0])
                info.description = _clean((fields.get("description") or [None])[0])
                info.isbn = _clean((fields.get("isbn") or [None])[0])
                info.language = _clean((fields.get("language") or [None])[0])
                info.year = _year((fields.get("date") or [None])[0])
        if cover_offset is not None and first_image is not None and first_image != 0xFFFFFFFF:
            data = record(first_image + cover_offset, MOBI_COVER_MAX)
            if _is_image(data):
                info.cover = data
        try:  # the text records, in this open: the estimated pages, the language of the text, the imprint page
            text = book_pages.mobi_text(record, rec0, count)
        except (OSError, struct.error, ValueError):
            text = book_pages.MobiText()
    info.text_chars = text.chars
    info.text_language = from_book_text(text.sample)
    info.printed = isbn_pages.own(text.ends)
    info.page_count = 1
    return info


# --- FB2 --------------------------------------------------------------------------------------

MAX_FB2_BYTES = 300 * 1024 ** 2  # an unpacked FB2 with pictures
MAX_FB2_ELEMENTS = 3_000_000  # a long novel has some 100,000
MAX_FB2_HELD = 64 * 1024 ** 2  # characters of the description or of the cover kept while the file is read


class _Fb2:
    """What ``read_fb2`` needs of a FictionBook, taken while it is parsed (the target of an XMLParser): the description
    as a tree, the length of the text, the cover's picture. The text and the other pictures are dropped as they come, so
    a file of any size takes little memory."""

    def __init__(self) -> None:
        from .book_pages import TextLength

        self.namespace = ""
        self.description = None
        self.text = TextLength()
        self.cover: list[str] = []
        self._cover_id: str | None = None
        self._tree: ET.TreeBuilder | None = None
        self._part = ""  # the child of the root the parser is in; "cover" = the wanted picture
        self._depth = self._elements = self._held = 0

    def start(self, tag: str, attrs: dict) -> None:
        self._depth += 1
        self._elements += 1
        if self._elements > MAX_FB2_ELEMENTS:
            raise BookError("The FB2 file is too large to read")
        if self._depth == 1:
            self.namespace = tag[1:].split("}")[0] if tag.startswith("{") else ""
        elif self._depth == 2:
            self._part = tag.rsplit("}", 1)[-1]
            if self._part == "description" and self.description is None:
                self._tree = ET.TreeBuilder()
            elif self._part == "binary" and self._cover_id and attrs.get("id") == self._cover_id and not self.cover:
                self._part = "cover"
        if self._tree is not None:
            self._hold(100)
            self._tree.start(tag, attrs)
        elif self._part == "body":
            self.text.split()

    def end(self, tag: str) -> None:
        if self._tree is not None:
            self._tree.end(tag)
            if self._depth == 2:
                self.description, self._tree = self._tree.close(), None
                self._cover_id = self._cover_of(self.description)
        elif self._part == "body":
            self.text.split()
        self._depth -= 1
        if self._depth == 1:
            self._part, self._held = "", 0

    def data(self, text: str) -> None:
        if self._tree is not None:
            self._hold(len(text))
            self._tree.data(text)
        elif self._part == "body":
            self.text.add(text)
        elif self._part == "cover":
            self._hold(len(text))
            self.cover.append(text)

    def close(self) -> "_Fb2":
        return self

    def _hold(self, size: int) -> None:
        self._held += size
        if self._held > MAX_FB2_HELD:
            raise BookError("The FB2 file is too large to read")

    def _cover_of(self, description) -> str | None:
        image = description.find("fb:title-info/fb:coverpage/fb:image", {"fb": self.namespace})
        ref = (image.get(f"{{{_NS['xl']}}}href") or image.get("href") or "") if image is not None else ""
        return ref[1:] if ref.startswith("#") else None


def _parse_fb2(fh) -> _Fb2:
    parser = ET.XMLParser(target=_Fb2())
    try:
        while piece := fh.read(1 << 16):
            parser.feed(piece)
        return parser.close()
    except (ET.ParseError, OSError, ValueError, LookupError) as exc:  # the last two: an encoding the parser lacks
        raise BookError(f"Cannot read FB2: {exc}") from exc


def read_fb2(path) -> BookInfo:
    """``path`` is a file path or an open binary file (the member of a .fb2.zip)."""
    info = BookInfo(source="fb2", page_count=1)
    if hasattr(path, "read"):
        book = _parse_fb2(path)
    else:
        try:
            with open(path, "rb") as fh:
                book = _parse_fb2(fh)
        except OSError as exc:
            raise BookError(f"Cannot read FB2: {exc}") from exc
    info.text_chars = book.text.chars  # the estimated pages
    ns = {"fb": book.namespace}
    t = book.description.find("fb:title-info", ns) if book.description is not None else None
    if t is None:
        raise BookError("FB2 without a title-info block")
    info.title = _clean((t.findtext("fb:book-title", default="", namespaces=ns)))
    for a in t.findall("fb:author", ns):
        parts = [t2 for t2 in (_clean(a.findtext(f"fb:{k}", default="", namespaces=ns))
                               for k in ("first-name", "middle-name", "last-name")) if t2]
        name = " ".join(parts) or _clean(a.findtext("fb:nickname", default="", namespaces=ns))
        if name and name not in info.authors:
            info.authors.append(name)
    info.language = _clean(t.findtext("fb:lang", default="", namespaces=ns))
    ann = t.find("fb:annotation", ns)
    if ann is not None:
        info.description = _clean(" ".join(ann.itertext()))
    seq = t.find("fb:sequence", ns)
    if seq is not None and seq.get("name"):
        info.series = _clean(seq.get("name"))
        info.series_index = _index(seq.get("number"))
    date = t.find("fb:date", ns)
    if date is not None:
        info.year = _year(date.get("value") or date.text)
    p = book.description.find("fb:publish-info", ns)
    if p is not None:
        info.publisher = _clean(p.findtext("fb:publisher", default="", namespaces=ns))
        info.year = info.year or _year(p.findtext("fb:year", default="", namespaces=ns))
        info.isbn = _clean(p.findtext("fb:isbn", default="", namespaces=ns))
    try:
        data = base64.b64decode("".join("".join(book.cover).split()))
    except ValueError:
        data = b""
    if _is_image(data):
        info.cover = data
    return info


def read_fb2_zip(path: Path) -> BookInfo:
    """A zipped FB2: the first .fb2 member, streamed out of the zip (never extracted to disk)."""
    try:
        with zipfile.ZipFile(path) as zf:
            member = next((n for n in zf.namelist() if n.lower().endswith(".fb2")), None)
            if member is None:
                raise BookError("FB2.ZIP without an .fb2 file inside")
            check_member_size(member, zf.getinfo(member).file_size, MAX_FB2_BYTES)
            with zf.open(member) as fh:
                return read_fb2(fh)
    except (zipfile.BadZipFile, OSError, ArchiveError) as exc:
        raise BookError(f"Cannot open FB2.ZIP: {exc}") from exc


# --- DJVU -------------------------------------------------------------------------------------

def read_djvu(path: Path) -> BookInfo:
    """Page count and the first page as the cover, through djvulibre's command line tools. Without them
    (or when they fail) the book still gets in: the file name gives the title, the cover is a placeholder."""
    info = BookInfo(source="filename", page_count=1)
    djvused, ddjvu = shutil.which("djvused"), shutil.which("ddjvu")
    if djvused:
        try:
            out = subprocess.run([djvused, "-e", "n", str(path)], capture_output=True, timeout=30, check=True)
            info.page_count = max(int(out.stdout.strip() or 1), 1)
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
    if ddjvu:
        with tempfile.TemporaryDirectory(prefix="rc-djvu-") as tmp:
            target = Path(tmp) / "cover.tif"
            try:
                subprocess.run([ddjvu, "-format=tiff", "-page=1", "-size=900x1350", str(path), str(target)],
                               capture_output=True, timeout=60, check=True)
                buf = io.BytesIO()
                with Image.open(target) as img:
                    img.convert("RGB").save(buf, "JPEG", quality=88)
                info.cover = buf.getvalue()
            except (subprocess.SubprocessError, OSError, ValueError, Image.DecompressionBombError):
                pass
    return info


# --- DOCX / ODT / HTML ------------------------------------------------------------------------

_OFFICE_NS = {
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "meta": "urn:oasis:names:tc:opendocument:xmlns:meta:1.0",
}


def read_office(path: Path) -> BookInfo:
    """DOCX (docProps/core.xml) and ODT (meta.xml): title, author, date. A document without them (or a
    broken one) keeps what the file name says."""
    info = BookInfo(source="filename", page_count=1)
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
            if "docProps/core.xml" in names:
                root = ET.fromstring(zip_read_capped(zf, "docProps/core.xml"))
                info.title = _clean(root.findtext("dc:title", default="", namespaces=_OFFICE_NS))
                creator = _clean(root.findtext("dc:creator", default="", namespaces=_OFFICE_NS))
                info.year = _year(root.findtext("dcterms:created", default="", namespaces=_OFFICE_NS))
                info.language = _clean(root.findtext("dc:language", default="", namespaces=_OFFICE_NS))
            elif "meta.xml" in names:
                meta = ET.fromstring(zip_read_capped(zf, "meta.xml")).find("office:meta", _OFFICE_NS)
                if meta is None:
                    return info
                info.title = _clean(meta.findtext("dc:title", default="", namespaces=_OFFICE_NS))
                creator = _clean(meta.findtext("meta:initial-creator", default="", namespaces=_OFFICE_NS)
                                 or meta.findtext("dc:creator", default="", namespaces=_OFFICE_NS))
                info.year = _year(meta.findtext("meta:creation-date", default="", namespaces=_OFFICE_NS))
                info.language = _clean(meta.findtext("dc:language", default="", namespaces=_OFFICE_NS))
            else:
                return info
    except (zipfile.BadZipFile, OSError, ET.ParseError, KeyError, ArchiveError):
        return info
    if creator:
        info.authors = [creator]
    if info.title or info.authors:
        info.source = "document"
    return info


_HTML_TITLE = re.compile(rb"<title[^<>]*>", re.I)
_HTML_TITLE_END = re.compile(rb"</title", re.I)


def read_html(path: Path) -> BookInfo:
    """The page <title> from the first 64 KB (the head); nothing else is read."""
    info = BookInfo(source="filename", page_count=1)
    try:
        with open(path, "rb") as fh:
            head = fh.read(65536)
    except OSError:
        return info
    m = _HTML_TITLE.search(head)
    end = _HTML_TITLE_END.search(head, m.end()) if m else None
    if end:
        import html

        info.title = _clean(html.unescape(_TAGS.sub(" ", head[m.end():end.start()].decode("utf-8", "replace"))))
        info.source = "html" if info.title else info.source
    return info


# --- placeholder cover -------------------------------------------------------------------------

def _font(size: int):
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "Arial Bold.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # older Pillow
        return ImageFont.load_default()


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        probe = f"{line} {word}".strip()
        if draw.textlength(probe, font=font) <= width or not line:
            line = probe
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def placeholder_cover(title: str, author: str | None = None) -> bytes:
    """A simple cover for an e-book without one: the title and author on a colour taken from the title."""
    h = hashlib.sha1(title.encode("utf-8", "ignore")).digest()
    color = (40 + h[0] % 120, 40 + h[1] % 120, 60 + h[2] % 120)
    img = Image.new("RGB", (480, 720), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle((18, 18, 461, 701), outline=(255, 255, 255), width=3)
    y = 90
    for line in _wrap(draw, title, _font(40), 400)[:8]:
        draw.text((40, y), line, fill=(255, 255, 255), font=_font(40))
        y += 50
    if author:
        y += 30
        for line in _wrap(draw, author, _font(26), 400)[:3]:
            draw.text((40, y), line, fill=(235, 235, 235), font=_font(26))
            y += 34
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()
