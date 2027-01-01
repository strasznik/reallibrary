"""Extracts series / number / year / format hints from comic file names.

Examples it understands::

    The Amazing Spider-Man 001 (2018) (Digital) (Zone-Empire).cbr
    Saga Vol. 1 TPB (2012).cbz          -> series "Saga", vol 1, tpb
    Spider man Vol2.cbz                 -> series "Spider man", vol 2
    X-Men Omnibus Vol. 2 (2020).cbz     -> series "X-Men", vol 2, omnibus
    Berserk v01 (2003) (Digital).cbz    -> series "Berserk", vol 1
    Chainsaw Man - Ch. 097.cbz          -> series "Chainsaw Man", chapter 97
    Amazing Spider-Man v2 #036.cbz      -> series volume 2, issue 36

The volume and chapter words of other languages and scripts, and ranges, are ``volume_words``.
"""

import functools
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

from . import volume_words
from .series_dictionary import DOCTOR_NAMES, EPIC_LINES, EPIC_QUALIFIERS, MASTERWORKS, PREFIX_LINES


@dataclass
class ParsedName:
    series: str = ""
    number: str | None = None
    number_kind: str = "none"  # issue | vol | chapter | none
    volume: int | None = None  # series volume ("v2" next to an issue number)
    year: int | None = None
    count: int | None = None  # "(01 of 06)"
    title: str | None = None
    format_hint: str | None = None  # one_shot | annual | tpb | omnibus
    tags: list[str] = field(default_factory=list)
    month: int | None = None  # a cover date written as yyyymm after the number ("Title_001_195211")
    publisher: str | None = None  # "(Publisher, 1951)", or "(Image)" / "[Viz]": a comics publisher of the shared list
    last: str | None = None  # the end of a range in one file: "c001-010" is chapter 1, last 10


_FORMAT_WORDS = [
    (r"omnibus", "omnibus"),
    (r"trade\s+paper\s*back|tpb", "tpb"),
    (r"hard\s*cover|hc", "tpb"),
    (r"deluxe(?:\s+edition)?|compendium|absolute\s+edition", "tpb"),
    (r"graphic\s+novel|ogn|gn", "tpb"),
    (r"one[\s-]?shot", "one_shot"),
]
_FORMAT_RE = [(re.compile(rf"(?<![\w-])(?:{p})(?![\w-])", re.I), f) for p, f in _FORMAT_WORDS]
# 1.7: "Annual" says the format but stays in the series name ("X Annual" is a series of its own, library.is_annual),
# so it is no format word above; "Annuals" (plural) names a collection of them
_ANNUAL_WORD = re.compile(r"(?<![\w-])annual(?![\w-])", re.I)

_NOISE_PAREN = re.compile(
    r"digital|webrip|web-dl|c2c|scan|empire|zone|dcp|minutemen|f\d+|\bhd\b|\bhq\b|"
    r"repack|cover|variant|fixed|\bpl\b|\beng?\b|polish|english|\d+p\b",
    re.I,
)

_VOL_RE = re.compile(r"(?<![\w])(?:vol(?:ume)?|v|tom|t(?=\.))\.?\s*(\d{1,4}(?:\.\d+)?)(?![\w])", re.I)
_CH_RE = re.compile(r"(?<![\w])(?:ch(?:apter)?|c|rozdzia[łl]|rozdz)\.?\s*(\d{1,4}(?:\.\d+)?)(?![\w])", re.I)
# new forms: a chapter in parts ("Ch. 12a"); "c12a" is no chapter
_CH_PART_RE = re.compile(r"(?<![\w])(?:(?:ch(?:apter)?|rozdzia[łl]|rozdz)\.?\s*(?=\d{1,4}(?:\.\d+)?[a-d]?(?!\w))"
                         r"|c\.?\s*(?=\d{1,4}(?:\.\d+)?(?!\w)))(\d{1,4}(?:\.\d+)?[a-d]?)(?![\w])", re.I)
_HASH_RE = re.compile(r"#\s*(-?\d+(?:\.\d+)?[a-z]?|½)", re.I)
_OF_RE = re.compile(r"\b(\d{1,3})\s*(?:of|z)\s*(\d{1,3})\b", re.I)
_TRAILING_NUM_RE = re.compile(r"(?:^|\s)(-?\d{1,4}(?:\.\d+)?[a-z]?)$", re.I)
_YEAR_RE = re.compile(r"^(19[3-9]\d|20\d\d)$")
_PART_RE = re.compile(r"(?<![\w])part\.?\s*(\d{1,3})(?![\w.])", re.I)
# "#nn", "#xx", "#??": a release's template for "no number" (the issue has none)
_HASH_PLACEHOLDER = re.compile(r"#\s*(?:n+|x+|\?+)(?![\w?])", re.I)
# "... 001 195211" (a cover date yyyymm after the number) or "... 035 1947 c2c Handle" (a year, then source tags)
_TRAIL_DATE = re.compile(r"^(?P<head>.*\S\s+\d{1,4})\s+(?P<y>\d{4})(?P<m>\d{2})?(?:\s+(?P<rest>\S.*))?$")
_BARE_RANGE = re.compile(r"\s(0\d{1,3})-(\d{2,4})$")  # "Title 001-010"
_BETWEEN_DASHES = re.compile(r"(\d{2,4}(?:\.\d)?)(?=\s+[-–—]\s|$)")
# "(Publisher, 1951)": a name and a year in one bracket
_PUBLISHER_YEAR = re.compile(r"^(?P<p>[^\d,()]*[A-Za-zÀ-ž][^,()]*?)\s*,\s*(?P<y>\d{4})$")
# ... and what else stands there: a season or a cover month ("(November, 1951)"), an edition ("(Second Edition, 2010)")
_SEASONS = frozenset("spring summer autumn fall winter wiosna lato jesień zima frühling sommer herbst printemps été "
                     "automne hiver primavera verano otoño invierno".split())
_SHORT_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)} | {"sept": 9}
_NO_PUBLISHER = re.compile(r"^(?:part|book|chapter|volume|issue|story|cz[eę][sś][cć])\b"
                           r"|\b(?:edition|printing|reprint|wydanie|auflage|ausgabe)$", re.I)


def _plausible_year(value: str | int, oldest: int = 1930) -> int | None:
    try:
        y = int(value)
    except (TypeError, ValueError):
        return None
    return y if oldest <= y <= date.today().year + 1 else None


# The oldest year a name may state in brackets ("Picture Book (1913)", "Strip 001 (1895)", "(1857-01-03)"): comics,
# magazines and picture books of the 19th century exist. A new form (``new_forms``): files read before keep the 1930
# floor. A bare number outside brackets keeps it always ("Title 1865" may be a number).
OLDEST_BRACKET_YEAR = 1800


def _old_enough(value: str) -> int | None:
    """A year of a cover date written next to a number: 1900 to this year (the oldest comics are older than
    ``_plausible_year`` allows)."""
    y = int(value)
    return y if 1900 <= y <= date.today().year else None


_BRACKET_YEAR = re.compile(r"\((?:[^(),]*,\s*)?(?:1[89]|20)\d\d(?:-\d\d)*\)")
_BARE_MARKER = re.compile(r"(?:digital(?:-\w+)*|hd|retail)$", re.I)


def _only_source(text: str, sources) -> bool:
    """Every word says where the file came from: "Digital", "Webrip", "digital Zone-Empire"; not "Digital Love"."""
    return all(_BARE_MARKER.match(word) or sources.is_source(word) for word in text.split())


def _without_source_tail(text: str, sources) -> str:
    """"Rocket Mole 001 (2016) Digital (Group)" -> "Rocket Mole 001 (2016) (Group)": source words outside brackets
    after the year in brackets, which would stand between the number and the end of the name."""
    for m in _BRACKET_YEAR.finditer(text):
        tail = text[m.end():]
        if _only_source(re.sub(r"\([^)]*\)", " ", tail), sources):
            return text[:m.end()] + " " + " ".join(re.findall(r"\([^)]*\)", tail))
    return text


def _trailing_date(series_part: str, sources) -> tuple[str, int, int | None] | None:
    """("Rocket Mole 001", 1952, 11) for "Rocket Mole 001 195211"; ("Jolly Puddle Comics 035", 1947, None) for
    "Jolly Puddle Comics 035 1947 c2c Handle": a year (with a month) after a number, followed by nothing or by source
    tags that start with a known marker (``source_tags``: a quality marker, a group, a site); the words after it
    are source tags too (a handle is never part of the series). None when the name is not of that form."""
    m = _TRAIL_DATE.match(series_part.strip())
    if not m or _old_enough(m.group("y")) is None:
        return None
    month = int(m.group("m")) if m.group("m") else None
    if month is not None and not 1 <= month <= 12:
        return None
    rest = m.group("rest")
    if rest is not None and not sources.is_source(rest.split()[0]) and not _only_source(rest, sources):
        return None
    if rest is None and month is None:
        return None  # "X 001 1989": as before (the trailing-number rules below)
    return m.group("head"), int(m.group("y")), month


def _cover_month(text: str) -> tuple[bool, int | None]:
    """(is a month or a season, the month) of a word before a year: "November" -> (True, 11), "Fall" -> (True, None)."""
    from .highlight_parsers import MONTHS

    word = text.strip(" .").casefold()
    month = MONTHS.get(word) or _SHORT_MONTHS.get(word)
    return month is not None or word in _SEASONS, month


def _listed_comics_publisher(text: str) -> bool:
    """A bracket that names a comics or manga publisher of the shared list ("(Image)", "[Viz]"): only that list says
    so, any other word in brackets is a tag."""
    from .publisher_list import resolve

    entry = resolve(text)
    return entry is not None and bool({"comics", "manga"} & set(entry.kinds))


def _names_publisher(text: str) -> bool:
    """The words before the year of "(..., 1951)" may be a publisher: one the shared list knows, else no edition
    ("Second Edition", "Part One") and no place ("Paris")."""
    from .publisher_list import resolve
    from .publisher_places import all_places

    return resolve(text) is not None or not (_NO_PUBLISHER.search(text) or all_places(text))


def clean_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _strip_separators(text: str) -> str:
    return text.strip(" -–—_:,.#").strip()


def number_value(number: str | None) -> float | None:
    if number is None:
        return None
    n = number.strip().lower()
    if n == "½":
        return 0.5
    m = re.match(r"^(-?\d+(?:\.\d+)?)([a-z]?)$", n)
    if not m:
        return None
    value = float(m.group(1))
    if m.group(2):  # 12a, 12b -> 12.01, 12.02
        value += (ord(m.group(2)) - ord("a") + 1) / 100
    return value


# "GetComics.INFO", "www.example.com" as a separate word (never "Vol.2" or "No.1": a known top-level domain)
_SITE_TAG = re.compile(r"(?<!\S)(?:www\.)?(?:getcomics|[a-z0-9][a-z0-9-]*\.(?:com|net|org|info|to|cc|xyz|io|ws|me))"
                       r"(?:\.(?:info|com|net|org))?(?!\S)", re.I)


@functools.lru_cache(maxsize=8)
def _site_words(sites: tuple[str, ...]) -> re.Pattern:
    """The shipped and added download sites as separate words, with or without a domain ending."""
    alt = "|".join(re.escape(s) for s in sorted(sites, key=len, reverse=True))
    return re.compile(rf"(?<!\S)(?:www\.)?(?:{alt})(?:\.[a-z]{{2,6}}){{0,2}}(?!\S)", re.I)


def source_tags():
    """Groups, sites and quality markers of file names (services/data_lists.py)."""
    from .data_lists import source_tags as table

    return table()


_PLACEHOLDER_NUMBER = re.compile(r"^[\[({<]?\s*(?:n+|x+|#+|\?+)\s*[\])}>]?$", re.I)


def real_number(value: str | None) -> str | None:
    """None for a template left unfilled by a release group ("[nn]", "xx", "??") instead of a number."""
    if value is None or _PLACEHOLDER_NUMBER.match(str(value).strip()):
        return None
    return value


def real_volume(value: int | None) -> int | None:
    """ComicInfo <Volume> is a volume number or a start year; some groups put a ComicVine volume id there."""
    return value if value is not None and 0 <= value <= 2100 else None


def normalize_number(number: str) -> str:
    """'001' -> '1', '012.50' -> '12.5'; keeps letters ('12a')."""
    m = re.match(r"^(-?)0*(\d+)(?:\.(\d+?)0*)?([a-z]?)$", number.strip().lower())
    if not m:
        return number.strip()
    sign, whole, frac, letter = m.groups()
    out = f"{sign}{whole}"
    if frac:
        out += f".{frac}"
    return out + letter


def parse_filename(file_name: str, *, new_forms: bool = True, folder: bool = False) -> ParsedName:
    """Series, number, year and the rest from a comic's file name. ``new_forms`` off: without the forms added
    later (a yyyymm cover date or a year with source tags after the number, "#nn", "(Publisher, 1951)", a bracketed
    year before 1930, the volume and chapter words, ranges and square brackets of ``volume_words``), so a rescan of a
    file already in a library reads it as it was read when it came in. ``folder``: the name of a folder, whose numbered
    files would all become one series if "Example Book One" and "Example Book Two" were volumes of "Example"."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", file_name)
    # file systems and scene names write "'" and ":" as "_": "Heaven_s on Fire", "Batman_ Year One"
    stem = volume_words.apostrophes(stem) if new_forms else re.sub(r"(?<=[A-Za-z])_(?=(s|t|re|ll|ve|d|m)\b)", "'", stem)
    stem = re.sub(r"(?<=\w)_ (?=\S)", ": ", stem)
    text = stem.replace("_", " ")
    # "The.Walking.Dead.001" -> spaces, but keep "Vol." / "Ch." style dots
    if " " not in text and text.count(".") >= 2:
        text = text.replace(".", " ")
    out = ParsedName()
    brackets = volume_words.Brackets()
    if new_forms:
        text, brackets = volume_words.read_brackets(text, out)

    sources = source_tags()  # app/data/source_tags.json + the install's extra_source_tags

    def square(m: re.Match) -> str:
        """[Group] and {tags}: dropped, but "[Viz]" names the publisher."""
        inner = m.group(0)[1:-1].strip()
        if new_forms and out.publisher is None and not sources.is_source(inner) and _listed_comics_publisher(inner):
            out.publisher = inner
        return " "

    text = re.sub(r"\[[^\]]*\]|\{[^}]*\}", square, text)
    # a download site's name outside brackets ("... (1991) GetComics.INFO"): not part of the series
    text = _SITE_TAG.sub(" ", text)
    if sources.sites:
        text = _site_words(sources.sites).sub(" ", text)

    # Parenthesised groups: years, "(of 6)", format words, noise
    oldest = OLDEST_BRACKET_YEAR if new_forms else 1930

    def paren(m: re.Match) -> str:
        inner = m.group(1).strip()
        if out.year is None and (y := _plausible_year(inner[:4] if re.match(r"^\d{4}(-\d{2})?", inner) else inner,
                                                      oldest)):
            out.year = y
            return " "
        if of := _OF_RE.search(inner):
            out.count = int(of.group(2))
            return " "
        if m_of := re.fullmatch(r"(?:of|z)\s*(\d{1,3})", inner, re.I):
            out.count = int(m_of.group(1))
            return " "
        if new_forms and (pub := _PUBLISHER_YEAR.match(inner)) and out.year is None and (y := _plausible_year(pub.group("y"), oldest)):
            name = pub.group("p").strip()
            dated, month = _cover_month(name)
            if dated:  # "(November, 1951)", "(Summer, 1990)": a cover date
                out.year, out.month = y, month
                return " "
            if not (_NOISE_PAREN.search(name) or sources.is_source(name) or _OF_RE.search(name)
                    or re.match(r"(?:of|z)\s*\d", name, re.I) or any(rx.search(name) for rx, _f in _FORMAT_RE)):
                out.year = y
                if out.publisher is None and _names_publisher(name):
                    out.publisher = name  # "(Avon, 1951)"
                return " "
        for rx, fmt in _FORMAT_RE:
            if rx.search(inner):
                out.format_hint = out.format_hint or fmt
                return " "
        if not _NOISE_PAREN.search(inner) and not sources.is_source(inner):
            if new_forms and out.publisher is None and _listed_comics_publisher(inner):
                out.publisher = inner  # "(Image)", "(Dark Horse)"
            else:
                out.tags.append(inner)
        return " "

    if new_forms and not folder:
        text = _without_source_tail(text, sources)
    text = re.sub(r"\(([^)]*)\)", paren, text)
    if new_forms:
        if out.year is None and brackets.year and _plausible_year(brackets.year):
            out.year, out.month = brackets.year, out.month or brackets.month
        text = volume_words.canonical(text if folder else volume_words.spelled_volume(text), out)
        text = text if folder else volume_words.issue_word(text)
    # brackets read: an "Annual" inside them is a note ("#04a (Example Annual #01)", a reprint), not the format
    annual_word = bool(_ANNUAL_WORD.search(text))

    # Loose "1 of 6"
    if of := _OF_RE.search(text):
        out.count = int(of.group(2))
        text = text[: of.start()] + " " + of.group(1) + " " + text[of.end():]

    # Format keywords anywhere in the name
    for rx, fmt in _FORMAT_RE:
        if rx.search(text):
            out.format_hint = out.format_hint or fmt
            text = rx.sub(" ", text)
    text = clean_spaces(text)

    # Title after " - " that follows the number: "Batman 001 - Court of Owls"
    series_part, number_found = text, False

    # 0.70 ("X Omnibus Part 01"): a collected edition numbered as a part is that volume of the series, never
    # a series named "X Part"; only with a format word (an issue's "Part 2" may be a story's part)
    if out.format_hint in ("omnibus", "tpb") and not _HASH_RE.search(series_part) and not _VOL_RE.search(series_part):
        series_part = _PART_RE.sub(r" Vol. \1", series_part, count=1)

    # "#nn": the issue has no number; the name before it is the series (a number in it stays there)
    placeholder = _HASH_PLACEHOLDER.search(series_part) if new_forms and not _HASH_RE.search(series_part) else None
    if placeholder:
        rest = series_part[placeholder.end():]
        series_part = series_part[:placeholder.start()]
        number_found = True
        _set_title(out, rest)

    # 1) explicit issue number "#12"
    hash_m = _HASH_RE.search(series_part) if not placeholder else None
    vol_m = _VOL_RE.search(series_part) if not placeholder else None
    ch_m = (_CH_PART_RE if new_forms else _CH_RE).search(series_part) if not hash_m and not placeholder else None

    if hash_m:
        out.number = normalize_number(hash_m.group(1))
        out.number_kind = "issue"
        rest = series_part[hash_m.end():]
        if new_forms and out.year is None and _YEAR_RE.fullmatch(rest.strip()):
            out.year = _plausible_year(rest.strip())  # "Example nr 12 2019", "Example #12 2019"
        series_part = series_part[: hash_m.start()]
        number_found = True
        if vol_m and vol_m.start() < hash_m.start():
            out.volume = int(float(vol_m.group(1)))
            series_part = series_part[: vol_m.start()] + series_part[vol_m.end():]
        _set_title(out, rest)
    elif ch_m and (not vol_m or ch_m.start() > vol_m.start()):
        out.number = normalize_number(ch_m.group(1))
        out.number_kind = "chapter"
        rest = series_part[ch_m.end():]
        series_part = series_part[: ch_m.start()]
        if vol_m and vol_m.start() < ch_m.start():
            out.volume = int(float(vol_m.group(1)))
            series_part = series_part[: vol_m.start()] + series_part[vol_m.end():]
        number_found = True
        _set_title(out, rest)
    elif vol_m:
        after = series_part[vol_m.end():]
        trailing = re.match(r"^\s*(\d{1,4}(?:\.\d+)?[a-z]?)(?:\s|$)", after)
        if new_forms and trailing and out.year is None and _YEAR_RE.match(trailing.group(1)):
            # "Title.Vol.03.2019.Digital": the year, not issue 2019
            out.number, out.number_kind = normalize_number(vol_m.group(1)), "vol"
            out.year = int(trailing.group(1))
            rest = re.sub(r"^\s*(?:digital|webrip|hd|retail)\b.*$", "", after[trailing.end():], flags=re.I)
        elif trailing:  # "Amazing Spider-Man v2 036"
            out.volume = int(float(vol_m.group(1)))
            out.number = normalize_number(trailing.group(1))
            out.number_kind = "issue"
            rest = after[trailing.end():]
        else:  # "Saga Vol. 1", "Spider man Vol2"
            out.number = normalize_number(vol_m.group(1))
            out.number_kind = "vol"
            rest = after
        series_part = series_part[: vol_m.start()]
        number_found = True
        _set_title(out, rest)

    if new_forms and not number_found and out.year is None and (dated := _trailing_date(series_part, sources)):
        # "Rocket Mole 001 195211", "Jolly Puddle Comics 035 1947 c2c Handle": the date and the source tags go
        series_part, out.year, out.month = dated

    if new_forms and not number_found and (m := _BARE_RANGE.search(series_part.rstrip())) \
            and int(m.group(2)) > int(m.group(1)) and len(m.group(1)) == len(m.group(2)):
        # "Title 001-010": several issues in one file; no number is claimed, only the series name is cleaned
        series_part, number_found = series_part[:m.start()], True

    if not number_found:
        # "Batman 001 - The Court of Owls"
        dash = re.search(r"\s[-–—]\s", series_part)
        head, tail = (series_part[: dash.start()], series_part[dash.end():]) if dash else (series_part, "")
        m = _TRAILING_NUM_RE.search(head.strip())
        between = _BETWEEN_DASHES.match(tail.strip()) if new_forms and tail else None
        if between and not _YEAR_RE.match(between.group(1)) and (between.group(1).startswith("0") or not m) \
                and not (m and m.group(1).startswith("0")):
            # "Title - 012 - Subtitle", "Area 77 - 012": the number stands alone between the dashes
            out.number, out.number_kind = normalize_number(between.group(1)), "issue"
            series_part = head
            after_number = tail.strip()[between.end():].strip(" -–—")
            if out.year is None and _YEAR_RE.fullmatch(after_number) and _plausible_year(after_number):
                out.year = int(after_number)
            else:
                _set_title(out, after_number)
        elif m:
            candidate = m.group(1)
            head_wo = head.strip()[: m.start()].strip()
            year_like = _YEAR_RE.match(candidate)
            if head_wo and year_like and out.year is None and _plausible_year(candidate):
                out.year = int(candidate)  # "Batman 1989" -> year
                series_part = head_wo + ((" - " + tail) if tail else "")
            elif head_wo and year_like and out.year is not None:
                pass  # "Spider-Man 2099 (2015)": the number belongs to the name
            elif head_wo:
                out.number = normalize_number(candidate)
                out.number_kind = "issue"
                series_part = head_wo
                _set_title(out, tail)
        elif tail:
            # "Batman - The Killing Joke": keep as series name, it is a one-shot title
            m2 = _TRAILING_NUM_RE.search(tail.strip())
            if m2 and tail.strip()[: m2.start()].strip() == "":
                out.number = normalize_number(m2.group(1))
                out.number_kind = "issue"
                series_part = head
            elif m2 and not _YEAR_RE.match(m2.group(1)):
                # "Spider-Man - Deadpool 001": a two-part series name with an issue number
                out.number = normalize_number(m2.group(1))
                out.number_kind = "issue"
                series_part = f"{head} - {tail.strip()[: m2.start()].strip()}"

    # Leftover year at the end of the series part: "Batman 2016" without parens
    tail_year = re.search(r"\s(19[3-9]\d|20\d\d)$", series_part.strip())
    if tail_year and out.year is None and _plausible_year(tail_year.group(1)):
        out.year = int(tail_year.group(1))
        series_part = series_part.strip()[: tail_year.start()]

    out.series = _strip_separators(clean_spaces(series_part)) or _strip_separators(clean_spaces(text))
    # "Watchmen - The Absolute Edition": the edition words are gone, the article must go with them
    out.series = _strip_separators(re.sub(r"(?:^|[\s\-–—:]+)the$", "", out.series, flags=re.I)) or out.series
    # 0.52: "Thor Epic Collection - The God of Thunder": the line is the series, the subtitle the book's title
    # (0.56: "Daredevil Masterworks" is renamed where the publisher is known: the scanner, the Dump, the name lists)
    series, number, title = split_collection_line(out.series, masterworks=False)
    if series and series != out.series:
        out.series = series
        if number and out.number is None:
            out.number, out.number_kind = number, "vol"
        if title and out.title is None:
            out.title = title
    if brackets.volume is not None:
        if out.number is None:
            out.number, out.number_kind = str(brackets.volume), "vol"  # "Title (Vol. 04)"
        elif out.number_kind == "chapter" and out.volume is None:
            out.volume = brackets.volume  # "c012 (v02)"
    # 1.7: an annual, unless another format word said more ("X Annual TPB") or it is a numbered volume ("vNN")
    if annual_word and out.format_hint is None and out.number_kind != "vol":
        out.format_hint = "annual"
    return out


def _set_title(out: ParsedName, rest: str) -> None:
    rest = _strip_separators(clean_spaces(rest))
    if rest and not re.fullmatch(r"[\d\s.]+", rest):
        out.title = rest


_ARTICLES = re.compile(r"^(the|a|an)\s+", re.I)
_VOLUME_TAIL = re.compile(r"\s+(vol(ume)?|v|tom)\.?\s*\d+$")  # a volume marker that slipped into a series name
# 0.52: "Dr. Strange" is "Doctor Strange" (series_dictionary.DOCTOR_NAMES): only before those names
DOCTOR_ALIAS = re.compile(rf"\bdr\.?\s+(?=(?:{'|'.join(DOCTOR_NAMES)})\b)", re.I)


def plain_key(name: str) -> str:
    """The key as 0.51 made it (no aliases): ``migrations._doctor_keys`` finds the stored keys to bring over."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode() or name
    text = text.lower().replace("&", " and ")
    text = _ARTICLES.sub("", text.strip())
    text = _VOLUME_TAIL.sub("", text)
    return re.sub(r"[^0-9a-z]+", "", text) or re.sub(r"\W+", "", name.lower())


def key_052(name: str) -> str:
    """The key as 0.52-0.55 made it ("Dr." aliases, no Masterworks rule): ``migrations._masterworks_keys`` finds
    the stored keys to bring over."""
    return plain_key(DOCTOR_ALIAS.sub("doctor ", name))


def ascii_key(name: str) -> str:
    """The key as 0.56-1.15 made it: every letter without an ASCII form was dropped ("ł", "ø", "ß", all of
    Japanese or Cyrillic). ``migrations._letter_keys`` finds the stored keys to bring over, and
    ``publishers.canonical`` the merges stored under it."""
    return plain_key(_masterworks_key_form(DOCTOR_ALIAS.sub("doctor ", name)))


_KEYED_ANEW = re.compile(r"[^ -~]|\+\+|#")


def keyed_anew(name: str) -> bool:
    """May ``series_key`` give the name another key than ``ascii_key``? Only a character outside printable ASCII and the
    signs of "C++" and "C#" (``letter_signs``) can do that; the repairs of stored keys look at no other name."""
    return _KEYED_ANEW.search(name) is not None


# "C", "C++" and "C#" are three names: a sign joined to a letter that stands alone
_LETTER_SIGN = re.compile(r"(?<![\w+#])([A-Za-z])(\+\+|#)(?![\w+#])")


def letter_signs(text: str) -> str:
    """"C++" -> "Cplusplus", "C#" -> "Csharp"; everything else as it is ("Example #3", "A+")."""
    return _LETTER_SIGN.sub(lambda m: m.group(1) + ("sharp" if m.group(2) == "#" else "plusplus"), text)


# Latin letters Unicode does not decompose, by their name: "LATIN SMALL LETTER L WITH STROKE", "LATIN SMALL LETTER AE",
# "LATIN LETTER SMALL CAPITAL P"
_LATIN_LETTER = re.compile(r"LATIN (?:(?:SMALL|CAPITAL) )?(?:LETTER|LIGATURE)(?: SMALL CAPITAL)? ([A-Z]{1,2})(?: WITH .+)?$")
_LATIN_ODD = {"ß": "ss", "ẞ": "ss", "ı": "i", "þ": "th", "Þ": "th", "ð": "d", "Ð": "d"}


@functools.lru_cache(maxsize=4096)
def base_letter(ch: str) -> str:
    """"ł" -> "l", "ø" -> "o", "æ" -> "ae", "ß" -> "ss"; any other character as it is."""
    m = _LATIN_LETTER.match(unicodedata.name(ch, ""))
    return _LATIN_ODD.get(ch) or (m.group(1).lower() if m else ch)


@functools.lru_cache(maxsize=4096)
def _other_script(ch: str) -> bool:
    """A letter of another script than Latin (Japanese, Cyrillic, Greek, ...)."""
    return ch.isalpha() and not unicodedata.name(ch, "").startswith(("LATIN", "MODIFIER"))


def series_key(name: str) -> str:
    """Normalised grouping key: 'The Amazing Spider-Man' == 'amazing spiderman'; 0.52: 'Dr. Strange' ==
    'Doctor Strange' (only the names of ``series_dictionary.DOCTOR_NAMES``); 0.56: 'Daredevil Masterworks' ==
    'Marvel Masterworks: Daredevil', and a "The" after a Masterworks line does not count ('Marvel Masterworks: The
    Incredible Hulk' == 'Incredible Hulk Masterworks'; "Mighty Marvel Masterworks" stays another line). The key
    knows no publisher: a non-Marvel "X Masterworks" keeps its own name (``split_collection_line``), it only shares
    the key of a "Marvel Masterworks: X" that does not exist.

    Every letter counts: 'Słowa' == 'Slowa' (never 'sowa'), and a name written mostly in another script is keyed by
    its own letters, so two such titles never meet in the digits or the Latin word they both hold. A Latin title with
    a few foreign letters ('Bleach - ブリーチ') is keyed by its Latin part. 'C', 'C++' and 'C#' are three keys
    (``letter_signs``). A change of this function needs a migration
    of the stored keys (``migrations._letter_keys`` is the last one)."""
    name = letter_signs(name)
    if name.isascii():
        return ascii_key(name)
    whole = unicodedata.normalize("NFKC", name)
    if sum(map(_other_script, whole)) * 2 > sum(ch.isalpha() for ch in whole):
        text = _VOLUME_TAIL.sub("", _ARTICLES.sub("", whole.lower().replace("&", " and ").strip()))
        # letters, digits and the marks written on letters (Hindi or Thai vowels); no spaces, no punctuation
        if key := "".join(ch for ch in text if unicodedata.category(ch)[0] in "LNM"):
            return key
    return ascii_key("".join(ch if ch.isascii() else base_letter(ch) for ch in unicodedata.normalize("NFKD", name)))


# 0.52: collection lines (``series_dictionary``). "<X> Epic Collection[ NN][: | - ]<subtitle>": the series is
# "<X> Epic Collection" (or "... Modern Era Epic Collection", another series on purpose), NN its volume, the subtitle
# the book's title. "<Line>: <series>[ - <subtitle>]" for Marvel Masterworks and DC Finest.
_SEP = r"\s*(?::|\s[-–—]|[-–—]\s)\s*"
# 0.56: "<X> Masterworks[ vNN| NN][ - <subtitle>]" is "Marvel Masterworks: <X>" (MASTERWORKS)
_MASTERWORKS = re.compile(
    rf"^(?P<x>.+?)(?:{_SEP}|\s+)masterworks"
    r"(?:\s*(?:vol(?:ume)?\.?\s*|v\.?\s*|#\s*)?(?P<num>\d{1,3})(?![\d.]))?"
    rf"(?:{_SEP}(?P<title>.+))?$", re.I)
_MASTERWORKS_KEY = re.compile(rf"^(?P<x>.+?)(?:{_SEP}|\s+)masterworks(?P<rest>(?=$|[\s:,\-–—(]).*)$", re.I)
_LINE_THE = re.compile(r"^((?:mighty\s+)?marvel\s+masterworks)\s*(?::|[-–—])?\s*the\s+(?=\S)", re.I)
_BARE_LINE = re.compile(
    rf"^\s*(?:{'|'.join(re.escape(p).replace(r'\ ', r'[-\s]+') for p in PREFIX_LINES)})[\s:\-–—]*$", re.I)


def _plain_x(x: str) -> str | None:
    """The character part of "<X> Masterworks", or None when the name is a line's own ("Marvel Masterworks - Thor",
    "Mighty Marvel Masterworks"), another line's ("DC Finest ...") or only an article."""
    x = x.strip(" -–—_:,")
    if not x or re.fullmatch(r"(?:the|a|an)", x, re.I) or re.search(r"\bmarvel$", x, re.I) \
            or bare_line(x) or any(re.match(re.escape(p).replace(r"\ ", r"\s+") + r"\b", x, re.I)
                                   for p in PREFIX_LINES):
        return None
    return x


def _masterworks_key_form(name: str) -> str:
    text = name.strip()
    if (m := _MASTERWORKS_KEY.match(text)) and (x := _plain_x(m["x"])):
        text = f"{MASTERWORKS} {x}{m['rest']}"
    return _LINE_THE.sub(r"\1 ", text)


def bare_line(name: str | None) -> bool:
    """0.56: a collection line's own name ("Marvel Masterworks", "Mighty Marvel Masterworks", "DC Finest")
    is never a series: it is the line every character's series is in."""
    return bool(name and _BARE_LINE.match(name))


def marvel_or_unknown(publisher: str | None) -> bool:
    """0.56: "<X> Masterworks" is Marvel's line unless the file's publisher is known and is another one."""
    return not (publisher or "").strip() or "marvel" in publisher.lower()


_EPIC = re.compile(
    rf"^(?P<series>.+?)(?:{_SEP}|\s+)(?P<line>(?:modern\s+era\s+)?epic\s+collection)"
    rf"(?:{_SEP}(?P<qual>{'|'.join(re.escape(q) for q in EPIC_QUALIFIERS)}))?"
    r"(?:\s*(?:vol(?:ume)?\.?\s*|#\s*)?(?P<num>\d{1,3})(?![\d.]))?"
    rf"(?:{_SEP}(?P<title>.+))?$", re.I)
_PREFIX = re.compile(
    rf"^(?P<line>{'|'.join(re.escape(p).replace(r'\ ', r'\s+') for p in PREFIX_LINES)})(?:{_SEP}|\s+)(?P<rest>\S.*)$",
    re.I)
_UNCLOSED = re.compile(r"\s*\([^()]*$")


def _strip_title(text: str) -> str:
    """A volume subtitle keeps its own dots ("'Til Death Do Us...")."""
    return text.strip(" -–—_:,").strip()


def _line_case(text: str) -> str:
    """A line word as Marvel writes it ("modern era epic collection" -> "Modern Era Epic Collection")."""
    for known in (*EPIC_LINES, *EPIC_QUALIFIERS, *PREFIX_LINES):
        if re.fullmatch(re.escape(known).replace(r"\ ", r"\s+"), text.strip(), re.I):
            return known
    return text.strip()


def split_collection_line(name: str | None, publisher: str | None = None, *,
                          masterworks: bool = True) -> tuple[str | None, str | None, str | None]:
    """0.52: (series, volume number or None, title or None) of a name that holds a collection line's volume
    subtitle: "Micronauts Epic Collection: The Original Marvel Years - They Came From Inner Space" -> ("Micronauts
    Epic Collection: The Original Marvel Years", None, "They Came From Inner Space"), "Black Widow Modern Era Epic
    Collection 03: Chaos" -> ("Black Widow Modern Era Epic Collection", "3", "Chaos"), "Mighty Marvel Masterworks:
    The Amazing Spider-Man - The Master Planner" -> ("Mighty Marvel Masterworks: The Amazing Spider-Man", None, "The
    Master Planner"), "DC Finest: Batman: Red Skies" -> ("DC Finest: Batman", None, "Red Skies"). 0.56:
    "Amazing Spider-Man Masterworks 05 - The Final Chapter" -> ("Marvel Masterworks: Amazing Spider-Man", "5", "The
    Final Chapter") unless ``publisher`` is known and not Marvel (``masterworks`` False: the file-name parser, which
    knows no publisher; its callers apply it). Any other name comes back as it is (number and title None)."""
    if not name:
        return name, None, None
    text = _UNCLOSED.sub("", name).strip()  # "... Inner Space (Micronauts": a cut-off file name
    if m := _EPIC.match(text):
        series = f"{m['series'].strip()} {_line_case(m['line'])}"
        if m["qual"]:
            series += f": {_line_case(m['qual'])}"
        title = _strip_title(m["title"] or "") or None
        number = normalize_number(m["num"]) if m["num"] else None
        return series, number, title
    if masterworks and marvel_or_unknown(publisher) and (m := _MASTERWORKS.match(text)) and (x := _plain_x(m["x"])):
        title = _strip_title(m["title"] or "") or None
        return f"{MASTERWORKS}: {x}", normalize_number(m["num"]) if m["num"] else None, title
    if m := _PREFIX.match(text):
        rest = m["rest"].strip()
        parts = re.split(r"\s[-–—]\s|:\s", rest, maxsplit=1)
        series = f"{_line_case(m['line'])}: {_strip_separators(parts[0])}"
        title = _strip_title(parts[1]) if len(parts) > 1 else None
        return series, None, title or None
    return name, None, None


def tidy_punctuation(name: str) -> str:
    """0.52: how a name is written, never what it says (``series_key`` stays the same): typographic quotes and
    "…" as plain ones, "Doctor Strange - - The Oath" -> one separator, "Avengers / Iron Man" -> "Avengers/Iron Man",
    single spaces."""
    text = name.replace("…", "...").replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"(\s[-–—])(?:\s+[-–—])+(?=\s)", r"\1", text)
    text = re.sub(r"\s*/\s*", "/", text)
    return " ".join(text.split())


# "X Omnibus", "X: Omnibus Edition", "X - Omnibus", "X (Omnibus)", 0.67: with a volume left after it ("X Omnibus
# Vol. 2", "X Omnibus v02", "X Omnibus 003", 0.70: "X Omnibus Part 01"). Only a word of its own: "Venomnibus", "Marvel Zomnibus" are titles.
_OMNIBUS_TAIL = re.compile(
    r"[\s:,\-–—]+\(?omnibus(?:\s+edition)?\)?"
    r"(?:(?:[\s:,\-–—]*(?:vol(?:ume)?\.?\s*|v\.?\s*|#\s*|part\.?\s*)|[\s:,\-–—]+)(?P<num>\d{1,3}(?:\.\d+)?)(?![\d.]))?\s*$",
    re.I)


def clean_cv_series(series: str | None) -> str | None:
    """A ComicVine series name as a series name here: no "Omnibus" (it joins its TPBs), no "(2020)" at the end
    (the run's year is shown apart), a space after a colon ("Night Courier:The Long Road"); 0.52: a collection
    line without the book's subtitle (ComicVine names a one-book Epic Collection "X Epic Collection: <title>")."""
    if not series:
        return series
    name = re.sub(r"\s*\((19|20)\d\d\)\s*$", "", series) or series
    name = strip_omnibus(name) or name  # 0.67: after the year ("X Omnibus (2020)")
    name = re.sub(r":(?=\S)", ": ", name)
    name = re.sub(r"\s+", " ", name).strip() or series
    return split_collection_line(name)[0] or name


def strip_omnibus(series: str | None) -> str | None:
    """"All-New X-Men by Brian Michael Bendis Omnibus" -> "All-New X-Men by Brian Michael Bendis": an omnibus
    joins the series of its TPBs (the format tells them apart), as the file-name parser already does."""
    return split_omnibus(series)[0]


def split_omnibus(series: str | None) -> tuple[str | None, str | None, bool]:
    """0.67 ("Omnibus" is no part of a series name, the format says it): (the name without a
    trailing "Omnibus" / "Omnibus Edition" and the separator before it, the volume number written after it or None,
    whether anything was taken off). "Venomnibus" and "Marvel Zomnibus" (the word inside a title) stay, so does an
    "Omnibus" inside a name ("House of M Omnibus Companion"); a name that is only "Omnibus" stays as it is."""
    if not series:
        return series, None, False
    m = _OMNIBUS_TAIL.search(series)
    if not m:
        return series, None, False
    stripped = series[:m.start()].strip(" -–—:,")
    if not stripped:
        return series, None, False
    return stripped, normalize_number(m["num"]) if m["num"] else None, True


# 0.48: words that make a file a special of its series (one-shot, holiday special, Free Comic Book Day; 1.7: an
# annual is a format of its own, ``format_hint`` "annual", no special)
_SPECIAL_WORDS = re.compile(
    r"(?<![\w-])(?:one[\s-]?shot|special|free\s+comic\s+book\s+day|fcbd)(?![\w-])", re.I)
_SPECIAL_NUMBERS = {0.0, 0.5, -1.0}  # #0, #1/2 (#½), #-1


def special_hint(file_name: str, series_name: str | None = None) -> bool:
    """0.48: a file dropped onto a series is a special when its name says so: "One-Shot", "Special",
    "Free Comic Book Day", or the number #0, #½ (#1/2), #-1. A word that is part of the series' own name ("Venom
    Super Special") does not count. 1.7: "Annual" makes no special any more (the annual format)."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", file_name).replace("_", " ")
    words = {m.group(0).lower() for m in _SPECIAL_WORDS.finditer(stem)}
    if series_name:
        words -= {m.group(0).lower() for m in _SPECIAL_WORDS.finditer(series_name)}
    if words:
        return True
    if re.search(r"#\s*1\s*/\s*2(?!\d)", stem):
        return True
    parsed = parse_filename(file_name)
    return parsed.number_kind == "issue" and number_value(parsed.number) in _SPECIAL_NUMBERS


def natural_key(text: str) -> list:
    return [int(t) if t.isdecimal() else t.lower() for t in re.split(r"(\d+)", text)]


# edition words that are not part of a character/franchise name ("Ghost Rider Epic Collection" -> ghost-rider); the
# number of "Vol 1" is a repeat of its own, not also a part of the word: two ways to read each are 2^n in a long name
_EDITION_TAIL = re.compile(
    r"(?:\s+(?:prime|classics?|epic\s+collection|omnibus|annual|unlimited|legacy|deluxe(?:\s+edition)?|"
    r"compendium|collection|masterworks|vol(?:ume)?\.?\d*|\d+))+$", re.I)


def tag_slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode() or text
    return re.sub(r"[^0-9a-z]+", "-", text.lower()).strip("-")


def default_tags(series: str | None, publisher: str | None = None) -> list[str]:
    """Default tags from a series name: the hero or franchise, one per name in a team-up.
    "Power Rangers Prime" -> power-rangers, "Deadpool & Cable" -> deadpool, cable,
    "Spider-Man/Deadpool" -> spider-man, deadpool, "Nick Fury, Agent of S.H.I.E.L.D." -> nick-fury."""
    from .tag_filter import junk_reason

    if not series:
        return []
    base = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", series).strip()  # "(2019)", "[Digital]"
    base = re.split(r"\s*[:,–—]\s*|\s+-\s+", base, maxsplit=1)[0]
    parts = re.split(r"\s*(?:&|/|\+|\band\b|\bvs\.?(?=\s)|\bversus\b)\s*", base, flags=re.I)
    skip = {tag_slug(publisher)} if publisher else set()
    out: list[str] = []
    for part in parts:
        part = re.sub(r"^\s*the\s+", "", part, flags=re.I)
        part = _EDITION_TAIL.sub("", part).strip()
        slug = tag_slug(part)
        # 0.53: an issue number, a scan note or a collected edition in the name makes no tag
        # ("wedrowiec-01-...-polish-comic-ebook", "daredevil-by-chip-zdarsky"), services/tag_filter.py
        if len(slug) >= 3 and slug not in skip and slug not in out and junk_reason(slug) is None:
            out.append(slug)
    return out
