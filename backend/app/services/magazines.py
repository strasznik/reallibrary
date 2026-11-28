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
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import FMT_BOOK, FMT_ISSUE, KIND_MAGAZINE, Comic, Library, OrganizeItem, Series

# --- data ------------------------------------------------------------------------------------------------------

# The Dump's intake folder and the names that already count as it (any case); = library.DUMP_HINTS["Magazines"]
DUMP_FOLDERS = ("magazines", "magazine", "magazyny", "czasopisma", "gazety")
LIBRARY_FOLDERS = ("magazines", "magazyny", "czasopisma", "gazety")  # an existing library folder used as it is
SPECIALS_DIR = "Specials"
SPECIAL_DIRS = ("specials", "special", "wydania specjalne")
# Short codes some publishers give their files ("lm249_epub.epub" = Linux Magazine, issue 249). Data, extend freely.
CODES = {"lm": "Linux Magazine", "lf": "Linux Format", "rg": "Retro Gamer"}
# Known magazine titles: a file name holding one of them followed by an issue number or a cover date is an issue,
# also as a comic archive and also written as one word ("RETROGAMER", "LinuxMagazine"). A title alone is not
# ("Bajtek Legenda" is a book about the magazine).
# Only distinctive titles: a common word ("Edge", "Wired") would catch comics ("The Cutting Edge 12"), and a title
# that also starts book series ("... Guide to ...") would make those books magazine specials. Data, extend freely.
TITLES = (
    # computing
    "Linux Magazine", "Linux Format", "Linux User & Developer", "Linux Journal", "The MagPi", "HackSpace", "CHIP",
    "PC Format", "PC World", "PC Pro", "Maximum PC", "Custom PC", "Macworld", "Komputer Świat", "Programista",
    "Hakin9", "Komputer Magazin",
    # games and retro computing
    "Retro Gamer", "PC Gamer", "Game Informer", "Nintendo Power", "Electronic Gaming Monthly", "GameStar",
    "PC Games Hardware", "Bajtek", "Retro Fusion",
    # science, news, film, music, photography
    "Scientific American", "New Scientist", "BBC Science Focus", "Sky & Telescope", "Science & Vie",
    "Muy Interesante", "Newsweek", "Der Spiegel", "Total Film", "Sight & Sound", "Rolling Stone", "Classic Rock",
    "Metal Hammer", "Guitar World", "Digital Camera World", "Black & White Photography",
)
# Download-site tags embedded as a title or a file-name part ("downmagaz.net"): noise, never a name
SITE_TAGS = ("downmagaz", "magzdb", "pdf-giant", "pdfgiant", "freemagazines", "magazinelib", "worldmags",
             "avxhm", "avxhome", "softarchive", "ebook3000", "zmags")


def site_tags() -> tuple[str, ...]:
    """``SITE_TAGS`` + the download sites of ``app/data/source_tags.json`` (its "sites" only: a group name such as
    "Empire" is also a magazine's title)."""
    from .data_lists import source_tags

    return SITE_TAGS + tuple(s for s in source_tags().sites if s not in SITE_TAGS)


SPECIAL_WORDS = re.compile(r"\b(?:special(?:\s+edition)?|bookazine|wydanie\s+specjalne|annual|collection|"
                           r"compendium|yearbook|rocznik|guide\s+to|presents)\b", re.I)

TEXT_MAX = 512  # the longest name ``parse`` reads (= the title column)

# markers in ``OrganizeItem.edited_json``: the Magazines proposal came from a name hint (not the intake folder), and
# the special flag on the Dump row was set by this proposal (cleared again when the file stops being a magazine)
HINT = "magazine_hint"
SPECIAL_MARK = "magazine_special"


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
    for title in TITLES:
        if _squash(title) == squashed:
            return title
    nice = _nice(text.strip())
    return nice or None


def _title_pattern(title: str) -> re.Pattern:
    words = [re.escape(w) for w in fold(title).split()]
    return re.compile(r"(?<![0-9a-z])" + r"[\s_.-]*".join(words) + r"(?![a-z])")


_TITLE_RES = [(t, _title_pattern(t)) for t in TITLES]
_DATE_MY = re.compile(r"^(?P<m>0?[1-9]|1[0-2])\s*[/._-]\s*(?P<y>(?:19|20)\d\d)\b")
_DATE_YM = re.compile(r"^(?P<y>(?:19|20)\d\d)\s*[/._-]\s*(?P<m>0?[1-9]|1[0-2])\b(?!\d)")
_NUMBER = re.compile(r"^(?:#|nr\.?|no\.?|numer|issue|n°)?\s*(?P<n>\d{1,4})(?!\d)", re.I)
_YEAR = re.compile(r"(?<!\d)((?:19[7-9]|20[0-3])\d)(?!\d)")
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
    return str(int(text)) if text.isdigit() else text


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


def parse(text: str | None, *, generic: bool = False, bare: bool = False, known: str | None = None,
          meta_year: int | None = None, special_words: bool = True, new_forms: bool = True) -> Guess | None:
    """``_parse`` (below); a new form: a 19th-century cover date in brackets is the issue's year and month, over a
    year found inside the file (``meta_year``: a PDF's creation date is no cover date)."""
    guess = _parse(text, generic=generic, bare=bare, known=known, meta_year=meta_year, special_words=special_words,
                   new_forms=new_forms)
    if guess is not None and new_forms and (guess.year is None or guess.year == meta_year) \
            and (old := _OLD_BRACKET_DATE.search(str(text)[:TEXT_MAX])):
        guess.year = int(old.group("y"))
        guess.month = int(old.group("m")) if old.group("m") else None
    return guess


def _parse(text: str | None, *, generic: bool = False, bare: bool = False, known: str | None = None,
           meta_year: int | None = None, special_words: bool = True, new_forms: bool = True) -> Guess | None:
    """A magazine issue (or special) named by ``text`` (a file stem or an embedded title), or None.

    * a short code (``CODES``): "lm249", "lm249_epub" -> Linux Magazine 249;
    * a known title (``TITLES``, any spelling; ``known`` adds one, e.g. the library folder) followed by an issue
      number ("Retro Gamer 245", "LinuxMagazine nr 249") or a cover date ("CHIP 05/2024"); words straight after
      the number make a special ("Retro Gamer 100 Games to Play Before You Die"); a known title with a special
      word and no number is a special too ("... - RETROGAMER SPECIAL");
    * ``generic`` (e-books and PDFs outside the comic folders): "<Title> nr 249", "<Title> Issue 12",
      "<Title> 05/2024", "<Title> Magazine 76";
    * ``bare`` (the intake folder: everything is a magazine): also "<Title> 249".
    ``special_words`` off (comic archives): a known title needs a number or a date ("Daredevil by Chip Zdarsky
    Special" is a comic). Never a title alone, an edition ("Wydanie II") or a volume. ``new_forms`` off: without the
    "Vol. N No. N" form (a file already in a library is read as it was when it came in)."""
    if not text:
        return None
    raw = str(text)[:TEXT_MAX].strip()  # an embedded title can be megabytes (patterns backtrack)
    if is_site_tag(raw):
        return None
    code = re.fullmatch(r"(?i)(?P<code>[a-z]{2,4})[ _-]?(?P<n>\d{2,4})(?:[ _.-]+(?:epub|pdf|mobi|azw3|cbz|pl|en|hq|web))*",
                        raw)
    if code and code.group("code").lower() in CODES:
        return Guess(CODES[code.group("code").lower()], _number(code.group("n")), meta_year, None, None, False, "code")
    # ("wydawca-motomagazyn-2012_01" must not be filed as number 2012): an underscore between a year and a
    # month is a date separator, not a space, so "2012_01" reads as the cover date 2012.01 below
    raw = _YEAR_UNDERSCORE_MONTH.sub(r"\1.\2", raw)
    clean = _strip_noise(raw.replace("_", " "))
    if not clean:
        return None
    folded = fold(clean)  # same length as ``clean`` for Latin scripts (combining marks dropped one to one)
    if len(folded) != len(clean):
        folded = clean.casefold()
    if new_forms and (generic or bare) and (vol := _volume_issue(clean, meta_year)) is not None:
        return vol
    titles = list(_TITLE_RES)
    if known and canonical_title(known):
        titles.insert(0, (canonical_title(known), _title_pattern(canonical_title(known))))
    for title, pattern in titles:
        for m in pattern.finditer(folded):
            after = clean[m.end():].lstrip(" _-,.:#")
            if (full := _date_match(after)) is not None:
                kind, extra = _rest_kind(after[full[0].end():])
                return Guess(title, full[1], full[2], full[3], extra if kind == "issue" else None, False, "title")
            if (dbl := _DOUBLE_MY.match(after) or _DOUBLE_YM.match(after)) and (pair := _double(dbl)):
                kind, extra = _rest_kind(after[dbl.end():])
                return Guess(title, pair, int(dbl.group("y")), int(dbl.group("m")),
                             extra if kind == "issue" else None, False, "title")
            if (yn := _YEAR_NO.match(after)) and (n := _year_no(yn)):
                kind, extra = _rest_kind(after[yn.end():])
                return Guess(title, n, int(yn.group("y")), None, extra if kind == "issue" else None, False, "title")
            if (date := _DATE_MY.match(after) or _DATE_YM.match(after)):
                rest = after[date.end():]
                kind, extra = _rest_kind(rest)
                return Guess(title, _number(date.group("m")), int(date.group("y")), int(date.group("m")),
                             extra if kind == "issue" else None, False, "title")
            num = _NUMBER.match(after)
            if num and not re.match(r"^\s*(?:st|nd|rd|th)\b", after[num.end():], re.I):
                rest = after[num.end():]
                year, month = _date_of(rest)
                kind, extra = _rest_kind(rest)
                if kind == "special":
                    special = _nice(f"{num.group('n')} {extra}")
                    return Guess(title, None, year or meta_year, None, special, True, "title")
                return Guess(title, _number(num.group("n")), year or meta_year, month, extra, False, "title")
            if special_words and SPECIAL_WORDS.search(clean):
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


def detect(comic: Comic, *, generic: bool = True) -> Guess | None:
    """A Dump file that looks like a magazine issue: its name first (the original one when the app renamed it),
    then the title embedded in the file ("LinuxMagazine nr 249 4LM0249"; a site tag like "downmagaz.net" is
    noise). ``generic``: the looser name patterns, for e-books and PDFs only."""
    from .books import file_stem

    year = comic.year
    for name in dict.fromkeys(n for n in (comic.original_name, comic.file_name) if n):
        guess = parse(file_stem(name), generic=generic, meta_year=year, special_words=generic)
        if guess is not None:
            return guess
    for meta in dict.fromkeys(v for v in (comic.title, comic.series_name) if v):
        guess = parse(meta, generic=True, meta_year=year)
        if guess is not None:
            guess.why = "metadata"
            return guess
    return None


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
        guess = parse(file_stem(path.name), generic=True, bare=True, known=folder, meta_year=meta_year)
        if guess is None and meta_title:
            guess = parse(meta_title, generic=True, bare=True, known=folder, meta_year=meta_year)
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


def propose(db: Session, item: OrganizeItem, comic: Comic, auto: dict) -> None:
    """``organizer.propose``: a magazine's automatic values. Everything in ``Dump/Magazines`` goes to the
    Magazines library; a file elsewhere whose name or embedded title looks like an issue (``detect``) too, marked
    ``HINT`` (the user confirms it on accept). A user's library choice on the file is never overridden; a file
    that stops looking like a magazine (or the user chose Books) loses the special flag this proposal gave it."""
    edited = _edited(item)
    library = magazine_library(db)
    guess = None
    hint = False
    if library is not None and comic.library is not None and comic.library.is_dump:
        if in_dump_area(comic.library, Path(comic.path)):
            guess = scan_guess(comic.library, Path(comic.path), None if is_site_tag(comic.title) else comic.title,
                               comic.year)
            if guess is not None and not comic.series_name and not guess.title:
                guess = None
        elif "library_id" not in edited or item.library_id == library.id:
            area = _hint_area(comic)
            if area is not None:
                guess = detect(comic, generic=area == "book")
                hint = guess is not None
    marks = set(edited)
    if guess is None:
        if SPECIAL_MARK in marks and comic.special and "special" not in _locked(comic):
            comic.special = False
        marks -= {HINT, SPECIAL_MARK}
        if marks != edited:
            item.edited_json = json.dumps(sorted(marks))
        return
    auto.update({"library_id": library.id, "series": guess.title, "number": guess.number, "year": guess.year,
                 "title": guess.topic, "format": magazine_format(comic.file_ext)})
    locked = _locked(comic)
    if guess.month and "month" not in locked:
        comic.month = guess.month
    if guess.volume is not None and "volume" not in locked:
        comic.volume = guess.volume
    if "special" not in locked:
        # the flag follows the current name (also when the scan set it before this proposal), unless the user set it
        comic.special = bool(guess.special)
        (marks.add if guess.special else marks.discard)(SPECIAL_MARK)
    else:
        marks.discard(SPECIAL_MARK)
    (marks.add if hint else marks.discard)(HINT)
    if marks != edited:
        item.edited_json = json.dumps(sorted(marks))


NOT_A_MAGAZINE = "Only issues of a Magazines library (or of Dump/Magazines) are switched here"


def set_special(db: Session, comic: Comic, special: bool) -> None:
    """The user marks a magazine issue as a special (a bookazine, listed apart, no number) or as a regular issue
    again. The choice is locked ("special" in the locked fields, kept in the sidecar), so rescans and Dump
    re-proposals keep it; the file stays where it is (Tidy up folders moves it to its folder later). In the Dump the
    proposal's destination follows at once."""
    from .library import lock, save_sidecar

    if not is_magazine(comic):
        raise ValueError(NOT_A_MAGAZINE)
    comic.special = special
    lock(comic, "special")
    db.flush()
    if comic.library is not None and comic.library.is_dump:
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        if item is not None:
            item.edited_json = json.dumps(sorted(_edited(item) - {SPECIAL_MARK}))
            if item.status == "proposed":
                from .organizer import refresh_destination

                refresh_destination(db, item)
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
    """What the Dump card shows: {hint, special, month} for a proposal going to Magazines, else None."""
    if db is None or item is None or not item.library_id:
        return None
    library = db.get(Library, item.library_id)
    if library is None or library.kind != KIND_MAGAZINE:
        return None
    return {"hint": hinted(db, item), "special": bool(comic.special), "month": comic.month}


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
    return stem


def _padded(number: str) -> str:
    """"7" -> "007", a double issue "7-8" -> "007-008"; anything else as it is."""
    if number.isdigit():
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
                         item.title if comic.special else None)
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
                      .where(Comic.library_id == library.id, Comic.number == item.number, Comic.book_id.is_(None),
                             Comic.trashed.is_(False), Comic.missing.is_(False), Comic.special.is_(False),
                             Comic.id != (comic.id or 0), (Series.key == key) | Series.key.like(key + "@%"))
                      .order_by(Comic.id))
    for other in rows:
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
