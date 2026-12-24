"""Magazines: a library kind of its own ("Magazines"), for issues of periodicals such as Linux
Magazine, Retro Gamer or CHIP. An issue is an ordinary ``comics`` row (read with the PDF / EPUB / CBZ readers,
covers, progress and marks like books and comics); only the naming differs:

* series = the magazine's title ("Linux Magazine"), number = the issue number, year + month = the cover date,
  title = the issue's topic (optional). A name with only a cover date ("GameOn 2025.12", "CHIP 05/2024") takes the
  month as its number (monthlies number their issues within the year). One series per title: never runs by start year (``series_of``).
* specials and bookazines ("Retro Gamer 100 Games to Play Before You Die") are ``Comic.special`` items of the
  magazine's series, without a number.
* library layout: ``<Title>/<Year>/<Title> <NNN> (<YYYY-MM>).<ext>``, specials in ``<Title>/Specials/``, an issue
  with no year in ``<Title>/<Title> <NNN>.<ext>`` (``destination``). The same issue in several formats has the same
  stem in one folder, so it is one item like a book's formats (``book_files.applies`` covers this kind).

Intake: everything in ``Dump/Magazines`` (``DUMP_FOLDERS``) is a magazine. A file elsewhere in the Dump (mostly
``Dump/Books``) whose name or embedded title looks like an issue (``detect``) gets the Magazines library as its
proposal with the marker ``HINT``; the card shows it ("Magazine?") and the user accepts it like any other proposal
or picks Books again (a user's library choice is never overridden). 0.79: no extra confirm on accept.

ComicVine never; the automatic AI fill neither (status "skipped"), the user's "Ask the AI" works as for comics.
Database and names only: nothing here reads a file.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from ..models import (FMT_BOOK, FMT_ISSUE, KIND_COMIC, KIND_MAGAZINE, KIND_MANGA, LOCK_MERGE, Comic, Library, OrganizeItem,
                      Series)

# --- data ------------------------------------------------------------------------------------------------------

# The Dump's intake folder and the names that already count as it (any case); = library.DUMP_HINTS["Magazines"]
DUMP_FOLDERS = ("magazines", "magazine", "magazyny", "czasopisma", "gazety")
LIBRARY_FOLDERS = ("magazines", "magazyny", "czasopisma", "gazety")  # an existing library folder used as it is
SPECIALS_DIR = "Specials"
SPECIAL_DIRS = ("specials", "special", "wydania specjalne")
# Known magazine titles, short codes ("lm249_epub.epub" = Linux Magazine 249) and periodical publishers are data:
# ``app/data/magazine_titles.json`` + the install's ``extra_magazine_titles`` (services/data_lists.py). A file name
# holding a known title followed by an issue number or a cover date is an issue, also as a comic archive and also
# written as one word ("RETROGAMER", "LinuxMagazine"). A title alone is not ("Bajtek Legenda" is a book about the
# magazine), unless the title is marked "always" (``Known``).
# Download-site tags embedded as a title or a file-name part ("downmagaz.net"): noise, never a name
SITE_TAGS = ("downmagaz", "magzdb", "pdf-giant", "pdfgiant", "freemagazines", "magazinelib", "worldmags",
             "avxhm", "avxhome", "softarchive", "ebook3000", "zmags")
# ... and the ones that carry magazines only: a hint of the kind (services/kind_evidence.py)
MAGAZINE_SITES = ("downmagaz", "magzdb", "pdfgiant", "freemagazines", "magazinelib", "worldmags", "zmags")


def site_tags() -> tuple[str, ...]:
    """``SITE_TAGS`` + the download sites of ``app/data/source_tags.json`` (its "sites" only: a group name such as
    "Empire" is also a magazine's title)."""
    from .data_lists import source_tags

    return SITE_TAGS + tuple(s for s in source_tags().sites if s not in SITE_TAGS)


SPECIAL_WORDS = re.compile(r"\b(?:special(?:\s+edition)?|bookazine|wydanie\s+specjalne|annual|collection|"
                           r"compendium|yearbook|rocznik|guide\s+to|presents)\b", re.I)

# Words that make a special of any known title. The others of ``SPECIAL_WORDS`` ("collection", "compendium",
# "guide to") also begin books ("<Title> Guide to Albums"): they count only for a title marked "always".
_CLEAR_SPECIAL = re.compile(r"\b(?:special|bookazine|wydanie\s+specjalne|numer\s+specjalny|annual|yearbook|rocznik|"
                            r"presents)\b", re.I)
# straight after the title, or as the last word: "<Title> Extra 1/2024", "<Title> Handheld Bonus"
_EXTRA = re.compile(r"^(?:extra|ekstra|bonus|sonderheft|hors[\s-]s[eé]rie)\b|\b(?:extra|ekstra|bonus)\W*$", re.I)
# "dodatek do ... nr 1", "supplement to ...": something that came with an issue, not the issue
_SUPPLEMENT = re.compile(r"\b(?:dodatek|dodatki|suplement|supplement|za[łl][aą]cznik|appendix|companion)\s+"
                         r"(?:do|to|for)\b|^(?:dodatek|suplement|supplement|za[łl][aą]cznik|appendix)\b", re.I)
# after a title of the user's library: a book about the magazine, by an author, or a comic
_NOT_A_SPECIAL = re.compile(r"^(?:by\b|autor\b|histori[ae]\b|history\b|legend[ay]?\b|wspomnienia\b|the\s+(?:story|history)"
                            r"\s+of\b)|\b(?:tpb|omnibus|graphic\s+novel|v\d{1,3}|vol\.?\s*\d+|tom\s+\d+|"
                            r"wydanie\s+(?:\d+|[ivx]+))\b", re.I)

TEXT_MAX = 512  # the longest name ``parse`` reads (= the title column)

# Files that hold pages of pictures and are comics unless something says otherwise: a name alone ("<Title> #56",
# "<Title> 3 2015") never makes one of them a magazine, only a title of the list or of the user's library does
COMIC_ARCHIVES = frozenset({".cbz", ".cbr", ".cb7", ".cbt", ".zip", ".rar", ".7z", ".tar"})

# markers in ``OrganizeItem.edited_json``: the Magazines proposal came from a name hint (not the intake folder), and
# the special flag on the Dump row was set by this proposal (cleared again when the file stops being a magazine)
HINT = "magazine_hint"
SPECIAL_MARK = "magazine_special"
SETTLED = "magazine_settled"  # the row was read as an issue because its proposal goes to Magazines (``settle``)


@dataclass
class Guess:
    title: str
    number: str | None = None
    year: int | None = None
    month: int | None = None
    topic: str | None = None
    special: bool = False
    why: str = "name"  # name | code | title | folder
    volume: int | None = None  # "Vol. 2 No. 5", "v02n05": the volume (the number is the issue within it)
    edition: str | None = None  # a bookazine's edition ("7th Edition"), out of its topic
    always: bool = False  # by a title every file of which is a magazine (``Known.always``): nothing argues with it


@dataclass(frozen=True)
class Known:
    """A magazine title the parser knows. ``always``: every name that begins with it is a magazine (a shipped title
    marked "specials", the user's own list). ``own``: a title of the user's Magazines library: at the start of a name
    only; with other words after it a special when it has two words or more."""
    title: str
    always: bool = False
    own: bool = False


def magazine_format(ext: str | None) -> str:
    """An issue's format: "book" for an e-book file (EPUB, MOBI, FB2, ...: read whole by the e-book reader, like a
    book), "issue" for a PDF or a comic archive (read page by page)."""
    from .books import BOOK_EXTS

    return FMT_BOOK if (ext or "").lower() in BOOK_EXTS - {".pdf"} else FMT_ISSUE


# --- text helpers ------------------------------------------------------------------------------------------------

def fold(text: str | None) -> str:
    """Case and diacritics folded ("Świat" -> "swiat"); "ł" -> "l"."""
    text = unicodedata.normalize("NFKD", (text or "").replace("ł", "l").replace("Ł", "L"))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()


def _squash(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", fold(text))


_SITE_RE = re.compile(r"(?i)\b[\w-]+\.(?:net|com|org|info|ru|to|cc|me|io|biz|xyz|club|site|online|pl)\b")


def is_site_tag(text: str | None) -> bool:
    """A download-site tag ("downmagaz.net", "www.magzdb.org"): never a title or a series name."""
    value = (text or "").strip().lower()
    if not value:
        return False
    if any(tag in _squash(value) for tag in (re.sub(r"[^0-9a-z]", "", t) for t in site_tags())):
        return True
    return bool(re.fullmatch(r"(?:www\.)?[\w-]+\.(?:net|com|org|info|ru|to|cc|me|io|biz|xyz|club|site|online)", value))


def _strip_noise(text: str) -> str:
    """Site tags, product codes ("4LM0249") and empty brackets out of a name."""
    text = _SITE_RE.sub(" ", text)
    for tag in site_tags():
        text = re.sub(re.escape(tag), " ", text, flags=re.I)
    text = re.sub(r"\b\d?[A-Z]{2,3}\d{4}\b", " ", text)  # a publisher's product code next to the title
    text = re.sub(r"[\[(]\s*[\])]", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -_.,")


_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with",
          "i", "w", "z", "na", "do", "o"}


def _nice(text: str) -> str:
    """A name typed in capitals or lower case gets title case (small words lower); mixed case stays."""
    text = re.sub(r"\s+", " ", text.replace("_", " ")).strip(" -_.,:")
    if not text or (text != text.upper() and text != text.lower()):
        return text
    words = text.lower().split(" ")
    return " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def canonical_title(text: str | None) -> str | None:
    """A known title's own spelling for any spelling of it ("LINUX MAGAZINE", "LinuxMagazine"), else the text tidied.
    An unknown title keeps its own spelling: "GameOn" stays one word."""
    if not text or is_site_tag(text):
        return None
    squashed = _squash(text)
    for known in known_titles():
        if _squash(known.title) == squashed:
            return known.title
    nice = _nice(text.strip())
    return nice or None


@lru_cache(maxsize=2048)
def _title_pattern(title: str) -> re.Pattern:
    """Any spelling of a title in a folded name: "Linux User & Developer" = "linuxuser and developer", "CD-Action" =
    "cdaction". Not its possessive ("The Metal Hammer's Guide")."""
    words = ["(?:&|and|und|i)?" if w == "&" else w for w in re.findall(r"[0-9a-z]+|&", fold(title))]
    return re.compile(r"(?<![0-9a-z])" + r"[\s_.'’-]*".join(words or [re.escape(fold(title))]) + r"(?![a-z]|['’]s?\b)")


def _one_word(title: str) -> bool:
    return len(title.split()) < 2


def _periodical(title: str) -> bool:
    """A title that says itself it is a periodical: its last word is one of ``app/data/magazine_words.json``
    ("Example Weekly", "Przykładowy Miesięcznik")."""
    from .data_lists import shipped

    return _periodical_words(shipped("magazine_words").periodical).search(fold(title).strip()) is not None


@lru_cache(maxsize=2)
def _periodical_words(words: tuple[str, ...]) -> re.Pattern:
    return re.compile(r"(?:^|[\s-])(?:" + "|".join(sorted({fold(w) for w in words}, key=len, reverse=True)) + ")$")


_known_cache: tuple[tuple, tuple[Known, ...]] | None = None


def known_titles(own: tuple[Known, ...] = ()) -> tuple[Known, ...]:
    """The titles in effect, longest first ("PC World Komputer" before "PC World"): the shipped list, the user's own
    words, then ``own`` (``library_titles``). One title in two of them keeps the flags of both."""
    global _known_cache
    from . import data_lists

    table, extra = data_lists.shipped("magazine_titles"), data_lists.overlay("magazine_titles")
    stamp = (id(table), extra)
    if _known_cache is None or _known_cache[0] != stamp:
        _known_cache = (stamp, _merge_known([Known(title, always) for title, always in table.titles]
                                            + [Known(title, True) for title in extra]))
    return _merge_known([*_known_cache[1], *own]) if own else _known_cache[1]


def _merge_known(titles: list[Known]) -> tuple[Known, ...]:
    out: dict[str, Known] = {}
    for k in titles:
        key = _squash(k.title) or k.title
        had = out.get(key)
        out[key] = k if had is None else Known(had.title, had.always or k.always, had.own or k.own)
    return tuple(sorted(out.values(), key=lambda k: -len(_squash(k.title))))


OWN_TTL = 5.0  # seconds one session keeps the library's titles (a Dump list asks for every card)


def library_titles(db: Session | None) -> tuple[Known, ...]:
    """The magazines the user has: the series of the Magazines libraries. Left out: a name a comic or manga series has
    too, and a special filed as a series of its own ("<Title> Extra", "<Title> - topic": ``special_of``), so the next
    one is proposed under its title."""
    if db is None:
        return ()
    hit = db.info.get("magazine_titles")
    if hit is not None and time.monotonic() - hit[0] < OWN_TTL:
        return hit[1]
    with db.no_autoflush:
        rows = db.execute(select(Series.name, Series.key, Library.kind).join(Library, Library.id == Series.library_id)
                          .where(Library.kind.in_((KIND_MAGAZINE, KIND_COMIC, KIND_MANGA)),
                                 Library.is_dump.is_(False))).all()
    comics = {key.split("@")[0] for _, key, kind in rows if kind != KIND_MAGAZINE}
    found = [Known(name, own=True) for name, key, kind in rows
             if kind == KIND_MAGAZINE and name and len(_squash(name)) >= 3 and key.split("@")[0] not in comics
             and not is_site_tag(name)]
    everything = known_titles(tuple(found))
    listed = {_squash(k.title) for k in known_titles()}
    out = tuple(k for k in found if _squash(k.title) in listed or special_of(k.title, everything) is None)
    db.info["magazine_titles"] = (time.monotonic(), out)
    return out


def forget_titles(db: Session) -> None:
    db.info.pop("magazine_titles", None)


def special_of(name: str, titles: tuple[Known, ...]) -> tuple[Known, str] | None:
    """(the magazine, the topic) of a name that belongs to a known title without being one: a special ("Example Weekly
    Extra", "Example Weekly - How to Buy a Bike"; any words after a title marked "always"), or one year of it ("Example
    Weekly UK 2023": topic ""). None for a title itself, a country's edition ("Example Weekly UK") and any other name."""
    folded, clean = _folded(name)
    for k in titles:
        m = _title_pattern(k.title).match(folded)
        if m is None:
            continue
        after = clean[m.end():]
        words = after.strip(" -–:")
        if not words:
            if k.own:
                continue
            return None
        left = _REGION.sub("", words).strip(" -–:")
        if not left:
            return None
        if re.fullmatch(r"[(\[]?(?:19[7-9]|20[0-3])\d[)\]]?", left):
            return k, ""
        if k.always and re.search(r"[^\W\d_]", left):
            return k, _special(k, after, None).topic or words
        if re.match(r"\s*[-–:]\s", after) or _EXTRA.search(words) or _CLEAR_SPECIAL.match(words):
            return k, words
    return None


def _folded(text: str) -> tuple[str, str]:
    """(folded, text) of the same length, so a match in the first is a place in the second."""
    folded = fold(text)
    return (folded if len(folded) == len(text) else text.casefold()), text


_DATE_MY = re.compile(r"^(?P<m>0?[1-9]|1[0-2])\s*[/._-]\s*(?P<y>(?:19|20)\d\d)\b")
_DATE_YM = re.compile(r"^(?P<y>(?:19|20)\d\d)\s*[/._-]\s*(?P<m>0?[1-9]|1[0-2])\b(?!\d)")
_NUMBER = re.compile(r"^(?:#|nr\.?|no\.?|numer|issue|n°)?\s*(?P<n>\d{1,4})(?!\d)", re.I)
_YEAR = re.compile(r"(?<!\d)((?:19[7-9]|20[0-3])\d)(?!\d)")
# straight after an issue's number: its year, or its date in brackets ("187 2018", "187 (2018-05)", ".187.2018")
_ISSUE_YEAR = re.compile(r"^[\s.,_-]*(?:[(\[]\s*(?:19[7-9]|20[0-3])\d(?:-\d{1,2})?\s*[)\]]|(?:19[7-9]|20[0-3])\d\b(?!-\d))")
_BRACKET_DATE = re.compile(r"[(\[]\s*(?P<y>(?:19|20)\d\d)(?:\s*[-/.]\s*(?P<m>0?[1-9]|1[0-2]))?\b[^)\]]*[)\]]")
# 0.90: a day after the month ("The Economist 2024.11.16", "16.11.2024"): the date is the issue's identity
# (number "2024-11-16", never the month: two weeklies of one month are two issues); one separator throughout
_M = r"(?:0?[1-9]|1[0-2])"
_D = r"(?:0?[1-9]|[12]\d|3[01])"
_Y = r"(?:19|20)\d\d"
_FULL_YMD = re.compile(rf"^(?P<y>{_Y})(?P<s>[/.-])(?P<m>{_M})(?P=s)(?P<d>{_D})(?!\d)")
_FULL_DMY = re.compile(rf"^(?P<d>{_D})(?P<s>[/.-])(?P<m>{_M})(?P=s)(?P<y>{_Y})(?!\d)")
# double issues ("CHIP 07-08/2024", "Pixel 2025.01-02"): number "7-8", the cover month the first one
_DOUBLE_MY = re.compile(rf"^(?P<m>{_M})\s*-\s*(?P<m2>{_M})\s*/\s*(?P<y>{_Y})(?!\d)")
_DOUBLE_YM = re.compile(rf"^(?P<y>{_Y})\s*[/.]\s*(?P<m>{_M})\s*-\s*(?P<m2>{_M})(?!\d)")
# "CD-Action 2024.13", "Polityka 2024.47": past 12 it is the issue of that year, not a month
_YEAR_NO = re.compile(rf"^(?P<y>{_Y})\s*[./]\s*(?P<n>\d{{2,3}})(?!\d)")
_YEAR_UNDERSCORE_MONTH = re.compile(r"(?<!\d)((?:19|20)\d\d)_(0?[1-9]|1[0-2])(?!\d)")
ISO_DAY = re.compile(r"^(?:19|20)\d\d-\d\d-\d\d$")  # a number that is a cover date (a dated weekly)
# a volume and an issue number: "Title Vol. 1 No. 1", "Title Volume 01 Number 01", "TitleVolume01Number01",
# "Title v01n01". A "Volume"/"Vol" glued to the title only after a lower-case letter (a CamelCase name); a single
# "v" / "n" only next to digits and after a separator.
_VOL_NO = re.compile(
    r"^(?P<t>.*?[A-Za-zÀ-ž].*?)"
    r"(?:[\s.,-]+(?i:vol(?:ume)?\.?|v(?=\d))|(?<=[a-zà-ž])(?:Volume|Vol\.?))"
    r"\s*(?P<v>\d{1,3})(?!\d)"
    r"[\s.,-]*(?:(?i:number|no\.?|nr\.?|issue)|(?i:n)(?=\d)|#)\s*(?P<n>\d{1,4})(?!\d)(?P<r>.*)$")


def _number(text: str) -> str:
    return str(int(text)) if text.isdecimal() else text


def _date_match(text: str) -> tuple[re.Match, str, int, int] | None:
    """A full cover date at the start of ``text``: (match, number "YYYY-MM-DD", year, month), a real day only."""
    from datetime import date

    m = _FULL_YMD.match(text) or _FULL_DMY.match(text)
    if not m:
        return None
    y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
    try:
        date(y, mo, d)
    except ValueError:
        return None
    return m, f"{y:04d}-{mo:02d}-{d:02d}", y, mo


def _double(m: re.Match) -> str | None:
    """"7-8" for a double issue (the second month after the first), else None."""
    a, b = int(m.group("m")), int(m.group("m2"))
    return f"{a}-{b}" if b > a else None


def _year_no(m: re.Match) -> str | None:
    n = int(m.group("n"))
    return str(n) if n > 12 else None


def _volume_issue(clean: str, meta_year: int | None) -> Guess | None:
    """"<Title> Vol. N No. N" and its spellings (``_VOL_NO``): volume + issue number, never a special. Only here is a
    CamelCase title split into words ("AmazingStoriesVolume01Number01" -> "Amazing Stories")."""
    m = _VOL_NO.match(clean)
    if not m:
        return None
    title = m.group("t").strip(" ,.-_")
    if " " not in title:
        title = re.sub(r"(?<=[a-zà-ž])(?=[A-ZÀ-Ž])", " ", title)
    title = canonical_title(title)
    if not title or not re.search(r"[A-Za-zÀ-ž]", title):
        return None
    rest = m.group("r") or ""
    year, month = _date_of(rest)
    kind, extra = _rest_kind(rest)
    return Guess(title, _number(m.group("n")), year or meta_year, month, extra if kind == "issue" else None, False,
                 "name", int(m.group("v")))


def _date_of(text: str) -> tuple[int | None, int | None]:
    """(year, month) from "(2024-05)", "[2023, 5nd edition]", "05/2024", "2024.05" or a bare year in ``text``."""
    m = _BRACKET_DATE.search(text)
    if m:
        return int(m.group("y")), int(m.group("m")) if m.group("m") else None
    for pattern in (_DATE_MY, _DATE_YM):
        for start in [0, *[i + 1 for i, ch in enumerate(text) if ch in " ([_-"]]:
            found = pattern.match(text[start:])
            if found:
                return int(found.group("y")), int(found.group("m"))
    m = _YEAR.search(text)
    return (int(m.group(1)), None) if m else (None, None)


def _rest_kind(rest: str) -> tuple[str, str | None]:
    """What follows an issue number: ("issue", topic) for nothing, a date, brackets or " - topic"; ("special", title)
    for words straight after it ("Retro Gamer 100 Games to Play Before You Die")."""
    bare = _BRACKET_DATE.sub(" ", rest)
    bare = re.sub(r"[\[(][^)\]]*[)\]]", " ", bare).strip()
    bare = re.sub(r"^(?:[/._-]\s*(?:19|20)\d\d\b)", "", bare).strip()
    bare = re.sub(r"(?i)\b(?:epub|pdf|mobi|azw3|cbz|cbr|hq|web|digital|true pdf|pl|eng?)\b", " ", bare).strip()
    bare = re.sub(r"(?<!\d)(?:19|20)\d\d(?!\d)", " ", bare).strip(" -_.,")
    bare = re.sub(r"(?i)^(?:uk|usa?)\b|\b(?:uk|usa?)$", " ", bare).strip(" -_.,")  # "187 UK 2018"
    if not bare:
        return "issue", None
    if re.match(r"^\s*[-–:|]\s*", rest.lstrip()) or rest.lstrip().startswith(("-", "–", ":")):
        return "issue", _nice(bare) or None
    if re.match(r"^[A-Za-zÀ-ž]", bare):
        return "special", bare
    return "issue", None


# --- the parser ------------------------------------------------------------------------------------------------

# a cover date or year in brackets from the 19th century ("Weekly 001 (1857-01-03)"): the patterns above start at
# 1900 (1970 for a bare year); read only as a new form (``parse`` ``new_forms``)
_OLD_BRACKET_DATE = re.compile(r"[(\[]\s*(?P<y>18\d\d)(?:\s*[-/.]\s*(?P<m>0?[1-9]|1[0-2])(?:\s*[-/.]\s*\d{1,2})?)?\s*[)\]]")
OLD_YEAR_FOLDER = re.compile(r"(?:18|19|20)\d\d")


# month names (English, Polish) before a year: "August 2023", "sierpień 2023", "16 November 2024", "July-August 2024"
_MONTHS = {name: i for i, names in enumerate((
    "january jan styczen stycznia", "february feb luty lutego", "march mar marzec marca", "april apr kwiecien kwietnia",
    "may maj maja", "june jun czerwiec czerwca", "july jul lipiec lipca", "august aug sierpien sierpnia",
    "september sept sep wrzesien wrzesnia", "october oct pazdziernik pazdziernika", "november nov listopad listopada",
    "december dec grudzien grudnia"), 1) for name in names.split()}
_MONTH = "(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b\.?"
_NAMED_DATE = re.compile(rf"(?<![0-9a-z])(?:(?P<d>{_D})\s+)?(?P<m>{_MONTH})(?:\s*[-/–]\s*(?P<m2>{_MONTH}))?[\s,]*"
                         rf"(?P<y>{_Y})(?!\d)")
_LONE_MONTH = re.compile(rf"^(?P<m>{_MONTH})$")
_TAIL_DATE = re.compile(rf"(?<=[-–,])\s*(?P<m>{_M})\s+(?P<y>{_Y})\s*$")  # "... Collection - 06 2019"
_SEASON = re.compile(rf"^(?P<s>spring|summer|autumn|fall|winter|wiosna|lato|jesie[nń]|zima)[\s,]*(?P<y>{_Y})$", re.I)
# the edition of a country between the title and the number ("Example Gamer UK 187"): only before a number, a date or
# a dash; a two-letter code that is also a word only in capitals
_REGION = re.compile(r"^(?:(?i:uk|usa?|pl|polska|deutschland|france|italia|españa|australia|canada|international)"
                     r"|DE|FR|IT|ES|NL|AU|CA|IN|IE|NZ)(?i:\s+edition)?\s*[-–,.:#]*\s*"
                     r"(?=\d|\(\d|[-–]|(?i:issue|nr|no\.|numer|vol)|$)")
# "<title>-<publisher>-2018_04": one word glued between the title and the cover date says who made the file
_GLUED_WORD = re.compile(rf"^-(?P<w>[^\W\d_]+)-(?={_Y}\s*[/._-]\s*{_M}(?!\d))")
_NO_AUTHOR = re.compile(r"\s+-\s+(?:autor\s+)?(?:nieznany|unknown(?:\s+author)?)\s*$", re.I)  # an e-book program's filler
_ORDINAL = r"(?:\d{1,2}(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
_EDITION = re.compile(rf"[\s,–-]*[(\[]?\b(?P<e>{_ORDINAL}|revised|updated)\s+(?:revised\s+)?edition\b[)\]]?", re.I)
_YEAR_TAIL = re.compile(r"(?<!\bof)(?<!\bin)(?<!roku)(?<!\bz)[\s,–-]+(?:19[7-9]|20[0-3])\d\s*$", re.I)


def _named_dates(clean: str) -> str:
    """Dates with a month's name in the forms the patterns read: "August 2023" -> "(2023-08)", "16 November 2024" ->
    "2024-11-16", "July-August 2024" -> "07-08/2024"; also a last "- 06 2019"."""
    folded, clean = _folded(clean)
    out, at = [], 0
    for m in _NAMED_DATE.finditer(folded):
        first = _MONTHS[m.group("m").rstrip(".")]
        if m.group("d"):
            text = f"{m.group('y')}-{first:02d}-{int(m.group('d')):02d}"
        elif m.group("m2"):
            text = f"{first:02d}-{_MONTHS[m.group('m2').rstrip('.')]:02d}/{m.group('y')}"
        else:
            text = f"({m.group('y')}-{first:02d})"
        out += [clean[at:m.start()], text]
        at = m.end()
    clean = re.sub(r"[(\[]\s*(\(\d{4}-\d\d\))\s*[)\]]", r"\1", "".join([*out, clean[at:]]))  # "(May 2024)"
    return _TAIL_DATE.sub(lambda m: f" ({m.group('y')}-{int(m.group('m')):02d})", clean)


def _take_edition(text: str) -> tuple[str, str | None]:
    """A bookazine's edition out of its name: "The Book of X - 7th Edition" -> ("The Book of X", "7th Edition");
    the ordinal is written right ("5nd" -> "5th")."""
    m = _EDITION.search(text)
    if not m:
        return text, None
    word = m.group("e").lower()
    if word[0].isdecimal():
        n = int(re.match(r"\d+", word).group(0))
        word = f"{n}{'th' if n % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"
    else:
        word = word.capitalize()
    return f"{text[:m.start()]} {text[m.end():]}".strip(), f"{word} Edition"


_LEAD_WORDS = re.compile(r"^(?:special(?:\s+edition)?|bookazine|wydanie\s+specjalne|numer\s+specjalny|presents)\b[\s:–-]*", re.I)
_TAIL_WORDS = re.compile(r"[\s:–-]*\b(?:special(?:\s+edition)?|bookazine|wydanie\s+specjalne|numer\s+specjalny)$", re.I)


def _special(k: Known, text: str, meta_year: int | None, meta: str = "title") -> Guess:
    """A special of the title ``k`` from what is left of the name: the topic without its date, edition and the words
    that only say "special" ("Presents - The Pocket Collection (2023-08)" -> "The Pocket Collection", 2023-08)."""
    dated = _BRACKET_DATE.search(text)
    year, _month = _date_of(text)
    month = int(dated.group("m")) if dated and dated.group("m") else None
    _, edition = _take_edition(text)
    text = re.sub(r"[\[(][^)\]]*[)\]]", " ", _BRACKET_DATE.sub(" ", text))
    text, _ = _take_edition(text)
    text = re.sub(r"\s+", " ", text).strip(" -–_.,:")
    text = re.sub(r"^(?:19[7-9]|20[0-3])\d\s+(?=\D)", "", _YEAR_TAIL.sub("", text)).strip(" -–_.,:")
    topic = text
    for words in (_LEAD_WORDS, _TAIL_WORDS):
        topic = words.sub("", topic).strip(" -–_.,:")
    if not re.search(r"[^\W\d_]", topic):
        topic = text if topic else ""  # "Special 3/2024": the words name it; "Special" alone: no topic
    topic = re.sub(r"(?i)\b(about|of|to|for|o|do)\s+[-–]\s+", r"\1 ", topic)  # "Need To Know About - X"
    return Guess(k.title, None, year or meta_year, month, _nice(topic) or None, True, meta, edition=edition,
                 always=k.always)


def _placed(clean: str, start: int, k: Known) -> str | None:
    """Where a known title stands in a name: "start", "part" (after a dash, a colon or a bracket) or "inside" (a
    title of several words in the middle); None: no place for this title (one word in the middle of others, a library
    title anywhere but at the start)."""
    before = clean[:start].rstrip()
    if before.strip("[( ").lower() in ("", "the"):
        return "start"
    if k.own and not k.always and _squash(k.title) not in {_squash(x.title) for x in known_titles()}:
        return None
    if before[-1] in "–—|:([/" or (before[-1] == "-" and (clean[start - 1] == " " or " " not in before)):
        return "part"
    return None if _one_word(k.title) else "inside"


def _known_special(k: Known, clean: str, m: re.Match, place: str, after: str, meta_year: int | None, *,
                   special_words: bool, generic: bool, sure: bool) -> Guess | None:
    """The name holds a known title without a number or a date: a special when it says so, or when the title alone is
    enough (``Known.always``; a title of the user's library; ``sure``: the file is known to be a magazine)."""
    words = after.strip(" -–_.,:")
    if place == "start":
        if season := _SEASON.match(words):
            return Guess(k.title, None, int(season.group("y")), None, _nice(season.group("s")), False, "title",
                         always=k.always)
        strong = k.always or sure
        if (lone := _LONE_MONTH.match(fold(words))) and (strong or k.own):
            month = _MONTHS[lone.group("m").rstrip(".")]
            return Guess(k.title, str(month), meta_year, month, None, False, "title", always=k.always)
        if re.fullmatch(r"[(\[]?(?:19[7-9]|20[0-3])\d[)\]]?", words):
            return Guess(k.title, None, int(words.strip("()[]")), None, None, False, "title",
                         always=k.always) if strong or k.own else None
        if not re.search(r"[^\W\d_]", words):
            return None  # the title alone
        if strong or (generic and k.own and not _one_word(k.title) and not _NOT_A_SPECIAL.search(words)):
            return _special(k, after, meta_year)
    if not special_words or place == "inside":
        return None
    if _CLEAR_SPECIAL.search(clean) or (place == "start" and _EXTRA.search(words)) \
            or (k.always and SPECIAL_WORDS.search(clean)):
        return _special(k, after if place == "start" else f"{clean[:m.start()].rstrip(' ([')} {after.rstrip(' )]')}",
                        meta_year)
    return None


def parse(text: str | None, *, generic: bool = False, bare: bool = False, known: str | None = None,
          meta_year: int | None = None, special_words: bool = True, new_forms: bool = True,
          own: tuple[Known, ...] = (), sure: bool = False, pictures: bool | None = None) -> Guess | None:
    """``_parse`` (below); a new form: a 19th-century cover date in brackets is the issue's year and month, over a
    year found inside the file (``meta_year``: a PDF's creation date is no cover date). A name without a known title
    has to say more than a comic's or a book's does (``_says_periodical``; ``pictures``: the file has no text on its
    pages, None: not known)."""
    guess = _parse(text, generic=generic, bare=bare, known=known, meta_year=meta_year, special_words=special_words,
                   new_forms=new_forms, own=own, sure=sure)
    if guess is not None and new_forms and (guess.year is None or guess.year == meta_year) \
            and (old := _OLD_BRACKET_DATE.search(str(text)[:TEXT_MAX])):
        guess.year = int(old.group("y"))
        guess.month = int(old.group("m")) if old.group("m") else None
    if guess is not None and guess.why == "name" and not (bare or sure) \
            and not _says_periodical(guess, str(text)[:TEXT_MAX], meta_year, pictures):
        return None
    return guess


def _says_periodical(guess: Guess, text: str, meta_year: int | None, pictures: bool | None) -> bool:
    """Whether a name without a known title is an issue's rather than a comic's, a book's or a document's: a volume
    and a number, a cover date, "nr 7" with a year. "nr 7" alone ("Room No. 13") and "#7" (a comic, a book's place in
    its cycle) only after a title that says it is a periodical, and "#7" never in a file of pictures. A title cut
    inside a bracket ("The Last Moon (Star Saga") is none."""
    if any(guess.title.count(a) != guess.title.count(b) for a, b in ("()", "[]")):
        return False
    if guess.volume is not None:
        return True
    if re.search(r"#\s*\d", text):
        return not pictures and _periodical(guess.title)
    return bool(guess.year and guess.year != meta_year) or guess.month is not None or _periodical(guess.title)


def _parse(text: str | None, *, generic: bool = False, bare: bool = False, known: str | None = None,
           meta_year: int | None = None, special_words: bool = True, new_forms: bool = True,
           own: tuple[Known, ...] = (), sure: bool = False) -> Guess | None:
    """A magazine issue (or special) named by ``text`` (a file stem or an embedded title), or None.

    * a short code (``magazine_titles.json``): "lm249", "lm249_epub" -> Linux Magazine 249;
    * a known title (``known_titles``, any spelling; ``own``: the user's library; ``known`` adds one, e.g. the
      library folder) followed by an issue number ("Retro Gamer 245", "Retro_Gamer_UK_187_2018") or a cover date
      ("CHIP 05/2024", "CHIP May 2024"); words straight after the number make a special ("Retro Gamer 100 Games to
      Play Before You Die"); a known title with a special word and no number is a special too ("... - RETROGAMER
      SPECIAL"); a title marked "always", or one of ``own`` in two words or more, with any other words
      (``_known_special``);
    * ``generic`` (e-books and PDFs outside the comic folders): "<Title> nr 249", "<Title> Issue 12",
      "<Title> 05/2024", "<Title> Magazine 76";
    * ``bare`` (the intake folder: everything is a magazine): also "<Title> 249".
    ``sure``: the file is a magazine whatever its name says (the intake folder, the AI's answer, the user's library
    pick): a known title with any words is its special. ``special_words`` off (comic archives): a known title needs a
    number or a date ("Daredevil by Chip Zdarsky Special" is a comic) unless it is "always" one. Never a title alone,
    an edition ("Wydanie II") or a volume. ``new_forms`` off: a file already in a library is read as it was when it
    came in."""
    if not text:
        return None
    raw = str(text)[:TEXT_MAX].strip()  # an embedded title can be megabytes (patterns backtrack)
    if is_site_tag(raw) and not (new_forms and " " in raw):
        return None
    from .data_lists import shipped

    code = re.fullmatch(r"(?i)(?P<code>[a-z]{2,4})[ _-]?(?P<n>\d{2,4})(?:[ _.-]+(?:epub|pdf|mobi|azw3|cbz|pl|en|hq|web))*",
                        raw)
    if code and (coded := shipped("magazine_titles").codes.get(code.group("code").lower())):
        return Guess(coded, _number(code.group("n")), meta_year, None, None, False, "code")
    # ("wydawca-motomagazyn-2012_01" must not be filed as number 2012): an underscore between a year and a
    # month is a date separator, not a space, so "2012_01" reads as the cover date 2012.01 below
    raw = _YEAR_UNDERSCORE_MONTH.sub(r"\1.\2", raw)
    clean = _strip_noise(raw.replace("_", " "))
    if new_forms and (generic or bare or sure or any(k.always for k in known_titles())):
        clean = _named_dates(_NO_AUTHOR.sub("", clean))
    if not clean:
        return None
    folded, clean = _folded(clean)
    if new_forms and (generic or bare) and (vol := _volume_issue(clean, meta_year)) is not None:
        return vol
    titles = list(known_titles(own))
    if known and canonical_title(known):
        titles.insert(0, Known(canonical_title(known), any(k.always and _squash(k.title) == _squash(known) for k in titles)))
    for k in titles:
        title = k.title
        for m in _title_pattern(title).finditer(folded):
            place = "start" if not new_forms else "part" if known and k is titles[0] and m.start() \
                else _placed(clean, m.start(), k)
            supplement = new_forms and _SUPPLEMENT.search(clean[:m.start()])
            if place is None and not (supplement and clean[:m.start()].rstrip().endswith(supplement.group(0))):
                continue
            after = clean[m.end():].lstrip(" _-,.:#")
            if new_forms:
                if " -- " in clean[:m.start()]:  # "<Book> -- <Title>, 2, 2025 -- ...": the title is the book's maker
                    if not (k.always or sure):
                        continue
                    year, _ = _date_of(clean[m.end():])
                    return replace(_special(k, clean.split(" -- ")[0], meta_year), year=year or meta_year)
                if (glued := _GLUED_WORD.match(clean[m.end():])) \
                        and not (_EXTRA.search(glued.group("w")) or _CLEAR_SPECIAL.search(glued.group("w"))):
                    after = clean[m.end() + glued.end():]
                if supplement:
                    if not (special_words or bare):
                        return None
                    year, month = _date_of(clean)
                    return Guess(title, None, year or meta_year, month, _nice(clean) or None, True, "title")
                after = _REGION.sub("", after).lstrip(" _-,.:#")
                if (named := _BRACKET_DATE.match(after)) and named.group("m"):  # "<Title> May 2024", "(2024-05)"
                    kind, extra = _rest_kind(after[named.end():])
                    return Guess(title, _number(named.group("m")), int(named.group("y")), int(named.group("m")),
                                 extra if kind == "issue" else None, False, "title", always=k.always)
            if (full := _date_match(after)) is not None:
                kind, extra = _rest_kind(after[full[0].end():])
                return Guess(title, full[1], full[2], full[3], extra if kind == "issue" else None, False, "title",
                             always=k.always)
            if (dbl := _DOUBLE_MY.match(after) or _DOUBLE_YM.match(after)) and (pair := _double(dbl)):
                kind, extra = _rest_kind(after[dbl.end():])
                return Guess(title, pair, int(dbl.group("y")), int(dbl.group("m")),
                             extra if kind == "issue" else None, False, "title", always=k.always)
            if (yn := _YEAR_NO.match(after)) and (n := _year_no(yn)):
                kind, extra = _rest_kind(after[yn.end():])
                return Guess(title, n, int(yn.group("y")), None, extra if kind == "issue" else None, False, "title",
                             always=k.always)
            if (date := _DATE_MY.match(after) or _DATE_YM.match(after)):
                rest = after[date.end():]
                kind, extra = _rest_kind(rest)
                return Guess(title, _number(date.group("m")), int(date.group("y")), int(date.group("m")),
                             extra if kind == "issue" else None, False, "title", always=k.always)
            if new_forms:
                after = re.sub(r"(?i)^(issue|numer|nr|no)\.(?=\d)", r"\1 ", after)  # "Issue.187.2018"
            num = _NUMBER.match(after)
            ordinal = num and re.match(r"^\s*(?:st|nd|rd|th)\b", after[num.end():], re.I)
            if num and new_forms and not ordinal and _YEAR.fullmatch(num.group("n")) \
                    and num.start("n") == 0:  # a year is no issue number: "<Title> 2023", "<Title> 2012 05", "<Title> 2023 Annual"
                pair = re.fullmatch(r"\s+(\d{1,3})", after[num.end():])
                if pair:
                    n = int(pair.group(1))
                    return Guess(title, str(n), int(num.group("n")), n if len(pair.group(1)) == 2 and 1 <= n <= 12 else None,
                                 None, False, "title", always=k.always)
                num = None
            if num and not ordinal:
                rest = after[num.end():]
                year, month = _date_of(rest)
                kind, extra = _rest_kind(rest)
                if kind == "special" and new_forms and (dated := _ISSUE_YEAR.match(rest)) \
                        and not (_CLEAR_SPECIAL.search(rest) or _EXTRA.search(rest[dated.end():].strip())):
                    # a number and its year name the issue: words after them are the sharer's, a " - topic" is not
                    tail = rest[dated.end():]
                    kind, extra = "issue", _nice(tail.strip(" -–:")) or None if re.match(r"\s+[-–:]\s", tail) else None
                if kind == "special":
                    if new_forms and num.start("n") > 0:  # "Issue 187 The Pocket Years": the number is said
                        return Guess(title, _number(num.group("n")), year or meta_year, month, _nice(extra), False,
                                     "title", always=k.always)
                    if new_forms:
                        return _special(k, after, meta_year)
                    special = _nice(f"{num.group('n')} {extra}")
                    return Guess(title, None, year or meta_year, None, special, True, "title")
                return Guess(title, _number(num.group("n")), year or meta_year, month, extra, False, "title",
                             always=k.always)
            if new_forms:
                found = _known_special(k, clean, m, place, after, meta_year, special_words=special_words,
                                       generic=generic, sure=sure or bare)
                if found is not None:
                    return found
            elif special_words and SPECIAL_WORDS.search(clean):
                rest = (clean[:m.start()] + " " + clean[m.end():])
                rest = SPECIAL_WORDS.sub(" ", rest)
                year, _month = _date_of(rest)
                rest = _BRACKET_DATE.sub(" ", rest)
                rest = re.sub(r"[\[(][^)\]]*[)\]]", " ", rest)
                return Guess(title, None, year or meta_year, None, _nice(rest) or None, True, "title")
    if not (generic or bare):
        return None
    sep = r"[/.-]" if bare else r"[/.]"  # a dash between date parts only in the intake folder ("Report 2023-11")
    patterns = [
        r"^(?P<t>.+?)[\s,.-]+(?:nr\.?|numer|issue|no\.|#)\s*(?P<n>\d{1,4})(?!\d)(?P<r>.*)$",
        # 0.90: a full cover date (a dated weekly), a double issue, before the month alone
        rf"^(?P<t>.+?)[\s,_-]+(?P<full>{_Y}(?P<s>{sep}){_M}(?P=s){_D}|{_D}(?P<s2>{sep}){_M}(?P=s2){_Y})(?!\d)(?P<r>.*)$",
        rf"^(?P<t>.+?)[\s,_-]+(?P<m>{_M})\s*-\s*(?P<m2>{_M})\s*/\s*(?P<y>{_Y})(?!\d)(?P<r>.*)$",
        rf"^(?P<t>.+?)[\s,_-]+(?P<y>{_Y})\s*[/.]\s*(?P<m>{_M})\s*-\s*(?P<m2>{_M})(?!\d)(?P<r>.*)$",
        r"^(?P<t>.+?)[\s,-]+(?P<m>0?[1-9]|1[0-2])\s*[/.-]\s*(?P<y>(?:19|20)\d\d)(?!\d)(?P<r>.*)$",
        # "GameOn 2025.12", "CHIP 2024/05"; a dash only in the intake folder ("Report 2023-11")
        r"^(?P<t>.+?)[\s,_-]+(?P<y>(?:19|20)\d\d)\s*" + (r"[/._-]" if bare else r"[/.]")
        + r"\s*(?P<m>0?[1-9]|1[0-2])(?!\d)(?P<r>.*)$",
        r"^(?P<t>.*\b(?:magazine|magazyn)\b)[\s,.-]+(?P<n>\d{1,4})(?!\d)(?P<r>.*)$",
    ]
    if bare:
        # 0.90: "CD-Action 2024.13", "Polityka 2024.47": the year and the issue (past 12: no month)
        patterns.append(rf"^(?P<t>.+?)[\s,_-]+(?P<y>{_Y})\s*[./]\s*(?P<yn>\d{{2,3}})(?!\d)(?P<r>.*)$")
        patterns.append(r"^(?P<t>.+?)[\s_-]+(?P<n>\d{1,4})(?!\d)(?P<r>.*)$")
    for pattern in patterns:
        m = re.match(pattern, clean, re.I)
        if not m:
            continue
        title = canonical_title(re.sub(r"[\s,.-]+$", "", m.group("t")))
        if not title or not re.search(r"[A-Za-zÀ-ž]", title):
            continue
        groups = m.groupdict()
        if new_forms and not bare and _SUPPLEMENT.search(m.group("t")):
            return None  # "dodatek do ... nr 1": what came with something, no periodical
        if new_forms and groups.get("n") and not groups.get("y"):
            if re.match(r"\s*(?:st|nd|rd|th)\b", groups.get("r") or "", re.I):
                continue  # "... 1st Edition"
            if pattern is patterns[-1] and bare and _YEAR.fullmatch(groups["n"]) \
                    and _rest_kind(groups.get("r") or "") == ("issue", None):
                return Guess(title, None, int(groups["n"]), None, None, False, "name")  # "<Title> 2023"
        dated = bool(groups.get("full") or groups.get("y")) and not groups.get("yn")
        if dated and not bare and not _only_a_date(m.group("t"), groups.get("r") or ""):
            continue  # 0.90: "Windows 11 2024.05 poradnik", "ISO 9001 2015.09" in Dump/Books: no magazine
        if groups.get("full"):
            found = _date_match(groups["full"])
            if found is None:
                continue
            kind, extra = _rest_kind(groups.get("r") or "")
            return Guess(title, found[1], found[2], found[3], extra if kind == "issue" else None, False, "name")
        if groups.get("m2"):
            pair = _double(m)
            if pair is None:
                continue
            kind, extra = _rest_kind(groups.get("r") or "")
            return Guess(title, pair, int(groups["y"]), int(groups["m"]), extra if kind == "issue" else None,
                         False, "name")
        if groups.get("yn"):
            n = str(int(groups["yn"]))
            if int(n) <= 12:
                continue
            kind, extra = _rest_kind(groups.get("r") or "")
            return Guess(title, n, int(groups["y"]), None, extra if kind == "issue" else None, False, "name")
        if groups.get("y"):
            kind, extra = _rest_kind(groups.get("r") or "")
            return Guess(title, _number(groups["m"]), int(groups["y"]), int(groups["m"]),
                         extra if kind == "issue" else None, False, "name")
        rest = groups.get("r") or ""
        year, month = _date_of(rest)
        kind, extra = _rest_kind(rest)
        if kind == "special":
            if not bare:
                continue  # "<Title> nr 3 Something" outside the intake: too vague to call it a special
            return Guess(title, None, year or meta_year, None, _nice(f"{groups['n']} {extra}"), True, "name")
        return Guess(title, _number(groups["n"]), year or meta_year, month, extra, False, "name")
    return None


def _only_a_date(title: str, rest: str) -> bool:
    """0.90: outside the intake folder a name with only a cover date is an issue when nothing but noise
    follows the date (a file type, a bracket, a year) and the title does not end in a number ("Windows 11 2024.05
    poradnik", "Python 3.12 2024.01 Guide", "ISO 9001 2015.09" are books). A known title (``TITLES``) is read
    before this and needs neither."""
    if re.search(r"(?:^|[\s_-])[\d.]+$", title.strip(" ,_-")):
        return False
    return _rest_kind(rest) == ("issue", None)


def detect(comic: Comic, *, generic: bool = True, sure: bool = False, pictures: bool | None = None) -> Guess | None:
    """A Dump file that looks like a magazine issue: its name first (the original one when the app renamed it),
    then the title embedded in the file ("LinuxMagazine nr 249 4LM0249"; a site tag like "downmagaz.net" is
    noise). ``generic``: the looser name patterns, for e-books and PDFs only; a comic archive (``COMIC_ARCHIVES``)
    never has them, neither for its name nor for its embedded title: only a title of the list or of the user's
    Magazines library, with a number or a date, makes it an issue.
    ``pictures``: a PDF whose pages have no text (None: not known): "#7" is a comic's number there. ``sure``: the file
    is a magazine whatever its name says (``named``)."""
    from .books import file_stem

    year = comic.year
    generic = generic and (sure or (comic.file_ext or "").lower() not in COMIC_ARCHIVES)
    own = library_titles(object_session(comic))
    stems = [file_stem(n) for n in dict.fromkeys(n for n in (comic.original_name, comic.file_name) if n)]
    for stem in stems:
        guess = parse(stem, generic=generic, bare=sure, sure=sure, meta_year=year, special_words=generic, own=own,
                      pictures=pictures)
        if guess is not None:
            return guess
    for meta in dict.fromkeys(v for v in (comic.title, comic.series_name) if v):
        guess = parse(meta, generic=generic, sure=sure, meta_year=year, special_words=generic, own=own,
                      pictures=pictures)
        if guess is not None:
            if guess.year in (None, year) and (said := next((y for y, _ in map(_date_of, stems) if y), None)):
                guess.year = said  # the year in the file's name over the one inside the file
            guess.why = "metadata"
            return guess
    return None


def issue_name(name: str, *, pictures: bool | None = None) -> bool:
    """A file's name alone looks like an issue's (``kind_evidence``: a hint, never enough alone). The extension and
    ``pictures`` (a PDF without text on its pages) count as in ``detect``."""
    from .books import file_ext, file_stem

    generic = file_ext(name) not in COMIC_ARCHIVES
    return parse(file_stem(name), generic=generic, special_words=generic, pictures=pictures) is not None


def by_title(guess: Guess | None) -> bool:
    """The name holds a known title or code (not only "<something> nr 3")."""
    return guess is not None and guess.why in ("title", "code")


def named(comic: Comic) -> Guess:
    """The issue or special of a file that is a magazine for another reason (the AI's answer, the votes, the user's
    library pick) and whose name matched nothing on its own: a known title with any words after it is its special,
    else the name as it is (its date and number taken out)."""
    from .books import file_stem

    guess = detect(comic, sure=True)
    if guess is not None:
        return guess
    name = next((v for v in (comic.title, comic.series_name) if v and not is_site_tag(v)), None)
    return Guess(canonical_title(name) or _nice(_strip_noise(file_stem(comic.file_name))) or comic.file_name,
                 year=comic.year)


# --- where magazines live -----------------------------------------------------------------------------------------

def magazine_library(db: Session) -> Library | None:
    """The first switched-on Magazines library (the one the Dump proposes), or None."""
    return db.scalar(select(Library).where(Library.kind == KIND_MAGAZINE, Library.is_dump.is_(False),
                                           Library.enabled.is_(True)).order_by(Library.sort_order, Library.id))


def add_magazines_library(db: Session, path: Path) -> bool:
    """Installs made before magazines get a "Magazines" library (one-time startup pass, like Audiobooks and Videos).
    A folder the user made already (magazines, Magazyny, Czasopisma, Gazety) is used as it is; nothing is added when a
    magazine library exists or the folder belongs to another library."""
    from .library import existing_folder

    if db.scalar(select(Library.id).where(Library.kind == KIND_MAGAZINE).limit(1)) is not None:
        return False
    path = existing_folder(path.parent, path.name, *LIBRARY_FOLDERS) or path
    if db.scalar(select(Library.id).where(Library.path == str(path)).limit(1)) is not None:
        return False
    last = db.scalar(select(func.max(Library.sort_order)).where(Library.is_dump.is_(False))) or 0
    db.add(Library(name="Magazines", path=str(path), kind=KIND_MAGAZINE, sort_order=last + 1))
    db.flush()
    return True


def _rel_parts(library: Library | None, path: Path) -> tuple[str, ...]:
    if library is None:
        return ()
    try:
        return Path(path).relative_to(library.path).parts
    except ValueError:
        return ()


def in_dump_area(library: Library | None, path: Path) -> bool:
    """A file inside ``Dump/Magazines`` (any of ``DUMP_FOLDERS``)."""
    parts = _rel_parts(library, path) if library is not None and library.is_dump else ()
    return len(parts) > 1 and parts[0].lower() in DUMP_FOLDERS


def applies(library: Library | None, path: Path) -> bool:
    """A file read as a magazine: in a Magazines library or in ``Dump/Magazines``."""
    if library is None:
        return False
    return (library.kind == KIND_MAGAZINE and not library.is_dump) or in_dump_area(library, path)


def is_magazine(comic: Comic) -> bool:
    return comic.library is not None and applies(comic.library, Path(comic.path))


def series_of(db: Session, library: Library, key: str) -> Series | None:
    """One series per magazine title (never runs by start year): the library's series of that key, the plain key
    first, else the oldest series of a run key (made by hand or by an older version)."""
    rows = list(db.scalars(select(Series).where(Series.library_id == library.id,
                                                (Series.key == key) | Series.key.like(key + "@%"))))
    if not rows:
        return None
    return min(rows, key=lambda s: (s.key != key, s.year or 9999, s.id))


# --- scanning -----------------------------------------------------------------------------------------------------

def _layout_guess(library: Library, path: Path, new_forms: bool = True) -> Guess | None:
    """A library file named by ``destination``: "<Title>/<Year>/<Title> <NNN> (<YYYY-MM>).ext",
    "<Title>/Specials/<Title> - <special> (<YYYY>).ext", "<Title>/<Title> <NNN>.ext"; else the folder's title with
    whatever the name tells (``parse`` with the folder as a known title)."""
    from .books import file_stem

    parts = _rel_parts(library, path)
    stem = file_stem(path.name)
    folder_title = parts[0] if len(parts) >= 2 else None
    special_dir = len(parts) >= 3 and parts[-2].lower() in SPECIAL_DIRS
    if folder_title:
        title = canonical_title(folder_title) or folder_title
        rest = stem
        if fold(rest).startswith(fold(title)):
            rest = rest[len(title):]
        elif fold(rest).startswith(fold(folder_title)):
            rest = rest[len(folder_title):]
        else:
            rest = None
        if rest is not None:
            if special_dir:
                body = rest.strip(" -_")
                year, _m = _date_of(body)
                body = _BRACKET_DATE.sub(" ", body).strip(" -_")
                return Guess(title, None, year, None, body or None, True, "folder")
            # 0.90: "007-008" (a double issue), "(2024-11-16)" (a dated weekly) read back too
            m = re.fullmatch(r"\s*(?P<n>\d{1,3}-\d{1,3}(?!\d)|\d{1,4})?\s*(?:\((?P<y>(?:19|20)\d\d)(?:-(?P<m>\d{1,2})"
                             r"(?:-(?P<d>\d{1,2}))?)?\))?\s*(?:-\s*(?P<t>.+))?", rest)
            if m and (m.group("n") or m.group("y")):
                number = "-".join(_number(p) for p in m.group("n").split("-")) if m.group("n") else None
                if m.group("d") and not number and m.group("m"):
                    found = _date_match(f"{m.group('y')}-{m.group('m')}-{m.group('d')}")
                    number = found[1] if found else None
                return Guess(title, number,
                             int(m.group("y")) if m.group("y") else None,
                             int(m.group("m")) if m.group("m") else None, (m.group("t") or "").strip() or None,
                             False, "folder")
        guess = parse(stem, generic=True, bare=True, known=title, new_forms=new_forms)
        if guess is not None and _squash(guess.title) != _squash(title):
            guess.title = title  # the folder names the magazine
        if guess is None:
            guess = Guess(title, None, None, None, _nice(stem) if special_dir else None, special_dir, "folder")
        if special_dir:
            guess.special, guess.number = True, None
        if guess.year is None and len(parts) >= 3 \
                and re.fullmatch(OLD_YEAR_FOLDER if new_forms else r"(?:19|20)\d\d", parts[-2]):
            guess.year = int(parts[-2])
        return guess
    return parse(stem, generic=True, bare=True, new_forms=new_forms)


def scan_guess(library: Library, path: Path, meta_title: str | None, meta_year: int | None,
               new_forms: bool = True) -> Guess | None:
    """What the scanner files a magazine under: the library layout or the name (``_layout_guess``; in
    ``Dump/Magazines`` the subfolder is the title: "Dump/Magazines/<Title>/file"), then the embedded title."""
    from .books import file_stem

    if library.is_dump:
        parts = _rel_parts(library, path)
        folder = parts[1] if len(parts) >= 3 else None
        own = library_titles(object_session(library))
        guess = parse(file_stem(path.name), generic=True, bare=True, known=folder, meta_year=meta_year, own=own)
        if guess is None and meta_title:
            guess = parse(meta_title, generic=True, bare=True, known=folder, meta_year=meta_year, own=own)
        if guess is None and folder:
            guess = Guess(canonical_title(folder) or folder, None, meta_year, None, None, False, "folder")
        if guess is not None and folder and canonical_title(folder) and _squash(guess.title) != _squash(folder) \
                and guess.why != "code":
            guess.title = canonical_title(folder)
        return guess
    guess = _layout_guess(library, path, new_forms)
    if guess is None and meta_title:
        guess = parse(meta_title, generic=True, bare=True, meta_year=meta_year, new_forms=new_forms)
    if guess is not None and guess.year is None:
        guess.year = meta_year
    return guess


def apply_scan(comic: Comic, library: Library, path: Path, side: dict | None, locked: set[str], *,
               new_forms: bool = True) -> None:
    """The scanner's last step for a magazine (``scanner._read_contents_now``): series, number, year, month and
    topic from ``scan_guess`` where the sidecar and the user's locks leave them; format "issue"; specials; no
    ComicVine and no automatic AI fill ("skipped")."""
    from .filename_parser import number_value

    side = side or {}
    meta_title = None if is_site_tag(comic.title) else comic.title
    if is_site_tag(comic.series_name) and "series_name" not in locked and not side.get("series"):
        comic.series_name = None
    guess = scan_guess(library, path, meta_title, comic.year, new_forms)
    from .books import file_stem

    if guess is None:
        guess = Guess(canonical_title(meta_title) or _nice(file_stem(path.name)) or file_stem(path.name))
    values = {"series_name": guess.title, "number": guess.number, "year": guess.year, "month": guess.month,
              "title": guess.topic}
    side_keys = {"series_name": "series", "number": "number", "year": "year", "month": "month", "title": "title"}
    if guess.volume is not None:
        values["volume"], side_keys["volume"] = guess.volume, "volume"
    for field, value in values.items():
        if field in locked or side.get(side_keys[field]) not in (None, ""):
            continue
        setattr(comic, field, value)
    if guess.edition and not comic.edition and "edition" not in locked:
        comic.edition = guess.edition
    if "number" not in locked:
        comic.number_value = number_value(comic.number)
    comic.number_kind = "issue" if comic.number else "none"
    if "format" not in locked:
        comic.format = magazine_format(comic.file_ext)
    if "special" not in locked:
        # the current name and place decide (a rename or a move into "<Title>/<Year>/" makes it an issue again);
        # only the user's own choice (``set_special``: locked) is kept. A sidecar's "special" without that lock
        # is a copy of an earlier automatic value, not a decision.
        comic.special = bool(guess.special)
    if comic.meta_status in (None, "pending", "error", "ai_wait"):
        comic.meta_status = "skipped"
    if "collected" not in locked:
        comic.collected_status = "na"
    if "reading_direction" not in locked:
        comic.reading_direction = "ltr"


# --- the Dump ------------------------------------------------------------------------------------------------------

def _edited(item: OrganizeItem) -> set[str]:
    return set(json.loads(item.edited_json or "[]"))


def _hint_area(comic: Comic) -> str | None:
    """Where a name hint may apply: "book" (e-books and PDFs outside the comic folders: the looser patterns) or
    "comic" (comic archives in the Dump root: known titles and codes only); None in Dump/Comics, Manga, Artbooks."""
    from .scanner import content_kind

    kind = content_kind(comic.library, Path(comic.path))
    if kind == "book":
        return "book"
    parts = _rel_parts(comic.library, Path(comic.path))
    if kind == "comic" and len(parts) == 1:
        return "book" if (comic.file_ext or "") in (".pdf", ".epub") else "comic"
    return None


def hint(db: Session, comic: Comic) -> Guess | None:
    """A Dump file outside the intake folder that its name or embedded title shows as a magazine (``detect``). A title
    every file of which is a magazine (``Guess.always``) counts in Dump/Comics and the like too, and nothing argues
    with it; any other name gives way to a catalogue record or a ComicVine match that says otherwise (``argued``)."""
    from .text_pdf import pictures_only

    area = _hint_area(comic)
    guess = detect(comic, generic=area == "book", pictures=pictures_only(comic))
    if guess is None or guess.always:
        return guess
    return None if area is None or argued(db, comic, guess) else guess


def argued(db: Session, comic: Comic, guess: Guess) -> bool:
    """A strong source says the file is something else: the ISBN's catalogue record or ComicVine; the AI too when the
    name holds no known title ("Zz nr 3")."""
    from .kind_evidence import STRONG, isbn_vote, comicvine_vote, ai_vote

    votes = [isbn_vote(db, comic.isbn, comic.file_ext or ""), comicvine_vote(db, comic)]
    if not by_title(guess):
        votes.append(ai_vote(comic))
    return any(v is not None and v.strength == STRONG and v.kind not in (None, KIND_MAGAZINE) for v in votes)


def _as_chosen(guess: Guess, special: bool) -> Guess:
    """The guess after the user said "special" or "regular issue" on the card: a number that begins a topic is the
    issue's number again, a numbered issue has none as a special."""
    if special == guess.special:
        return guess
    if special:
        topic = guess.topic or (f"{guess.number}" if guess.number else None)
        return replace(guess, special=True, number=None, topic=topic)
    m = re.match(r"^(\d{1,4})\s+(.*)$", guess.topic or "")
    return replace(guess, special=False, number=_number(m.group(1)) if m else None,
                   topic=(m.group(2) if m else guess.topic) or None)


def propose(db: Session, item: OrganizeItem, comic: Comic, auto: dict) -> None:
    """``organizer.propose``: a magazine's automatic values. Everything in ``Dump/Magazines`` goes to the
    Magazines library; a file elsewhere whose name or embedded title looks like an issue (``hint``) too, marked
    ``HINT``; and a file the votes (the AI) or the user sent there gets its series, number and topic from its name
    (``named``), never the whole name as the series when it holds a known title. A user's library choice on the file is
    never overridden; a file that stops looking like a magazine (or the user chose Books) loses the special flag this
    proposal gave it."""
    edited = _edited(item)
    library = magazine_library(db)
    guess = None
    by_name = False
    if library is not None and comic.library is not None and comic.library.is_dump:
        if in_dump_area(comic.library, Path(comic.path)):
            guess = scan_guess(comic.library, Path(comic.path), None if is_site_tag(comic.title) else comic.title,
                               comic.year)
            if guess is not None and not comic.series_name and not guess.title:
                guess = None
        elif "library_id" not in edited or item.library_id == library.id:
            guess = hint(db, comic)
            by_name = guess is not None
            going = item.library_id if "library_id" in edited else auto.get("library_id")
            if guess is None and going == library.id:
                guess = named(comic)
    marks = set(edited)
    locked = _locked(comic)
    if guess is None:
        if SPECIAL_MARK in marks and comic.special and "special" not in locked:
            comic.special = False
        if SETTLED in marks:  # no magazine any more: read as what it is now
            _unsettle(comic, db.get(Library, auto.get("library_id") or 0))
            auto["format"] = comic.format
        marks -= {HINT, SPECIAL_MARK, SETTLED}
        if marks != edited:
            item.edited_json = json.dumps(sorted(marks))
        return
    if "special" in locked:
        guess = _as_chosen(guess, bool(comic.special))
    auto.update({"library_id": library.id, "series": guess.title, "number": guess.number, "year": guess.year,
                 "title": guess.topic, "format": magazine_format(comic.file_ext)})
    if guess.month and "month" not in locked:
        comic.month = guess.month
    if guess.volume is not None and "volume" not in locked:
        comic.volume = guess.volume
    if guess.edition and not comic.edition and "edition" not in locked:
        comic.edition = guess.edition
    if "special" not in locked:
        # the flag follows the current name (also when the scan set it before this proposal), unless the user set it
        comic.special = bool(guess.special)
        (marks.add if guess.special else marks.discard)(SPECIAL_MARK)
    else:
        marks.discard(SPECIAL_MARK)
    (marks.add if by_name else marks.discard)(HINT)
    if marks != edited:
        item.edited_json = json.dumps(sorted(marks))


def _no_collected(comic: Comic) -> None:
    comic.collected_status, comic.collected_json = "na", "[]"
    comic.collected_raw = comic.collected_source = None


def read_as_issue(comic: Comic) -> None:
    """A Dump file going to Magazines is read as an issue, not as a collected edition: no list of collected issues
    (no OCR for it), no ComicVine, the format of an issue. Never over what the user locked or typed."""
    locked = _locked(comic)
    if "format" not in locked:
        comic.format = magazine_format(comic.file_ext)
    if "collected" not in locked and comic.collected_status != "manual" and comic.collected_source != "txt":
        _no_collected(comic)
    if comic.meta_status in (None, "pending", "error", "ai_wait"):
        comic.meta_status = "skipped"
    if not comic.issn and "issn" not in locked:
        from .kind_evidence import stored

        comic.issn = stored(comic).get("issn") or None


def _unsettle(comic: Comic, library: Library | None) -> None:
    """``read_as_issue`` taken back: the file goes to another library after all."""
    from .organizer import COLLECTED_FORMATS, comic_format

    if library is not None and "format" not in _locked(comic):
        comic.format = comic_format(comic, library)
        if comic.format in COLLECTED_FORMATS and comic.collected_status == "na":
            comic.collected_status = "pending"
    if comic.meta_status == "skipped":
        comic.meta_status = "pending"


def settle(db: Session, item: OrganizeItem, comic: Comic | None) -> None:
    """The Dump row follows where its proposal goes, on every change of it (``organizer.refresh_destination``)."""
    if comic is None or comic.library is None or not comic.library.is_dump or not item.library_id:
        return
    library = db.get(Library, item.library_id)
    marks = _edited(item)
    going = library is not None and library.kind == KIND_MAGAZINE
    if going:
        read_as_issue(comic)
        if SETTLED in marks:
            return
        marks.add(SETTLED)
    elif SETTLED in marks:
        marks.discard(SETTLED)
        _unsettle(comic, library)
        if "format" not in marks:
            item.format = comic.format
    else:
        return
    item.edited_json = json.dumps(sorted(marks))


def clear_collected(db: Session) -> list[int]:
    """One-time pass after the update (``main._magazine_ocr_once``): magazines whose pages an older version searched
    for a list of collected issues (Dump files going to Magazines, issues of a Magazines library) no longer say
    "failed" or wait for it. The ids of the library issues changed (their sidecars are written again)."""
    going = select(OrganizeItem.comic_id).join(Library, Library.id == OrganizeItem.library_id) \
        .where(Library.kind == KIND_MAGAZINE)
    mags = select(Library.id).where(Library.kind == KIND_MAGAZINE, Library.is_dump.is_(False))
    out = []
    for comic in db.scalars(select(Comic).where(Comic.collected_status.not_in(("na", "manual")),
                                                Comic.library_id.in_(mags) | Comic.id.in_(going))):
        if "collected" in _locked(comic) or comic.library is None:
            continue
        if comic.library.is_dump:
            read_as_issue(comic)
        else:
            _no_collected(comic)
            out.append(comic.id)
    return out


NOT_A_MAGAZINE = "Only issues of a Magazines library or files going to one are switched here"


def switchable(db: Session, comic: Comic) -> bool:
    """An issue whose special flag the user may set: in a Magazines library, in Dump/Magazines, or a Dump file
    proposed for Magazines."""
    if is_magazine(comic):
        return True
    if comic.library is None or not comic.library.is_dump:
        return False
    return db.scalar(select(OrganizeItem.id).join(Library, Library.id == OrganizeItem.library_id).where(
        OrganizeItem.comic_id == comic.id, Library.kind == KIND_MAGAZINE)) is not None


def set_special(db: Session, comic: Comic, special: bool) -> None:
    """The user marks a magazine issue as a special (a bookazine, listed apart, no number) or as a regular issue
    again. The choice is locked ("special" in the locked fields, kept in the sidecar), so rescans and Dump
    re-proposals keep it; the file stays where it is (Tidy up folders moves it to its folder later). In the Dump the
    proposal's destination follows at once."""
    from .library import lock, save_sidecar

    if not switchable(db, comic):
        raise ValueError(NOT_A_MAGAZINE)
    comic.special = special
    lock(comic, "special")
    db.flush()
    if comic.library is not None and comic.library.is_dump:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        if item is not None:
            item.edited_json = json.dumps(sorted(_edited(item) - {SPECIAL_MARK}))
            if item.status == "proposed":  # the number and the topic follow the choice
                from .organizer import propose as propose_again

                propose_again(db, comic)
    save_sidecar(db, comic)


def _locked(comic: Comic) -> set[str]:
    from .library import locked_fields

    return locked_fields(comic)


def hinted(db: Session, item: OrganizeItem) -> bool:
    """A Dump proposal sent to Magazines by a name hint only (``HINT``), not by the user's library pick (the card's
    "Magazine?" chip)."""
    if not item.library_id:
        return False
    edited = _edited(item)
    if HINT not in edited or "library_id" in edited:
        return False
    library = db.get(Library, item.library_id)
    return library is not None and library.kind == KIND_MAGAZINE


def card(db: Session | None, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """What the Dump card shows: {hint, special, month, edition} for a proposal going to Magazines, else None."""
    if db is None or item is None or not item.library_id:
        return None
    library = db.get(Library, item.library_id)
    if library is None or library.kind != KIND_MAGAZINE:
        return None
    return {"hint": hinted(db, item), "special": bool(comic.special), "month": comic.month,
            "edition": comic.edition}


# --- a special filed as a magazine of its own --------------------------------------------------------------------

APART = "_magazines_apart"  # setting: [library id, series key] of the series the user keeps on their own


def _belongs(db: Session, series: Series, rows: list) -> tuple[object, str] | None:
    """(the row of the title's own series, the topic) for a series filed beside its magazine (``special_of``); None for
    one whose issues are numbered over several years (a magazine of its own after all) or that the user named."""
    from .filename_parser import series_key

    if series.name_locked and series.name_locked_by != LOCK_MERGE:
        return None
    others = [r for r in rows if r.id != series.id]
    found = special_of(series.name, known_titles(tuple(Known(r.name, own=True) for r in others if r.name)))
    if found is None:
        return None
    key = series_key(found[0].title)
    target = next((r for r in others if r.key.split("@")[0] == key), None) \
        or next((r for r in others if _squash(r.name) == _squash(found[0].title)), None)
    if target is None:
        return None
    years = db.scalar(select(func.count(func.distinct(Comic.year))).where(
        Comic.series_id == series.id, Comic.number.is_not(None), Comic.trashed.is_(False), Comic.missing.is_(False)))
    return None if (years or 0) > 1 else (target, found[1])


def parent_magazine(db: Session, series: Series, rows: list | None = None) -> dict | None:
    """The magazine of the same library a series belongs to by its name ("Example Weekly Extra", "Example Weekly The Book
    of Bikes", "Example Weekly UK 2023"): {id, name, topic, items: what each file becomes there (``reread``)}. Offered on
    the series page and in the library's list (``misfiled``), never done alone; None for any other series."""
    from ..settings_store import get_setting

    if series.library is None or series.library.kind != KIND_MAGAZINE or series.library.is_dump:
        return None
    if [series.library_id, series.key] in (get_setting(db, APART) or []):
        return None
    if rows is None:
        rows = _series_rows(db, series.library_id)
    found = _belongs(db, series, rows)
    if found is None:
        return None
    target, topic = found
    comics = db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.trashed.is_(False)).order_by(Comic.id))
    items = []
    for c in comics:
        new = reread(c, target.name, topic)
        items.append({"id": c.id, "file": c.original_name or c.file_name,
                      **{f: new.get(f, getattr(c, f)) for f in ("special", "number", "title", "year", "month")}})
    return {"id": target.id, "name": target.name, "topic": topic, "items": items}


def _series_rows(db: Session, library_id: int) -> list:
    return list(db.execute(select(Series.id, Series.name, Series.key).where(Series.library_id == library_id)).all())


def misfiled(db: Session, library_id: int) -> list[dict]:
    """The series of a Magazines library that belong to another one by their names, for the user's review."""
    rows = _series_rows(db, library_id)
    out = []
    for series in db.scalars(select(Series).where(Series.library_id == library_id).order_by(Series.name)):
        found = parent_magazine(db, series, rows)
        if found is not None:
            out.append({"id": series.id, "name": series.name, "target": {"id": found["id"], "name": found["name"]},
                        "items": found["items"]})
    return out


def keep_apart(db: Session, series: Series) -> None:
    """The user's "a magazine of its own": never offered again."""
    from ..settings_store import get_setting, set_setting

    entry = [series.library_id, series.key]
    kept = [e for e in (get_setting(db, APART) or []) if e != entry]
    set_setting(db, APART, [*kept, entry])


_REREAD_FIELDS = ("special", "title", "number", "number_value", "number_kind", "year", "month", "edition",
                  "locked_fields_json")


def _says_nothing(text: str | None, magazine: str) -> bool:
    """A title that is only the file's name or a site tag: "Example Weekly The Book of Bikes 2023", "example.net"."""
    if not text or is_site_tag(text):
        return True
    m = _title_pattern(magazine).match(fold(text))
    return m is not None


def reread(comic: Comic, magazine: str, topic: str) -> dict:
    """What a file of a series beside its magazine is there: an issue when its name has a number ("Example Weekly UK
    12 2023"), else a special named by the topic ("Extra 3", "Extra - its own title", "The Book of Bikes"). The year,
    the month and the edition come from the name it arrived with. The user's locked values stay."""
    from .books import file_stem
    from .filename_parser import number_value
    from .library import locked_fields

    locked = locked_fields(comic)
    guess = None
    for name in dict.fromkeys(n for n in (comic.original_name, comic.file_name) if n):
        found = parse(file_stem(name), generic=True, sure=True, own=(Known(magazine, own=True),))
        if found is not None and _squash(found.title) == _squash(magazine):
            guess = found
            break
    special = bool(topic) if guess is None else guess.special
    if "special" in locked:
        special = bool(comic.special)
    own_title = comic.title if "title" in locked or not _says_nothing(comic.title, magazine) else None
    new: dict = {"special": special}
    if special:
        name = (guess.topic if guess and guess.special else None) or topic
        if comic.number and topic:
            name = f"{topic} {plain_number(comic.number)}"
        if own_title and ("title" in locked or (topic and fold(topic) in fold(own_title))):
            name = own_title
        elif own_title and fold(own_title) not in fold(name):
            name = f"{name} - {own_title}"
        new |= {"title": name[:512] or None, "number": None, "number_value": None, "number_kind": "none"}
    else:
        number = comic.number if "number" in locked or guess is None or not guess.number else guess.number
        new |= {"title": own_title or (guess.topic if guess and not guess.special else None), "number": number,
                "number_value": number_value(number) if number else None, "number_kind": "issue" if number else "none"}
    if guess is not None:
        if guess.year and "year" not in locked:
            new["year"] = guess.year
        if guess.month and "month" not in locked:
            new["month"] = guess.month
        if guess.edition and not comic.edition and "edition" not in locked:
            new["edition"] = guess.edition
    return new


def into_magazine(comic: Comic, magazine: str, topic: str) -> dict:
    """``reread`` written to the file's row and kept (locked: its name on disk still says the old thing). What it was,
    for the undo (``series_merge``)."""
    from .library import lock

    was = {f: getattr(comic, f) for f in _REREAD_FIELDS}
    new = reread(comic, magazine, topic)
    for field, value in new.items():
        setattr(comic, field, value)
    lock(comic, "special", "title", "number", *(f for f in ("year", "month", "edition") if f in new))
    return was


def plain_number(number: str | None) -> str:
    """An issue number without padding: "01" -> "1", "007-008" -> "7-8"; a cover date ("2024-11-16") as it is."""
    number = (number or "").strip()
    if ISO_DAY.match(number) or not re.fullmatch(r"\d+(?:-\d+)?", number):
        return number
    return "-".join(_number(p) for p in number.split("-"))


# --- the library layout ----------------------------------------------------------------------------------------

def file_stem_for(title: str, number: str | None, year: int | None, month: int | None, special: bool,
                  topic: str | None) -> str:
    """"Linux Magazine 249 (2024-05)", "Linux Magazine 249", "CHIP (2024-05)",
    "Retro Gamer - 100 Games to Play Before You Die (2023)"."""
    if special:
        stem = f"{title} - {topic}" if topic else title
        return f"{stem} ({year})" if year else stem
    stem = title
    if number and ISO_DAY.match(number):
        return f"{title} ({number})"  # 0.90: a dated weekly: the date names it, once
    if number:
        stem += " " + _padded(number)
    if year:
        stem += f" ({year}-{month:02d})" if month else f" ({year})"
    if topic and not number and not month:
        stem += f" - {topic}"  # "Classic Rock (2023) - Winter": two of one year keep names of their own
    return stem


def _padded(number: str) -> str:
    """"7" -> "007", a double issue "7-8" -> "007-008"; anything else as it is."""
    if number.isdecimal():
        return number.zfill(3)
    if re.fullmatch(r"\d{1,4}-\d{1,4}", number):
        return "-".join(p.zfill(3) for p in number.split("-"))
    return number


def folder_parts(comic: Comic) -> list[str]:
    """The folders of a library issue under its Magazines library, as ``destination`` lays them out: ``<Title>/<Year>``,
    ``<Title>/Specials`` or ``<Title>`` (no year). Used by "Tidy up folders" so it keeps the magazine layout."""
    from .organizer import _safe_component

    title = _safe_component(comic.series_name or "Unknown Magazine")
    if comic.special:
        return [title, SPECIALS_DIR]
    if comic.year:
        return [title, str(comic.year)]
    return [title]


def destination(library: Library, item: OrganizeItem, comic: Comic, db: Session | None = None) -> Path:
    """``<Title>/<Year>/<Title> <NNN> (<YYYY-MM>).<ext>``; specials in ``<Title>/Specials/``; no year:
    ``<Title>/<Title> <NNN>.<ext>``. Another format of an issue the library has already (same
    magazine and number, the same year when both say one) takes that issue's folder and name, so the two are one
    item even when only one of the names gave the month ("lm249_epub.epub" next to "Linux Magazine 249 (2024-05)")."""
    from .organizer import _safe_component, safe_file_name

    title = _safe_component(item.series or comic.series_name or "Unknown Magazine")
    ext = comic.file_ext or Path(comic.file_name).suffix
    if db is not None and not comic.special and (same := _same_issue(db, library, item, comic)) is not None:
        from .books import file_stem

        return Path(same.path).parent / safe_file_name(file_stem(same.file_name), ext)
    month = comic.month if comic.month and item.year and (comic.year in (None, item.year)) else None
    stem = file_stem_for(title, item.number, item.year, month, bool(comic.special),
                         item.title if comic.special or not item.number else None)
    name = safe_file_name(stem, ext)
    if comic.special:
        return Path(library.path, title, SPECIALS_DIR, name)
    if item.year:
        return Path(library.path, title, str(item.year), name)
    return Path(library.path, title, name)


def _same_issue(db: Session, library: Library, item: OrganizeItem, comic: Comic) -> Comic | None:
    """The library's issue (its own row) of the same magazine and number in another file type, the same year when both
    know it; None without a number."""
    from .filename_parser import series_key

    if not item.number or not (item.series or comic.series_name):
        return None
    key = series_key(item.series or comic.series_name)
    ext = (comic.file_ext or Path(comic.file_name).suffix or "").lower()
    rows = db.scalars(select(Comic).join(Series, Series.id == Comic.series_id)
                      .where(Comic.library_id == library.id, Comic.number.is_not(None), Comic.book_id.is_(None),
                             Comic.trashed.is_(False), Comic.missing.is_(False), Comic.special.is_(False),
                             Comic.id != (comic.id or 0), (Series.key == key) | Series.key.like(key + "@%"))
                      .order_by(Comic.id))
    for other in rows:
        if plain_number(other.number) != plain_number(item.number):
            continue
        if (other.file_ext or "").lower() == ext:
            continue  # the same type: a second copy, not another format of it
        if item.year and other.year and item.year != other.year:
            continue
        if comic.volume and other.volume and comic.volume != other.volume:
            continue  # "Vol. 2 No. 1" is not another format of "Vol. 1 No. 1"
        return other
    return None


def after_accept(db: Session, comic: Comic, library: Library, dest: Path) -> None:
    """After an accept into Magazines: the other formats of the same issue in that folder become one item
    (``book_files.regroup``, database only)."""
    from . import book_files

    book_files.regroup(db, library, dest.parent)


def missing_start(series: Series, owned: set[int]) -> int:
    """Where a magazine's missing-issue placeholders start: its first issue owned (a magazine at issue 249 is not
    missing 248 issues)."""
    return min(owned)
