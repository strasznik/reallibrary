"""Magazines: a library kind of its own ("Magazines"), for issues of periodicals such as Linux
Magazine, Retro Gamer or CHIP. An issue is an ordinary ``comics`` row (read with the PDF / EPUB / CBZ readers,
covers, progress and marks like books and comics); only the naming differs:

* series = the magazine's title ("Linux Magazine"), number = the issue number, year + month = the cover date,
  title = the issue's topic (optional). A name with only a cover date ("GameOn 2025.12", "CHIP 05/2024") takes the
  month as its number (monthlies number their issues within the year), a dated weekly its day ("2024-11-16"). One
  series per title: never runs by start year (``series_of``).
* specials and bookazines ("Retro Gamer 100 Games to Play Before You Die") are ``Comic.special`` items of the
  magazine's series, without a number.
* library layout: ``<Title>/<Year>/<Title> <NNN> (<YYYY-MM>).<ext>``, specials in ``<Title>/Specials/``, an issue
  with no year in ``<Title>/<Title> <NNN>.<ext>`` (``destination``). The same issue in several formats has the same
  stem in one folder, so it is one item like a book's formats (``book_files.applies`` covers this kind).

A name is read in two steps: ``magazine_facts`` finds the number and the date in any language, ``parse`` the title around
them; the folders of a library or of the intake say the rest (``_layout_guess``).

Intake: everything in ``Dump/Magazines`` (``DUMP_FOLDERS``) is a magazine. A file elsewhere in the Dump (mostly
``Dump/Books``) goes to the Magazines library by its name or embedded title (``detect``) when that holds a title of the
list or of the user's library, or the file has an ISSN (``decides``, the marker ``HINT``); any other name that looks like
an issue's only gets the card's chip "Magazine?" (``MAYBE``). The user accepts it like any other proposal or picks
another library (a user's library choice is never overridden). 0.79: no extra confirm on accept.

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

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session, object_session

from .magazine_facts import (MARK, PRIVATE, TAKEN, Facts, cover_date, fold, fold_places, mark, month_of, read, words,
                             year_of)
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


# The words that make a special of any known title are data too (``magazine_words.json``: "special", "bookazine",
# "Sonderheft", ...). These also begin books ("<Title> Guide to Albums"): they count only for a title marked "always".
_BOOK_WORDS = re.compile(r"\b(?:collection|compendium|guide\s+to|annual|yearbook|rocznik)\b")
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

# markers in ``OrganizeItem.edited_json``: the Magazines proposal came from a name hint (not the intake folder); a name
# that only looks like an issue's, the file goes where it went (``decides``); the title reads like another one's special
# (``Guess.parent``); and the special flag on the Dump row was set by this proposal (cleared again when the file stops
# being a magazine)
HINT = "magazine_hint"
MAYBE = "magazine_maybe"
PARENT = "magazine_parent"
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
    known: bool = False  # by a title of the list or of the user's library, or a code; also when embedded in the file
    publisher: str | None = None  # a listed publisher glued to the title ("<title>-<publisher>-2024_05")
    parent: tuple[str, str] | None = None  # an unknown title that reads like a special of another: (it, the topic)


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

def _squash(text: str) -> str:
    return re.sub(r"[\W_]", "", fold(text))


def same_title(a: str | None, b: str | None) -> bool:
    """One title in two spellings."""
    return bool(a and b) and _squash(a) == _squash(b)


_TLD = r"(?:net|com|org|info|ru|to|cc|me|io|biz|xyz|club|site|online|pl)"
_SITE_RE = re.compile(rf"(?i)\b[\w-]+\.{_TLD}\b")


def is_site_tag(text: str | None) -> bool:
    """A download-site tag ("downmagaz.net", "www.magzdb.org"): never a title or a series name."""
    value = (text or "").strip().lower()
    if not value:
        return False
    if any(tag in _squash(value) for tag in (re.sub(r"[^0-9a-z]", "", t) for t in site_tags())):
        return True
    return bool(re.fullmatch(r"(?:www\.)?[\w-]+\.(?:net|com|org|info|ru|to|cc|me|io|biz|xyz|club|site|online)", value))


_PLAIN = str.maketrans({**dict.fromkeys("•|", " - "), "№": " no "})
_EDGE = " -–—_.,:;"
_NO_SIGN = re.compile(r"(?i)(?<![^\W_])n[°º]")
# "Example.World.2024.03.HYBRiD.MAGAZiNE.eBook-GRP": what a sharer writes after the issue in a name without spaces
_SCENE_TAIL = re.compile(r"(?i)\.(?:(?:hybrid|retail|true|proper|repack|english|german|french|polish|italian|spanish)\.)*"
                         r"(?:pdf|e-?book|magazine?|comic)?(?:\.e-?book)?-(?=\w*[a-z])\w{2,12}$")
_YEAR_UNDERSCORE_MONTH = re.compile(r"(?<!\d)((?:19|20)\d\d)_(0?[1-9]|1[0-2])(?!\d|_\d)")
_PRODUCT = re.compile(r"\b\d?[A-Z]{2,3}(?!(?:19|20)\d\d\b)\d{4}\b")  # a publisher's product code next to the title
_NO_AUTHOR = re.compile(r"\s+-\s+(?:autor\s+)?(?:nieznany|unknown(?:\s+author)?)\s*$", re.I)  # an e-book program's filler
_LANGUAGE_FIRST = re.compile(r"(?i)^\s*[\[(](?:eng?|pl|de|fr|es|it|pdf)[\])]\s*")
_COPY = re.compile(r"(?<=\d)(.*?)(?:\s\(\d\)|(?<=[)\]])\s\(\d\d\))$")  # "... 2024 (1)", "... (2024) (12)": a second copy
_GLUED_VOLUME = re.compile(r"(?<=[a-zà-ž])(?=(?:Volume|Vol)\b\.?\s*\d|(?:Volume|Vol)\d)")  # "ZzGazetteVol.4No.2"


@lru_cache(maxsize=4)
def _tags(tags: tuple[str, ...]) -> re.Pattern:
    return re.compile(rf"(?i)(?:www\.)?(?:{'|'.join(map(re.escape, tags))})(?:\.{_TLD}\b)?")


def _tidy(text: str) -> str:
    """A name written one way: spaces between the words, no site tags, product codes ("4LM0249"), sharers' endings or
    empty brackets. An underscore between a year and a month is a date's separator ("2012_01" is not number 2012)."""
    text = unicodedata.normalize("NFC", PRIVATE.sub(" ", text)).translate(_PLAIN)
    text = _NO_SIGN.sub("no ", text)
    bare = text.strip()
    if " " not in bare and bare.count(".") >= 2:
        text = _SCENE_TAIL.sub("", bare)
    text = _tags(site_tags()).sub(" ", _YEAR_UNDERSCORE_MONTH.sub(r"\1.\2", text).replace("_", " "))
    if text.strip().count(" ") < 2 and text.count(".") >= 2:
        text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", re.sub(r"(?i)\bwww\.[\w.-]+", " ", text))
    text = _PRODUCT.sub(" ", _SITE_RE.sub(" ", _LANGUAGE_FIRST.sub("", text)))
    text = re.sub(r"\s+", " ", re.sub(r"[\[(]\s*[\])]", " ", _GLUED_VOLUME.sub(" ", text))).strip(_EDGE)
    return _NO_AUTHOR.sub("", _COPY.sub(r"\1", text))


_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with",
          "i", "w", "z", "na", "do", "o"}


def _nice(text: str) -> str:
    """A name typed in capitals or lower case gets title case (small words lower); mixed case stays."""
    text = re.sub(r"\s+", " ", text.replace("_", " ")).strip(_EDGE)
    if not text or (text != text.upper() and text != text.lower()):
        return text
    words = text.lower().split(" ")
    return " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def canonical_title(text: str | None) -> str | None:
    """A known title's own spelling for any spelling of it ("LINUX MAGAZINE", "LinuxMagazine"), else the text tidied.
    An unknown title keeps its own spelling: "GameOn" stays one word."""
    if not text or is_site_tag(text):
        return None
    titles = known_titles()
    return _spellings(titles).get(_squash(text)) or _nice(text.strip()) or None


@lru_cache(maxsize=2)
def _spellings(titles: tuple[Known, ...]) -> dict[str, str]:
    return {_squash(k.title): k.title for k in reversed(titles)}


@lru_cache(maxsize=2048)
def _title_pattern(title: str) -> re.Pattern:
    """Any spelling of a title in a folded name: "Linux User & Developer" = "linuxuser and developer", "CD-Action" =
    "cdaction". Not its possessive ("The Metal Hammer's Guide")."""
    words = ["(?:&|and|und|i)?" if w == "&" else w for w in re.findall(r"[^\W_]+|&", fold(title))]
    return re.compile(r"(?<![^\W_])" + r"[\s_.'’-]*".join(words or [re.escape(fold(title))]) + r"(?![^\W\d_]|['’]s?\b)")


@lru_cache(maxsize=8)
def _patterns(titles: tuple[Known, ...]) -> tuple[tuple[Known, str, re.Pattern], ...]:
    """(title, its first word, its pattern): a name without the word needs no search for the pattern."""
    return tuple((k, (re.findall(r"[^\W_]+", fold(k.title)) or [""])[0], _title_pattern(k.title)) for k in titles)


def _one_word(title: str) -> bool:
    return len(title.split()) < 2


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
    return _with_own(_known_cache[1], own) if own else _known_cache[1]


@lru_cache(maxsize=4)
def _with_own(titles: tuple[Known, ...], own: tuple[Known, ...]) -> tuple[Known, ...]:
    return _merge_known([*titles, *own])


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
    too, a volume ("<Title> Vol. 2") and a special filed as a series of its own ("<Title> Extra", "<Title> - topic":
    ``special_of``), so the next one is proposed under its title."""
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
             and not is_site_tag(name) and (read(mark(fold_places(name))) or Facts()).said != "volume"]
    everything = known_titles(tuple(found))
    listed = {_squash(k.title) for k in known_titles()}
    out = tuple(k for k in found if _squash(k.title) in listed or special_of(k.title, everything) is None)
    db.info["magazine_titles"] = (time.monotonic(), out)
    return out


def forget_titles(db: Session) -> None:
    db.info.pop("magazine_titles", None)


def special_of(name: str, titles: tuple[Known, ...], itself: bool = False) -> tuple[Known, str] | None:
    """(the magazine, the topic) of a name that belongs to a known title without being one: a special ("Example Weekly
    Extra", "Example Weekly - How to Buy a Bike"; any words after a title marked "always"), or one year of it ("Example
    Weekly UK 2023": topic ""). None for a title itself, a country's edition ("Example Weekly UK") and any other name.
    A title of the user's library may still be a special of another one, unless it is a title of the list as well
    (``itself``: the name is one, and the library's only series of that name is the one asked about)."""
    folded = fold_places(name)
    for k, word, pattern in _patterns(titles):
        m = pattern.match(folded) if word in folded else None
        if m is None:
            continue
        after = name[m.end():]
        said = after.strip(" -–:")
        if not said:
            if k.own and not itself:
                continue
            return None
        left = name[_past_region(name, mark(folded), m.end()):].strip(" -–:")
        if not left:
            return None
        if re.fullmatch(r"[(\[]?(?:19[7-9]|20[0-3])\d[)\]]?", left):
            return k, ""
        if k.always and re.search(r"[^\W\d_]", left):
            return k, _special(k, after, None).topic or said
        if re.match(r"\s*[-–:]\s", after) or words().extra.search(fold(said)) or words().special.match(fold(said)):
            return k, said
    return None


# --- the parser ------------------------------------------------------------------------------------------------

ISO_DAY = re.compile(r"^(?:18|19|20)\d\d-\d\d-\d\d$")  # a number that is a cover date (a dated weekly)
YEAR_FOLDER = re.compile(r"(?:18|19|20)\d\d")
# the edition of a country between the title and the number ("Example Gamer UK 187"), when a number, a date or a dash
# follows; a two-letter code that is also a word only in capitals
_REGION = re.compile(r"[\s,.:-]*[(\[]?(?:(?i:uk|usa?|pl|polska|deutschland|france|italia|españa|australia|canada|international)"
                     r"|DE|FR|IT|ES|NL|AU|CA|IN|IE|NZ)(?i:\s+edition)?[)\]]?(?![^\W_])")
_FACTS_FOLLOW = re.compile(rf"\s*-|[\s,.:#(\[]*(?:$|\d|{MARK}|q[1-4]\b|v(?:ol)?(?:ume)?\.?\s*[\divxlc])")
# what may stand between a title and its first fact, and after an unknown title: "Saturday, 16", "Nr 3 vom 12", "R. 2024"
_BETWEEN = re.compile(r"(?:[\W_]|(?<![^\W_])(?:vom|du|le|am|z|dnia|r)(?![^\W\d_]))*")
_TITLE_TAIL = re.compile(rf"(?:[\s.,:;#(\[/-]|{MARK}|(?<=\s)(?:vom|du|le|am|z\s+dnia|r\.))+$")
# "<title>-<publisher>-2018.04": one word glued between the title and the cover date says who made the file
_GLUED_WORD = re.compile(r"-(?P<w>[^\W\d_]+)-(?=(?:19|20)\d\d\s*[/._-]\s*(?:0?[1-9]|1[0-2])(?!\d))")
_GLUED_BEFORE = re.compile(r"(?P<w>[^\W\d_]+)-")
_ORDINAL = r"(?:\d{1,2}(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
_EDITION = re.compile(rf"[\s,–-]*[(\[]?\b(?P<e>{_ORDINAL}|revised|updated)\s+(?:revised\s+)?(?:edition\b|ed\b\.?)[)\]]?", re.I)
_YEAR_TAIL = re.compile(r"(?<!\bof)(?<!\bin)(?<!roku)(?<!\bz)[\s,–-]+(?:19[7-9]|20[0-3])\d\s*$", re.I)
_MONTH_TAIL = re.compile(r"[-,]\s*(?P<m>0?[1-9]|1[0-2])\s+(?P<y>(?:19|20)\d\d)\s*$")  # "... Collection - 06 2019"
_BRACKETS = re.compile(r"[\[(][^)\]]*[)\]]")
# what a sharer adds after an issue: never its topic
_NOISE = re.compile(r"(?i)\b(?:true\s*pdf|pdf|epub|mobi|azw3|cb[rz]|hq|web|digital|copy|retail|hybrid|magazine|e-?book|"
                    r"\d+\s+pages|pl|eng?|english|german|french|polish)\b")
_WORDS_NEXT = re.compile(r"\s*(?:[^\W\d_]|\d{4}s\b)")  # "100 Games to Play", "50 1980s Games": the number begins a topic
_MIDDLE_NUMBER = re.compile(r"(?<=[^\W\d_])[\s,:-]+(?P<n>\d{1,4})(?=\s+(?:[^\W\d_]|\d{4}s\b))")


def _number(text: str) -> str:
    return str(int(text)) if text.isdecimal() else text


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


def _past_region(name: str, marked: str, at: int) -> int:
    """The place after a country's edition ("UK", "(US)", "Polska") that stands at ``at`` before a number or a date."""
    m = _REGION.match(name, at)
    return m.end() if m and _FACTS_FOLLOW.match(marked, m.end()) else at


def _special(k: Known, text: str, meta_year: int | None) -> Guess:
    """A special of the title ``k`` from what is left of the name: the topic without its date, edition and the words
    that only say "special" ("Presents - The Pocket Collection (2023-08)" -> "The Pocket Collection", 2023-08). A
    number and a year stay in it ("Extra 1/2024")."""
    marked = mark(fold_places(text))
    year, month = year_of(marked), None
    found = cover_date(marked)
    if found and (month := found[1].get("month")) \
            and (found[1]["dated"] == "name" or found[0][0][0] in "([" or ISO_DAY.match(found[1]["number"])):
        text = f"{text[:found[0].start()]} {text[found[0].end():]}"
    elif tail := _MONTH_TAIL.search(text):
        year, month, text = int(tail["y"]), int(tail["m"]), text[:tail.start()]
    else:
        month = None
    _, edition = _take_edition(text)
    text, _ = _take_edition(_BRACKETS.sub(" ", text))
    text = re.sub(r"\s+", " ", text).strip(_EDGE)
    text = re.sub(r"^(?:19[7-9]|20[0-3])\d\s+(?=\D)", "", _YEAR_TAIL.sub("", text)).strip(_EDGE)
    topic = text
    for pattern in (words().lead, words().tail):
        m = pattern.search(fold_places(topic))
        topic = f"{topic[:m.start()]}{topic[m.end():]}".strip(_EDGE) if m else topic
    if not re.search(r"[^\W\d_]", topic):
        topic = text if topic else ""  # "Special 3/2024": the words name it; "Special" alone: no topic
    topic = re.sub(r"(?i)\b(about|of|to|for|o|do)\s+[-–]\s+", r"\1 ", topic)  # "Need To Know About - X"
    return Guess(k.title, None, year or meta_year, month, _nice(topic) or None, True, "title", edition=edition,
                 always=k.always, known=True)


@dataclass(frozen=True)
class _Name:
    """One name in its three forms, a character at the same place in each."""
    text: str
    folded: str
    marked: str
    meta_year: int | None = None


def _placed(name: _Name, start: int, k: Known) -> str | None:
    """Where a known title stands in a name: "start" (also after a number or a date: "512 - <Title>"), "part" (after a
    dash, a colon or a bracket) or "inside" (a title of several words in the middle); None: no place for this title
    (one word in the middle of others, a library title anywhere but at the start)."""
    before = name.folded[:start].rstrip()
    if before.strip("[( ") in ("", "the") or not re.search(r"[^\W\d_]", name.marked[:start]):
        return "start"
    if k.own and not k.always and _squash(k.title) not in _spellings(known_titles()):
        return None
    if before[-1] in ":([/" or (before[-1] == "-" and (name.text[start - 1] == " " or " " not in before)):
        return "part"
    return None if _one_word(k.title) else "inside"


def _listed_publisher(word: str) -> str | None:
    from .publisher_list import resolve

    entry = resolve(word)
    return entry.name if entry else None


def _after_title(name: _Name, start: int, end: int) -> tuple[int, str | None]:
    """(where the rest of a name begins after a known title, a publisher glued to the title): past the publisher's
    word, a country and the word "Magazine"."""
    publisher = None
    if (m := _GLUED_WORD.match(name.marked, end)) and not (words().extra.search(m["w"]) or words().special.search(m["w"])):
        publisher, end = _listed_publisher(m["w"]), m.end()
    elif m := _GLUED_BEFORE.fullmatch(name.text, 0, start):
        publisher = _listed_publisher(m["w"])
    end = _past_region(name.text, name.marked, end)
    m = words().magazine.match(name.folded, end)
    return (m.end() if m and _FACTS_FOLLOW.match(name.marked, m.end()) else end), publisher


def _topic(name: _Name, facts: Facts, begin: int = 0) -> str | None:
    """An issue's topic: the words after a number that a word names ("Issue 187 The Pocket Years"), or after a dash
    or a colon behind any of the facts; else the season of its cover date. ``begin``: only from this place on."""
    spans = sorted(facts.spans)
    for (_, a), b in zip(spans, [*(a for a, _ in spans[1:]), len(name.text)]):
        if a < begin or b <= a:
            continue
        named = facts.said is not None and facts.at is not None and facts.at[1] == a
        m = re.match(r"[\s)\],:.–—-]*(.*)$" if named else r"\s*[)\]]?\s*[-–—:]\s+(.*)$", _BRACKETS.sub(" ", name.text[a:b]))
        topic = _NOISE.sub(" ", m[1]).strip(_EDGE + "([") if m else ""
        if re.search(r"[^\W\d_]{3}", topic) and not _BETWEEN.fullmatch(mark(fold_places(topic))):
            return _nice(topic)
    return _nice(name.text[slice(*facts.season)]) if facts.season else None


def _issue(k: Known, name: _Name, start: int, end: int, *, sure: bool) -> Guess | None:
    """An issue of the known title at ``start``:``end``: its number and date stand straight after the title, or before
    it ("512 - <Title> March 2024"). A bare number that begins a phrase makes a special ("100 Games to Play Before You
    Die"; after a title of one word only where the file is known to be a magazine: "CHIP 8 Emulator Guide"), and so does
    a special's word after a bare number and a year ("12 2018 Annual")."""
    at, publisher = _after_title(name, start, end)
    first = re.search(rf"\d|{MARK}", name.marked[:start]) and not re.search(r"[^\W\d_]", name.marked[:start])
    marked = (name.marked[:start] + TAKEN * (at - start) if first else " " * at) + name.marked[at:]
    facts = read(marked, titled=not first)
    if facts is None or not (facts.start < start if first else _BETWEEN.fullmatch(marked, 0, facts.start)):
        return None
    if facts.number is None and facts.season is None:
        return None  # a year alone (``_known_special``)
    if facts.said is None and facts.volume is None:
        rest = name.folded[at:].strip()
        if facts.month is None and facts.season is None and (words().special.search(rest) or words().extra.search(rest)):
            return _special(k, name.text[at:], name.meta_year)
        if facts.at and _WORDS_NEXT.match(marked, _past_region(name.text, name.marked, facts.at[1])):
            return _special(k, name.text[at:], name.meta_year) if sure or k.always or not _one_word(k.title) else None
    return Guess(k.title, facts.number, facts.year or name.meta_year, facts.month, _topic(name, facts, at), False,
                 "title", facts.volume, always=k.always, known=True, publisher=publisher)


def _known_special(k: Known, name: _Name, place: str, start: int, end: int, *, special_words: bool, generic: bool,
                   sure: bool) -> Guess | None:
    """The name holds a known title without a number or a date: a special when it says so, or when the title alone is
    enough (``Known.always``; a title of the user's library; ``sure``: the file is known to be a magazine)."""
    at, _ = _after_title(name, start, end)
    rest = name.text[at:]
    said = rest.strip(_EDGE)
    folded = fold_places(said)
    if place == "start":
        strong = k.always or sure
        if (strong or k.own) and (month := month_of(mark(folded))):
            return Guess(k.title, str(month), name.meta_year, month, None, False, "title", always=k.always, known=True)
        if re.fullmatch(r"[(\[]?(?:19[7-9]|20[0-3])\d[)\]]?", said):
            return Guess(k.title, None, int(said.strip("()[]")), None, None, False, "title", always=k.always,
                         known=True) if strong or k.own else None
        if not re.search(r"[^\W\d_]", said):
            return None  # the title alone
        if strong or (generic and k.own and not _one_word(k.title) and not _NOT_A_SPECIAL.search(said)):
            return _special(k, rest, name.meta_year)
    if not special_words or place == "inside":
        return None
    around = f"{name.folded[:start]} {name.folded[at:]}"
    if words().special.search(around) or (place == "start" and words().extra.search(folded)) \
            or (k.always and _BOOK_WORDS.search(around)):
        return _special(k, rest if place == "start" else f"{name.text[:start].rstrip(' ([')} {rest.rstrip(' )]')}",
                        name.meta_year)
    return None


def _own_title(name: _Name, a: int, b: int) -> str | None:
    """The title that nobody listed, between two places of a name: without the words that lead to the date and a
    bracket that is not closed; at least two letters."""
    tail = _TITLE_TAIL.search(name.marked, a, b)
    text = name.text[a:tail.start() if tail else b].strip(_EDGE + "#/")
    if text.count("(") != text.count(")") or text.count("[") != text.count("]"):
        text = re.sub(r"\s*[(\[][^)\]]*$", "", text).strip(_EDGE + "#)]")
    if " " not in name.text and text == text.lower():  # "example-model-news-2024-05"
        text = text.replace("-", " ")
    title = canonical_title(text)
    return title if title and re.search(r"[^\W\d_]{2}", title) else None


def _of_any_title(name: _Name, *, bare: bool, pictures: bool | None) -> Guess | None:
    """An issue of a title nobody listed: the title is what stands before the first number or date (behind it when the
    name begins with them). ``bare``: every name is an issue's; else it has to say so (``_says_periodical``)."""
    if not bare and _SUPPLEMENT.search(name.folded):
        return None  # "dodatek do ... nr 1": what came with something, no periodical
    _, edition = _take_edition(name.text)
    if edition:  # "5th Edition 2024" is no number of an issue
        a, b = _EDITION.search(name.text).span()
        name = replace(name, marked=name.marked[:a] + TAKEN * (b - a) + name.marked[b:])
    facts = read(name.marked)
    if bare and (facts is None or (facts.number is None and facts.season is None)) \
            and (m := _MIDDLE_NUMBER.search(name.marked)) and (title := _own_title(name, 0, m.start())):
        return replace(_special(Known(title), name.text[m.start("n"):], name.meta_year), why="name", known=False)
    parent = _reads_like_a_special(name) if bare else None
    if facts is None:
        return Guess(canonical_title(name.text) or name.text, year=name.meta_year, parent=parent) if parent else None
    spans = sorted(facts.spans)
    for a, b in zip([0, *(b for _, b in spans)], [*(a for a, _ in spans), len(name.text)]):
        if (title := _own_title(name, a, b)) is not None:
            break
    else:
        return None
    if facts.volume is not None and " " not in title:  # "AmazingStoriesVolume01Number01": only here
        title = re.sub(r"(?<=[a-zà-ž])(?=[A-ZÀ-Ž])", " ", title)
    if not bare and not _says_periodical(name, title, name.text[a:b], facts, pictures):
        return None
    return Guess(title, facts.number, facts.year or name.meta_year, facts.month, _topic(name, facts, b), False, "name",
                 facts.volume, edition, parent=parent)


def _reads_like_a_special(name: _Name) -> tuple[str, str] | None:
    """(the title before it, the topic) of a name with a special's word after an unknown title ("Example World
    Sonderheft 2024", "Example World Special Edition - Trains"): offered on the Dump card, never decided. The word
    has to be followed by the end, a number, a date or a dash ("Railways Special Interest" is a title)."""
    m = words().offer.match(name.folded)
    if m is None or not re.match(rf"\s*(?:$|[-:,(#\d]|{MARK}|{TAKEN})", name.marked[m.end():]):
        return None
    title = canonical_title(name.text[:m.end("t")])
    topic = _special(Known(title or ""), name.text[m.start("w"):], None).topic or _nice(m["w"])
    return (title, topic) if title else None


def _says_periodical(name: _Name, title: str, written: str, facts: Facts, pictures: bool | None) -> bool:
    """Whether a name without a known title is an issue's rather than a comic's, a book's or a document's: a volume
    and a number, a cover date with nothing after it, "nr 7" with a year. "nr 7" alone ("Room No. 13"), "#7" (a comic,
    a book's place in its cycle) and "May 2024" only after a title that says it is a periodical, and "#7" never in a
    file of pictures (``pictures``). A title cut inside a bracket ("The Last Moon (Star Saga") is none."""
    dates = facts.at is None  # "<Title> (May 2024)": the bracket of the date itself is open before it
    if any(written.count(a) > written.count(b) + dates for a, b in ("()", "[]")):
        return False
    if facts.volume is not None:
        return facts.said is not None
    if facts.at and _WORDS_NEXT.match(name.marked, _past_region(name.text, name.marked, facts.at[1])):
        return False  # "<Title> nr 3 Something"
    periodical = words().periodical.search(fold(title)) is not None
    if facts.said == "sign":
        return periodical and not pictures
    if facts.said == "volume":
        return periodical  # "Vol. 1" alone is a book's
    if facts.said == "word":
        return periodical or facts.year is not None
    if facts.at:
        return words().a_magazine.search(fold(title)) is not None or (periodical and facts.month is not None)
    if facts.dated == "slash" and facts.month is not None:
        rest = _NOISE.sub(" ", _BRACKETS.sub(" ", name.text[facts.end:]))
        return not re.search(r"[^\W_]", rest) and not re.search(r"[\d.]$", title)
    return periodical and (facts.dated == "name" or facts.season is not None)


def parse(text: str | None, *, generic: bool = False, bare: bool = False, known: str | None = None,
          meta_year: int | None = None, special_words: bool = True, own: tuple[Known, ...] = (), sure: bool = False,
          pictures: bool | None = None) -> Guess | None:
    """A magazine issue (or special) named by ``text`` (a file stem or an embedded title), or None. The number and the
    date are read by ``magazine_facts`` the same way for every title.

    * a short code (``magazine_titles.json``): "lm249", "lm249_epub" -> Linux Magazine 249;
    * a known title (``known_titles``, any spelling; ``own``: the user's library; ``known`` adds one, e.g. the
      library folder) followed by a number or a cover date ("Retro_Gamer_UK_187_2018", "CHIP May 2024"); words straight
      after a bare number make a special ("Retro Gamer 100 Games to Play Before You Die"); a known title with a special
      word and no number is a special too ("... - RETROGAMER SPECIAL"); a title marked "always", or one of ``own`` in two
      words or more, with any other words (``_known_special``);
    * ``generic`` (e-books and PDFs outside the comic folders): any other title that ``_says_periodical``;
    * ``bare`` (the intake folder: everything is a magazine): any title before a number or a date ("<Title> 249").
    ``sure``: the file is a magazine whatever its name says (the intake folder, the AI's answer, the user's library
    pick): a known title with any words is its special. ``special_words`` off (comic archives): a known title needs a
    number or a date ("Daredevil by Chip Zdarsky Special" is a comic) unless it is "always" one. Never a title alone,
    an edition ("Wydanie II") or a volume. ``meta_year``: the file's own year, for a name without one. ``pictures``: the
    file has no text on its pages (None: not known)."""
    if not text:
        return None
    raw = str(text)[:TEXT_MAX].strip()  # an embedded title can be megabytes
    from .data_lists import shipped

    code = re.fullmatch(r"(?i)(?P<code>[a-z]{2,4})[ _-]?(?P<n>\d{2,4})(?:[ _.-]+(?:epub|pdf|mobi|azw3|cbz|pl|en|hq|web))*",
                        raw)
    if code and (coded := shipped("magazine_titles").codes.get(code.group("code").lower())):
        return Guess(coded, _number(code.group("n")), meta_year, None, None, False, "code", known=True)
    raw = _tidy(raw)
    if not raw:
        return None
    folded = fold_places(raw)
    name = _Name(raw, folded, mark(folded), meta_year)
    titles = known_titles(own)
    patterns, folder = _patterns(titles), canonical_title(known)
    if folder:
        always = any(k.always and _squash(k.title) == _squash(folder) for k in titles)
        patterns = ((Known(folder, always), "", _title_pattern(folder)), *patterns)
    for i, (k, word, pattern) in enumerate(patterns):
        if word not in folded:
            continue
        for m in pattern.finditer(folded):
            start, end = m.span()
            place = _placed(name, start, k) if not (folder and i == 0 and start) else "part"
            supplement = _SUPPLEMENT.search(folded, 0, start)
            if place is None and not (supplement and folded[:start].rstrip().endswith(supplement[0])):
                continue
            if " -- " in raw[:start]:  # "<Book> -- <Title>, 2, 2025 -- ...": the title is the book's maker
                if not (k.always or sure):
                    continue
                return replace(_special(k, raw.split(" -- ")[0], meta_year), year=year_of(name.marked[end:]) or meta_year)
            if supplement:
                if not (special_words or bare):
                    return None
                facts = read(name.marked) or Facts()
                return Guess(k.title, None, facts.year or meta_year, facts.month, _nice(raw), True, "title", known=True)
            found = _issue(k, name, start, end, sure=sure or bare) \
                or _known_special(k, name, place, start, end, special_words=special_words, generic=generic,
                                  sure=sure or bare)
            if found is not None:
                return found
    return _of_any_title(name, bare=bare, pictures=pictures) if generic or bare else None


def detect(comic: Comic, *, generic: bool = True, sure: bool = False, pictures: bool | None = None) -> Guess | None:
    """A Dump file that looks like a magazine issue: its name first (the original one when the app renamed it),
    then the title embedded in the file ("LinuxMagazine nr 249 4LM0249"; a site tag like "downmagaz.net" is
    noise). ``generic``: the looser name patterns, for e-books and PDFs only; a comic archive (``COMIC_ARCHIVES``)
    never has them, neither for its name nor for its embedded title: only a title of the list or of the user's
    Magazines library, with a number or a date, makes it an issue.
    ``pictures``: a PDF whose pages have no text (None: not known): "#7" is a comic's number there. ``sure``: the file
    is a magazine whatever its name says (``named``)."""
    from .books import file_stem

    year = own_year(comic)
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
            if guess.year in (None, year):  # the year in the file's name over the one inside the file
                said = (year_of(mark(fold_places(_tidy(stem)))) for stem in stems)
                guess.year = next((y for y in said if y), guess.year)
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
    return Guess(canonical_title(name) or _nice(_tidy(file_stem(comic.file_name))) or comic.file_name,
                 year=own_year(comic))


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

@dataclass
class _Shelf:
    """What the folders above a file say: the title's folder, and the year, month, volume or "Specials" around it."""
    title: str | None = None
    year: int | None = None
    month: int | None = None
    volume: int | None = None
    special: bool = False


_YEARS = r"(?P<y>(?:18|19|20)\d\d)(?:\s*-\s*(?P<y2>(?:19|20)\d\d|\d\d(?!\d)))?"
# a folder that only sorts: "2024", "2019-2020", "2024-03", "03 March", "Volume 12", "E", "Issues"
_SORTS = re.compile(rf"(?P<ym>(?:19|20)\d\d)[-_. ](?P<m>0[1-9]|1[0-2])|{_YEARS}|\d{{0,2}}[\s._-]*(?P<mn>{MARK}+)?"
                    rf"(?:\s*(?P<my>(?:19|20)\d\d))?|(?:vol(?:ume)?|rocznik|jahrgang)\.?\s*(?P<v>\d+)"
                    r"|[a-z#]|issues?|numery|other|misc|unsorted|inne")
_FOLDER_DATE = re.compile(rf"[\s,-]*(?:[\[(]\s*(?:19|20)\d\d[^\])]*[\])]|(?:{MARK}+\s+)?(?:19|20)\d\d(?:\s*-\s*(?:19|20)\d\d)?)\s*$")


def _specials_folder(name: str) -> re.Match | None:
    """"Specials", "Wydania specjalne", "Sonderhefte", also with a year ("Specials 2023": group y)."""
    m = re.fullmatch(r"(?P<w>.*?)(?:\s+(?P<y>(?:19|20)\d\d))?", fold(name).strip())
    return m if m and (m["w"] in SPECIAL_DIRS or any(p.fullmatch(t) for t in (m["w"], m["w"].rstrip("se"))
                                                     for p in (words().special, words().extra))) else None


def _shelf(folders: tuple[str, ...], stem: str, *, trim: bool, titles: tuple[Known, ...] = ()) -> _Shelf:
    """The title's folder is the deepest one that does more than sort, or the one the file's name begins with
    ("Computers/<Title>/2024/file"). ``trim``: a date at its end is not the title's ("<Title> 2024", a folder of the
    user's own making), unless ``titles`` has the title with it ("Example 2000")."""
    out, named = _Shelf(), []
    for folder in folders:
        text = fold_places(folder.strip())
        if m := _specials_folder(folder):
            out.special, out.year = True, int(m["y"]) if m["y"] else out.year
        elif m := _SORTS.fullmatch(mark(text)) or _SORTS.fullmatch(text):
            year = m["ym"] or m["my"] or (None if m["y2"] else m["y"])
            month = ord(m["mn"][0]) - 0xE000 if m["mn"] else int(m["m"] or 0)
            out.year, out.month = int(year) if year else out.year, month if 1 <= month <= 12 else out.month
            out.volume = int(m["v"]) if m["v"] else out.volume
        else:
            named.append(folder)
    squashed, held = _squash(stem), _spellings(titles)
    for i, folder in enumerate(named):
        m = _FOLDER_DATE.search(mark(fold_places(folder))) if trim and _squash(folder) not in held else None
        if m and re.search(r"[^\W\d_]", folder[:m.start()]):
            named[i] = folder[:m.start()].strip(_EDGE)
    begins = [f for f in named if _squash(f) and squashed.startswith(_squash(f))]
    out.title = max(begins, key=lambda f: len(_squash(f))) if begins else named[-1] if named else None
    if out.title and trim and squashed == _squash(out.title):  # "<Title> 512/<Title> 512.pdf"
        out.title = re.sub(r"(?<=\w)\s+\d{2,4}$", "", out.title)
    return out


# the app's own names (``file_stem_for``) after the title: " 007-008 (2024-07)", " (2024-11-16)", " (2023) - Winter"
_OWN_NAME = re.compile(r"(?:\s+(?P<n>\d{3,4}|\d{1,4}[a-z]|\d{3,4}-\d{3,4}))?(?:\s+\((?P<y>(?:18|19|20)\d\d)(?:-(?P<m>\d\d)"
                       r"(?:-(?P<d>\d\d))?)?\))?(?:\s+-\s+(?P<t>.+))?")
_OWN_SPECIAL = re.compile(r"\s+-\s+(?P<t>.+?)(?:\s+\((?P<y>(?:18|19|20)\d\d)\))?")


def _own_name(title: str, stem: str, special: bool) -> Guess | None:
    """A file named by the app (``destination``) read back as it was written; None for any other name."""
    at = len(title) if fold_places(stem).startswith(fold_places(title)) else None
    if at is None:
        return None
    if special:
        m = _OWN_SPECIAL.fullmatch(stem, at)
        if m is None:
            return None
        topic, edition = _take_edition(m["t"])
        return Guess(title, None, int(m["y"]) if m["y"] else None, None, topic or None, True, "folder", edition=edition)
    m = _OWN_NAME.fullmatch(stem, at)
    if m is None or not (m["y"] or (m["n"] and not YEAR_FOLDER.fullmatch(m["n"]))) or (m["m"] and not 1 <= int(m["m"]) <= 12):
        return None
    number = plain_number(m["n"]).lstrip("0") or "0" if m["n"] else f"{m['y']}-{m['m']}-{m['d']}" if m["d"] else None
    return Guess(title, number, int(m["y"]) if m["y"] else None, int(m["m"]) if m["m"] else None, m["t"], False, "folder")


def _in_folder(title: str, stem: str, year: int | None) -> Guess | None:
    """A file in its magazine's folder named without the title: "512", "March", "2024-03-16", "03 - March",
    "Nr 7 - The Cover Story". ``year``: the year folder's, for a name that gives only the month. None: the name has the
    title or says something else first."""
    text = _tidy(stem)
    folded = fold_places(text)
    if _title_pattern(title).search(folded):
        return None
    marked = mark(folded)
    if year and year_of(marked) is None:
        text, marked = f"{text} {year}", f"{marked} {year}"
    if m := re.match(rf"0?(\d\d?)[\s._-]+(?={MARK})", marked):  # "06 June 2019" sorts by the month, no day
        if ord(marked[m.end()]) - 0xE000 == int(m[1]):
            text, marked = text[m.end():], marked[m.end():]
    facts = read(marked, titled=True)
    if facts is None or not _BETWEEN.fullmatch(marked, 0, facts.start):
        return None
    return Guess(title, facts.number, facts.year, facts.month, _topic(_Name(text, "", marked), facts), False, "folder",
                 facts.volume)


def _layout_guess(library: Library, path: Path) -> Guess | None:
    """A file by its folders and its name: the app's own layout ("<Title>/<Year>/<Title> <NNN> (<YYYY-MM>).ext",
    "<Title>/Specials/<Title> - <special> (<YYYY>).ext"), a user's own tree ("Computers/<Title>/2024/March.pdf") or
    ``Dump/Magazines/<Title>/file``. The title is the folder's (``_shelf``), the year folder dates what the name does
    not; a library the app lays out itself keeps the folder's name as it is ("Example 2000")."""
    from .books import file_stem

    folders, stem = _rel_parts(library, path)[:-1], file_stem(path.name)
    if library.is_dump:
        folders = folders[1:]
    own = library_titles(object_session(library))
    trim = library.is_dump or library.in_place
    shelf = _shelf(folders, stem, trim=trim, titles=known_titles(own)) if folders else _Shelf()
    if shelf.title is None:
        guess = parse(stem, generic=True, bare=True, own=own)
        if guess is None and shelf.month:  # "2024-03/<Title>.pdf"
            guess = Guess(canonical_title(stem) or stem, str(shelf.month), None, shelf.month)
    else:
        title = canonical_title(shelf.title) or shelf.title
        guess = _own_name(title, stem, shelf.special) or _own_name(shelf.title, stem, shelf.special) \
            or (None if shelf.special else _in_folder(title, stem, shelf.year)) \
            or parse(stem, generic=True, bare=True, known=title, own=own)
        if guess is None and not library.is_dump:
            guess = Guess(title, None, None, None, _nice(stem) if shelf.special else None, shelf.special, "folder")
        elif guess is None or (library.is_dump and guess.why == "code"):
            return guess
        if not (library.is_dump and guess.known and _squash(title) not in _spellings(known_titles(own))):
            if guess.special and not same_title(guess.title, title):
                of_another = special_of(title, known_titles(own))
                if of_another and of_another[1]:  # a special's own folder: a series of its own until it is joined
                    guess.special, guess.topic = False, None
            guess.title = title  # the folder names the magazine; in the Dump not over a known title in the name
    if guess is not None:
        if shelf.special and not guess.special:
            guess.special, guess.topic, guess.number = True, guess.topic or guess.number, None
        guess.year, guess.volume = guess.year or shelf.year, guess.volume or shelf.volume
    return guess


def scan_guess(library: Library, path: Path, meta_title: str | None, meta_year: int | None) -> Guess | None:
    """What the scanner files a magazine under: the folders and the name (``_layout_guess``), then the embedded title,
    then the folder alone. ``meta_year``: the file's own year, for a name and folders that give none."""
    guess = _layout_guess(library, path)
    folders = _rel_parts(library, path)[1:-1] if library.is_dump else ()
    folder = _shelf(folders, "", trim=True, titles=known_titles()).title
    if guess is None and meta_title:
        guess = parse(meta_title, generic=True, bare=True, known=folder, own=library_titles(object_session(library)))
        if guess is not None and folder and guess.why != "code":
            guess.title = canonical_title(folder) or folder
    if guess is None and folder:
        guess = Guess(canonical_title(folder) or folder, why="folder")
    if guess is not None and guess.year is None:
        guess.year = meta_year
    return guess


_KEPT = ("series_name", "number", "volume", "year", "month", "title", "special")
_SIDE_KEYS = {"series_name": "series", "publisher_name": "publisher"}  # where a sidecar's key is not the column's name


def stored_reading(comic: Comic, library: Library) -> dict | None:
    """What a file already in a Magazines library is filed as, taken before a rescan reads its name again: the same file
    in the same place keeps it, so a better reader never moves an issue on its own (the corrections review offers
    that). None for a new file, a renamed or moved one, and the Dump: read from the name."""
    if library.is_dump or comic.id is None or not comic.series_name or inspect(comic).attrs.path.history.deleted:
        return None
    return {field: getattr(comic, field) for field in _KEPT}


def own_year(comic: Comic) -> int | None:
    """The year a file itself gives: none for a PDF, whose creation date is no cover date (often a year off), unless
    the user typed it."""
    return comic.year if (comic.file_ext or "").lower() != ".pdf" or "year" in _locked(comic) else None


def apply_scan(comic: Comic, library: Library, path: Path, side: dict | None, locked: set[str],
               kept: dict | None = None) -> None:
    """The scanner's last step for a magazine (``scanner._read_contents_now``): series, number, year, month and
    topic from ``scan_guess`` (or as the row had them: ``kept``, ``stored_reading``) where the sidecar and the user's
    locks leave them; format "issue"; specials; no ComicVine and no automatic AI fill ("skipped")."""
    from .books import file_stem
    from .filename_parser import number_value

    side = side or {}
    meta_title = None if is_site_tag(comic.title) else comic.title
    if is_site_tag(comic.series_name) and "series_name" not in locked and not side.get("series"):
        comic.series_name = None
    if kept is None:
        guess = scan_guess(library, path, meta_title, own_year(comic)) \
            or Guess(canonical_title(meta_title) or _nice(file_stem(path.name)) or file_stem(path.name))
        values = {"series_name": guess.title, "number": guess.number, "year": guess.year, "month": guess.month,
                  "title": guess.topic}
        if guess.volume is not None:
            values["volume"] = guess.volume
        if guess.edition and not comic.edition:
            values["edition"] = guess.edition
        if guess.publisher and not comic.publisher_name:
            values["publisher_name"] = guess.publisher
        # the current name and place decide (a rename or a move into "<Title>/<Year>/" makes it an issue again);
        # only the user's own choice (``set_special``: locked) is kept. A sidecar's "special" without that lock
        # is a copy of an earlier automatic value, not a decision.
        special = bool(guess.special)
    else:
        values, special = dict(kept), bool(kept["special"])
        values.pop("special")
    for field, value in values.items():
        if field in locked or side.get(_SIDE_KEYS.get(field, field)) not in (None, ""):
            continue
        setattr(comic, field, value)
    if "number" not in locked:
        comic.number_value = number_value(comic.number)
    comic.number_kind = "issue" if comic.number else "none"
    if "format" not in locked:
        comic.format = magazine_format(comic.file_ext)
    if "special" not in locked:
        comic.special = special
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


def decides(guess: Guess, comic: Comic) -> bool:
    """Whether a name sends its file to Magazines alone: it holds a title of the list or of the user's Magazines library,
    or the file has an ISSN (and no ISBN: a book of a numbered series has both). Any other name that looks like an
    issue's ("Example World 05/2024") only gets the card's "Magazine?" chip, and the user decides."""
    from .kind_evidence import stored

    return guess.known or bool((comic.issn or stored(comic).get("issn")) and not comic.isbn)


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
    issue's number again, a numbered issue has none as a special, and "Example World Sonderheft 2024" is one of "Example
    World" (``Guess.parent``)."""
    if special == guess.special:
        return guess
    if special and guess.parent:
        return replace(guess, special=True, title=guess.parent[0], topic=guess.parent[1], number=None)
    if special:
        topic = guess.topic or (f"{guess.number}" if guess.number else None)
        return replace(guess, special=True, number=None, topic=topic)
    m = re.match(r"^(\d{1,4})\s+(.*)$", guess.topic or "")
    return replace(guess, special=False, number=_number(m.group(1)) if m else None,
                   topic=(m.group(2) if m else guess.topic) or None)


def _reading(comic: Comic) -> Guess | None:
    """What a Dump file that goes to Magazines is: by its folders and name in the intake folder, else ``named``."""
    path = Path(comic.path)
    if in_dump_area(comic.library, path):
        return scan_guess(comic.library, path, None if is_site_tag(comic.title) else comic.title, own_year(comic))
    return named(comic)


def propose(db: Session, item: OrganizeItem, comic: Comic, auto: dict) -> None:
    """``organizer.propose``: a magazine's automatic values. Everything in ``Dump/Magazines`` goes to the
    Magazines library; a file elsewhere whose name or embedded title is an issue's (``hint``) too, marked ``HINT``, when
    that is enough (``decides``), else it is only marked ``MAYBE``; and a file the votes (the AI) or the user sent there
    gets its series, number and topic from its name (``named``), never the whole name as the series when it holds a
    known title. A user's library choice on the file is never overridden; a file that stops looking like a magazine (or
    the user chose Books) loses the special flag this proposal gave it."""
    edited = _edited(item)
    library = magazine_library(db)
    guess = None
    by_name = maybe = False
    if library is not None and comic.library is not None and comic.library.is_dump:
        if in_dump_area(comic.library, Path(comic.path)):
            guess = _reading(comic)
        elif "library_id" not in edited or item.library_id == library.id:
            guess = hint(db, comic)
            going = item.library_id if "library_id" in edited else auto.get("library_id")
            if guess is not None and going != library.id and not decides(guess, comic):
                guess, maybe = None, True
            by_name = guess is not None
            if guess is None and going == library.id:
                guess = _reading(comic)
    marks = set(edited)
    locked = _locked(comic)
    (marks.add if maybe else marks.discard)(MAYBE)
    (marks.add if guess is not None and guess.parent else marks.discard)(PARENT)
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
                 "title": guess.topic, "format": magazine_format(comic.file_ext),
                 "publisher": auto.get("publisher") or guess.publisher or ""})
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
    from .library import settle_collected
    from .organizer import comic_format

    if library is not None and "format" not in _locked(comic):
        comic.format = comic_format(comic, library)
        settle_collected(comic, library)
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


def numbers_start_again(db: Session, series_id: int | None) -> bool:
    """A magazine whose issues count from 1 again every year or volume: a number alone names no issue of it."""
    from .magazine_order import numbering

    series = db.get(Series, series_id) if series_id else None
    if series is None or series.library is None or series.library.kind != KIND_MAGAZINE:
        return False
    return numbering(db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.trashed.is_(False)))) is not None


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
    """What the Dump card shows: {hint, special, month, edition, parent} for a proposal going to Magazines, else None.
    ``parent``: the title a name reads like a special of ("Example World" for "Example World Sonderheft 2024")."""
    if db is None or item is None or not item.library_id:
        return None
    library = db.get(Library, item.library_id)
    if library is None or library.kind != KIND_MAGAZINE:
        return None
    parent = None
    if PARENT in _edited(item) and not comic.special:
        parent = (guess := _reading(comic)) and guess.parent and guess.parent[0]
    return {"hint": hinted(db, item), "special": bool(comic.special), "month": comic.month,
            "edition": comic.edition, "parent": parent}


# --- a special filed as a magazine of its own --------------------------------------------------------------------

APART = "_magazines_apart"  # setting: [library id, series key] of the series the user keeps on their own


def _belongs(db: Session, series: Series, rows: list) -> tuple[object, str] | None:
    """(the row of the title's own series, the topic) for a series filed beside its magazine (``special_of``); None for
    one whose issues are numbered over several years (a magazine of its own after all) or that the user named."""
    from .filename_parser import series_key

    if series.name_locked and series.name_locked_by != LOCK_MERGE:
        return None
    others = [r for r in rows if r.id != series.id]
    # one table for every series of the library: a table without the series asked about, made anew for each, took seconds
    titles, name = known_titles(tuple(Known(r.name, own=True) for r in rows if r.name)), _squash(series.name)
    itself = name in _spellings(known_titles()) and not any(_squash(r.name or "") == name for r in others)
    found = special_of(series.name, titles, itself)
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


def no_topic(text: str | None) -> bool:
    """No title at all: empty, a site tag ("example.net") or the filler of an e-book program ("Nieznany")."""
    return not text or is_site_tag(text) or _NO_AUTHOR.fullmatch(f" - {text}") is not None


def says_nothing(text: str | None, magazine: str) -> bool:
    """A title that is only the file's name or no title: "Example Weekly The Book of Bikes 2023", "example.net"."""
    return no_topic(text) or _title_pattern(magazine).match(fold(text)) is not None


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
    own_title = comic.title if "title" in locked or not says_nothing(comic.title, magazine) else None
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
                  topic: str | None, edition: str | None = None) -> str:
    """"Linux Magazine 249 (2024-05)", "Linux Magazine 249", "CHIP (2024-05)",
    "Retro Gamer - 100 Games to Play Before You Die, 9th Edition (2023)": two editions of a bookazine are two files."""
    if special:
        if edition and _take_edition(topic or "")[1] is None:
            topic = f"{topic}, {edition}" if topic else edition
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
    from .organizer import safe_folder

    title = safe_folder(comic.series_name or "Unknown Magazine")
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
    from .organizer import _safe_component, safe_file_name, safe_folder

    title = _safe_component(item.series or comic.series_name or "Unknown Magazine")
    folder = safe_folder(title)
    ext = comic.file_ext or Path(comic.file_name).suffix
    if db is not None and not comic.special and (same := _same_issue(db, library, item, comic)) is not None:
        from .book_file_names import beside
        from .books import file_stem

        return Path(same.path).parent / beside(file_stem(same.file_name), "", ext)
    month = comic.month if comic.month and item.year and (comic.year in (None, item.year)) else None
    stem = file_stem_for(title, item.number, item.year, month, bool(comic.special),
                         item.title if comic.special or not item.number else None, comic.edition)
    name = safe_file_name(stem, ext)
    if comic.special:
        return Path(library.path, folder, SPECIALS_DIR, name)
    if item.year:
        return Path(library.path, folder, str(item.year), name)
    return Path(library.path, folder, name)


def _same_issue(db: Session, library: Library, item: OrganizeItem, comic: Comic) -> Comic | None:
    """The library's issue (its own row) of the same magazine and number in another file type, the same year when both
    know it; None without a number, and none for a number alone when the magazine counts from 1 again every year or
    volume (``numbers_start_again``, as in ``replace``)."""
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
        if not (item.year and other.year or comic.volume and other.volume) and numbers_start_again(db, other.series_id):
            continue
        return other
    return None


def after_accept(db: Session, comic: Comic, library: Library, dest: Path) -> None:
    """After an accept into Magazines: the other formats of the same issue in that folder become one item
    (``book_files.regroup``, database only)."""
    from . import book_files

    book_files.regroup(db, library, dest.parent)
