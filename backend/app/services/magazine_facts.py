"""The number and the cover date in a magazine's name, whatever the language and the habit it is written in:
"Issue 12 May 1987", "Nr. 3 vom 12.01.2024", "2024-W11", "Juillet-Août 2024", "№7-8 2024", "Vol. 12, No. 3", "2024.05".

``services/magazines.py`` knows the titles and decides what a file is; this module only reads the rest of the name
(``read``), one reader for every title, known or not. The words come from ``app/data/magazine_words.json`` (months,
seasons, "nr", "Heft", weekdays): ``mark`` replaces each of them in the folded name by one private character repeated
to the word's length, so every place stays the same, and the patterns below know those characters only. A new language
is a block of the data file, never a change here."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache

# --- letters and words ---------------------------------------------------------------------------------------------


def fold(text: str | None) -> str:
    """Case and diacritics folded ("Świat" -> "swiat"); "ł" -> "l"."""
    text = unicodedata.normalize("NFKD", (text or "").replace("ł", "l").replace("Ł", "L"))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()


_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−", "-"))


def fold_places(text: str) -> str:
    """``fold`` with every character at its own place, so a match in it is a place in ``text``; one kind of dash."""
    text = text.translate(_DASHES)
    folded = fold(text)
    if len(folded) == len(text):
        return folded
    return "".join(f if len(f := fold(ch)) == 1 else ch.lower() if len(ch.lower()) == 1 else ch for ch in text)


_MONTHS, _SEASON, _SAYS_NUMBER, _DAY_NAME = "[\ue001-\ue00c]", "\ue010", "\ue011", "\ue012"
MARK = "[\ue001-\ue012]"  # any of the marks
TAKEN = "\x01"  # a place already read, or that must not be read
_WORD = re.compile(r"[^\W\d_]+")


@dataclass(frozen=True)
class Words:
    """The words of the data file, folded: ``marks`` for ``mark``, the others as patterns over a folded name."""
    marks: dict[str, str]
    special: re.Pattern  # a word that makes a special anywhere in a name
    extra: re.Pattern  # ... straight after the title or as the last word
    lead: re.Pattern  # the words of ``special`` before and after a special's own name
    tail: re.Pattern
    offer: re.Pattern  # "<Title> Sonderheft 2024", "<Title> Special Edition - Trains" (groups t, w)
    magazine: re.Pattern  # "Magazine" after a title that is known without it
    periodical: re.Pattern  # a title whose last word says what it is ("Example Weekly")
    a_magazine: re.Pattern  # ... with the word for a magazine itself


def words() -> Words:
    from .data_lists import shipped

    return _words(shipped("magazine_words"))


@lru_cache(maxsize=2)
def _words(table) -> Words:
    marks = {fold(w): chr(0xE000 + n) for w, n in table.months.items()}
    for group, char in ((table.seasons, _SEASON), (table.numbers, _SAYS_NUMBER), (table.weekdays, _DAY_NAME)):
        for w in group:
            marks.setdefault(fold(w), char)

    def either(*groups) -> str:
        phrases = sorted({fold(p) for group in groups for p in group}, key=len, reverse=True)
        return "(?:" + "|".join(r"[\s-]+".join(map(re.escape, re.split(r"[\s-]+", p))) for p in phrases) + ")"

    special, extra, magazine = either(table.specials), either(table.extras), either(table.magazine)
    return Words(marks, *(re.compile(p) for p in (
        rf"\b{special}\b", rf"^{extra}\b|\b{extra}\W*$", rf"^{special}\b[\s:-]*", rf"[\s:-]*\b{special}$",
        rf"(?P<t>[^\d]*?[^\W\d_]{{3}}[^\d]*?)[\s,:-]+(?P<w>{either(table.specials, table.extras)})\b",
        rf"[\s,-]*{magazine}\b", rf"(?:^|[\s-]){either(table.magazine, table.periodical)}$",
        rf"(?:^|[\s-]){magazine}$")))


def mark(folded: str) -> str:
    """The folded name with the words of the data file as marks, every character at its place. A word written with a
    dot in the file counts only with it ("č. 3", never "Commodore C 64")."""
    marks = words().marks

    def one(m: re.Match) -> str:
        char = marks.get(m[0]) or marks.get(m[0] + folded[m.end():m.end() + 1])
        return char * len(m[0]) if char else m[0]

    return _WORD.sub(one, folded)


# the private characters of the marks: a name that holds one loses it (``magazines._tidy``)
PRIVATE = re.compile("[\x00-\x1f\ue000-\uf8ff]")

# --- the patterns ----------------------------------------------------------------------------------------------------

# 1900 on in a date with a month, 1970 on for a year alone (a number until then), any year since 1800 in brackets
_Y, _OLD_Y, _LONE_Y = r"(?:19|20)\d\d", r"(?:18|19|20)\d\d", r"(?:19[7-9]|20[0-3])\d"
_MM, _DD = r"(?:0?[1-9]|1[0-2])", r"(?:0?[1-9]|[12]\d|3[01])"
_MM2, _DD2 = r"(?:0[1-9]|1[0-2])", r"(?:0[1-9]|[12]\d|3[01])"
_NAME, _NAME2, _ANY_NAME = rf"(?P<m>{_MONTHS}+)\.?", rf"(?P<m2>{_MONTHS}+)\.?", rf"{_MONTHS}+\.?"
_ORD = r"(?:st|nd|rd|th|er|\.)?"
_OF = r"(?:\s*(?:de|del|of)\s+|[\s.,_)\]-]*)"  # "marzo de 2024", "March, 2024", "[March] 2024"
_AND = r"(?:\s*[-/&+]\s*|\s+(?:and|und|et|to|bis|au|al|do)\s+)"
_SINCE = r"(?<!\d)"
_AT = r"(?<![^\W_])"  # the start of a word or a number
_END = r"(?!\d|s\b)"  # not "1980s"

# Dates that name a month or a season, then dates of digits. The first pattern that finds one wins: from the most to
# the least specific. Groups: y, yy (two digits), m, m2 (a double issue), d, s (the separator), se / q, week.
_WORD_DATES = tuple(re.compile(p) for p in (
    rf"{_AT}(?P<d>{_DD}){_ORD}\s*{_NAME}{_AND}{_DD}{_ORD}\s*{_ANY_NAME}{_OF}(?P<y>{_Y}){_END}",  # 30 March-5 April 2024
    rf"{_AT}(?P<d>{_DD}){_ORD}(?:{_AND}{_DD}{_ORD})?(?:\s+|-|(?<=\.))(?:de\s+)?{_NAME}{_OF}(?P<y>{_Y})"
    rf"(?:{_AND}{_DD}{_ORD}\s*{_ANY_NAME}{_OF}{_Y})?{_END}",  # 16 March 2024, 16-22 March 2024
    rf"{_NAME}{_OF}(?P<y>{_Y}){_AND}{_ANY_NAME}{_OF}{_Y}{_END}",  # Dec 2023 - Jan 2024
    rf"{_NAME}{_AND}(?:{_ANY_NAME}{_AND})?{_NAME2}{_OF}(?P<y>{_Y}){_END}",  # July-August 2024
    rf"{_NAME}\s*(?P<d>{_DD}){_ORD}(?:{_AND}{_DD}{_ORD})?[\s,.]+(?P<y>{_Y}){_END}",  # March 16, 2024
    rf"{_NAME}{_OF}(?P<y>{_Y}){_END}",  # March 2024
    rf"{_SINCE}(?P<y>{_Y})(?:[-/. ]\s*{_MM2})?[\s.,_-]*{_NAME}(?:{_AND}{_NAME2})?",  # 2024 March, 2024-03 March
    rf"{_NAME}(?:\s*'|-)(?P<yy>\d\d){_END}",  # Mar '24
    rf"(?P<se>{_SEASON}+(?:\s*[-/&]\s*{_SEASON}+)?){_OF}(?P<y>{_Y})(?:\s*[-/]\s*(?:{_Y}|\d\d))?{_END}",  # Winter 2023-24
    rf"{_SINCE}(?P<y>{_Y})[\s.,_-]*(?P<se>{_SEASON}+(?:\s*[-/&]\s*{_SEASON}+)?)",
))
_DIGIT_DATES = tuple(re.compile(p) for p in (
    rf"[(\[]\s*(?P<y>{_OLD_Y})-(?P<m>{_MM})-(?P<d>{_DD})\s*[)\]]",
    rf"{_SINCE}(?P<y>{_Y})(?P<s>[-/. ])(?P<m>{_MM2})(?P=s)(?P<d>{_DD2})(?:{_AND}{_Y}(?P=s){_MM2}(?P=s){_DD2})?{_END}",
    rf"{_SINCE}(?P<d>{_DD})(?:\s*-\s*{_DD})?(?P<s>[-/. ])(?P<m>{_MM})(?P=s)(?P<y>{_Y}){_END}",  # 16-22.03.2024
    rf"{_SINCE}(?P<m>{_MM})(?P<s>[-/. ])(?P<d>{_DD})(?P=s)(?P<y>{_Y}){_END}",
    rf"{_SINCE}(?P<y>{_Y})(?P<m>{_MM2})(?P<d>{_DD2}){_END}",  # 20240316
    rf"{_SINCE}(?P<y>{_LONE_Y})(?P<m>{_MM2}){_END}",  # 202403
    rf"{_SINCE}(?P<m>{_MM})(?P<s>/)(?P<y>{_Y})\s*-\s*{_MM}/{_Y}{_END}",  # 12/2023-1/2024
    rf"{_AT}(?P<q>q[1-4])[\s.,_-]*(?P<y>{_Y}){_END}",
    rf"[(\[]\s*(?P<y>{_OLD_Y})(?P<s>[-/.])(?P<m>{_MM})\s*[)\]]",  # (2024-03): how the app writes it
    rf"{_SINCE}(?P<y>{_Y})\s*-?\s*w(?P<week>\d\d?){_END}",  # 2024-W11
))
_DATE_WORD = re.compile(f"{_MONTHS}|{_SEASON}")

_SAID = rf"(?:{_AT}(?:{_SAYS_NUMBER}+[\s.:]*){{1,3}}(?:-\s*)?|{_AT}i(?=\d)|(?:{_SAYS_NUMBER}+\s*)?(?P<hash>#)\s*)"
_NUMBER = re.compile(rf"{_SAID}(?P<n>\d{{1,4}})(?P<letter>[a-z](?![^\W_]))?(?:\s*[-/]\s*(?P<n2>\d{{1,4}}))?"
                     r"(?![^\W_])")
_VOLUME = re.compile(rf"{_AT}(?:volume|vol\.?|v(?=\.?\s*\d))\s*(?P<v>\d{{1,4}}|[ivxlc]+(?=[\s.,]))[\s.,-]*"
                     rf"(?:(?P<w>(?:{_SAYS_NUMBER}+[\s.:]*){{1,2}}|#\s*)|(?<=[\s-])(?!{_LONE_Y}{_END}))"
                     rf"(?P<n>\d{{1,4}}){_END}")
_LONE_VOLUME = re.compile(rf"{_AT}(?:volume|vol\.?)\s*(?P<n>\d{{1,4}}){_END}")  # a periodical that counts volumes only
# numbers beside a year: "7-8 2024", "511-512 (2024)"; "2024.07-08"; "47/2024", "512 (2024)"; "2024-47"
_PAIR_YEAR = re.compile(rf"{_SINCE}(?P<n>\d{{1,4}})\s*[-/ ]\s*(?P<n2>\d{{1,4}})\s*[-/. ]\s*[(\[]?(?P<y>{_Y}){_END}")
_YEAR_PAIR = re.compile(rf"{_SINCE}(?P<y>{_Y})\s*[-/. ]\s*(?P<n>\d{{1,3}})\s*[-/]\s*(?P<n2>\d{{1,3}}){_END}")
_NUMBER_YEAR = re.compile(rf"{_SINCE}(?P<n>\d{{1,4}})(?P<s>\s*[-/.,]\s*|\s*[(\[]\s*|\s+)(?P<y>{_Y}){_END}")
_YEAR_NUMBER = re.compile(rf"{_SINCE}(?P<y>{_Y})(?P<s>\s*[-/.]\s*|\s+)(?P<n>\d{{1,3}}){_END}")
_YEAR = re.compile(rf"[(\[]\s*(?P<old>{_OLD_Y})\s*[)\]]|{_SINCE}(?P<y>{_LONE_Y}){_END}")
_LONE_NUMBER = re.compile(r"(?<![\w.])(?P<n>\d{1,4})(?P<letter>[a-rt-z])?(?!\w)")  # "12a", not "90s"
_SECOND_NUMBER = re.compile(r"-(?P<n>\d{1,4})(?!\w)")  # "511-512"
APART = re.compile(r"[\s,.:()\[\]-]*")  # nothing but separators


@dataclass
class Facts:
    """What a name says of its issue, and the places in the name that say it."""
    spans: list[tuple[int, int]] = field(default_factory=list)
    number: str | None = None  # "7", "7-8" (a double issue), "12a", "2024-03-16" (a dated weekly)
    at: tuple[int, int] | None = None  # the number's own place, when a word or its place alone says it is one
    year: int | None = None
    month: int | None = None
    volume: int | None = None
    season: tuple[int, int] | None = None  # where the season's (or the quarter's) name stands
    said: str | None = None  # how the number is given: "word" ("nr 7"), "sign" ("#7"), "volume" ("Vol. 7" and no
    # number), None (a bare number or a date)
    dated: str | None = None  # how the date is given: "name" (May 2024), "slash" (05/2024, 2024.05), "dash", None

    @property
    def start(self) -> int:
        return min(a for a, _ in self.spans)

    @property
    def end(self) -> int:
        return max(b for _, b in self.spans)


def cover_date(marked: str) -> tuple[re.Match, dict] | None:
    """The first date with more than a year in it and what it says (fields of ``Facts``); a day no month has is none."""
    patterns = (*_WORD_DATES, *_DIGIT_DATES) if _DATE_WORD.search(marked) else _DIGIT_DATES
    for pattern in patterns:
        for m in pattern.finditer(marked):
            g = m.groupdict()
            year = int(g["y"]) if g.get("y") else int(g["yy"]) + (2000 if int(g["yy"]) < 50 else 1900)
            if g.get("se") or g.get("q"):
                return m, {"year": year, "season": m.span("se" if g.get("se") else "q")}
            if g.get("week"):
                return m, {"year": year, "number": str(int(g["week"]))}
            named = not g["m"].isdecimal()
            month, second = (None if not x else ord(x[0]) - 0xE000 if named else int(x) for x in (g["m"], g.get("m2")))
            number = str(month)
            if g.get("d"):
                try:
                    number = date(year, month, int(g["d"])).isoformat()
                except ValueError:
                    continue
            elif second and second > month:
                number = f"{month}-{second}"
            return m, {"year": year, "month": month, "number": number,
                       "dated": "name" if named else "slash" if g.get("s") in ("/", ".") else "dash"}
    return None


def month_of(marked: str) -> int | None:
    """The month when the text is a month's name and nothing else."""
    return ord(marked[0]) - 0xE000 if re.fullmatch(_ANY_NAME, marked) else None


def year_of(marked: str) -> int | None:
    """The year a name says: a cover date's, else its last lone year."""
    if found := cover_date(marked):
        return found[1]["year"]
    found = _lone_year(marked)
    return found[0] if found else None


def _lone_year(marked: str) -> tuple[int, tuple[int, int]] | None:
    """The last year of a name that stands alone, and its place; of two side by side the first ("2012 (2013)": the
    second is when the file was made)."""
    years = list(_YEAR.finditer(marked))
    if not years:
        return None
    first = last = years[-1]
    if len(years) > 1 and APART.fullmatch(marked[years[-2].end():last.start()]):
        first = years[-2]
    return int(first["old"] or first["y"]), (first.start(), last.end())


def read(marked: str, *, titled: bool = False) -> Facts | None:
    """The facts of a name (``mark``); None: it has none. ``titled``: ``marked`` is what follows a known title, so a
    number at its start needs nothing around it. The order: a number with a word before it ("Issue 12 May 1987" is
    issue 12, not the 12th of May), the date, a number beside a year, a number beside the date or at the end. A date
    alone numbers the issue: its month, or its day for a weekly."""
    out = Facts()

    def take(span: tuple[int, int]) -> None:
        nonlocal marked
        out.spans.append(span)
        marked = marked[:span[0]] + TAKEN * (span[1] - span[0]) + marked[span[1]:]

    if m := _VOLUME.search(marked):
        from .books import roman_or_int

        out.volume, out.number, out.at = roman_or_int(m["v"]), str(int(m["n"])), m.span()
        out.said = "word" if m["w"] else None
        take(m.span())
    elif m := _NUMBER.search(marked):
        pair = _pair(m["n"], m["n2"])
        out.number, out.said = pair or str(int(m["n"])) + (m["letter"] or ""), "sign" if m["hash"] else "word"
        out.at = m.start(), m.end() if pair or not m["n2"] else max(m.end("n"), m.end("letter"))
        take(out.at)
    elif m := _LONE_VOLUME.search(marked):
        out.number, out.said, out.at = str(int(m["n"])), "volume", m.span()
        take(out.at)
    dates_number = None
    if found := cover_date(marked):
        m, said = found
        out.year, out.month, out.season, out.dated = (said.get(k) for k in ("year", "month", "season", "dated"))
        dates_number = said.get("number")
        take(m.span())
    elif m := _beside_a_year(marked, beside := Facts()):
        if out.number is None or beside.month:  # after "Issue 12" only a month: "Issue 12 (04.2021)"
            out.year, out.month, out.dated = beside.year, beside.month, beside.dated
            if beside.number == str(beside.month):  # "2024.05": a date, the number may stand beside it
                dates_number = beside.number
            else:
                out.number = out.number or beside.number
            take(m.span())
    if (found := _lone_year(marked)) and out.year in (None, found[0]):  # "2023 254 (2023)" says it twice
        out.year = found[0]
        take(found[1])
    if out.number is None and (found := _lone_number(marked, out, titled)):
        out.number, out.at = found
        take(out.at)
    out.number = out.number or dates_number
    return out if out.spans else None


def _pair(first: str, second: str | None) -> str | None:
    """"7-8" for a double issue (up to three numbers further), else None."""
    a, b = int(first), int(second or 0)
    return f"{a}-{b}" if 0 < a < b <= a + 3 else None


def _beside_a_year(marked: str, out: Facts) -> re.Match | None:
    """A number and a year with no month's name: "7-8 2024", "2024.07-08", "47/2024", "512 (2024)", "2024 07". Up to
    12 the number is the month too when a date's separator joins the two, or when two digits follow the year."""
    for pattern in (_YEAR_PAIR, _PAIR_YEAR):
        m = pattern.search(marked)
        if m and (pair := _pair(m["n"], m["n2"])):
            out.number, out.year, out.dated = pair, int(m["y"]), "slash"
            out.month = int(m["n"]) if int(m["n2"]) <= 12 else None
            return m
    found = [m for pattern in (_YEAR_NUMBER, _NUMBER_YEAR)
             if (m := pattern.search(marked)) and int(m["n"]) and not re.fullmatch(_LONE_Y, m["n"])]
    if not found:
        return None
    # "Example 11 2024.05": the separator joins the date, the space does not
    m = next((m for m in found if m["s"].strip() in ("-", "/", ".")), found[-1])
    n, sign = int(m["n"]), m["s"].strip()
    joined = m["s"] in ("-", "/", ".") or (m.re is _YEAR_NUMBER and len(m["n"]) == 2)
    out.number, out.year, out.month = str(n), int(m["y"]), n if n <= 12 and joined and len(m["n"]) < 3 else None
    out.dated = "slash" if sign in ("/", ".") else "dash" if sign == "-" else None
    return m


def _lone_number(marked: str, facts: Facts, titled: bool) -> tuple[str, tuple[int, int]] | None:
    """A number no word explains: straight after the title, beside the date, at the end of the name ("<Title> 512") or
    at its start before a dash ("512 - <Title>"). One or two digits before a date of digits end the title instead
    ("Example 11 2024.05"), and so does a year ("Example 2000 - March 2004"). Returns it and its place."""
    for m in _LONE_NUMBER.finditer(marked):
        second = _SECOND_NUMBER.match(marked, m.end())
        pair = _pair(m["n"], second["n"]) if second else None
        end = second.end() if pair else m.end()
        found = (pair or str(int(m["n"])) + (m["letter"] or "")), (m.start(), end)
        before, after = marked[:m.start()], marked[end:]
        if titled and APART.fullmatch(before):
            return found
        if not before.strip():
            if re.match(r"\s*-\s", after):
                return found
            continue
        if not titled and facts.spans and m.start() < facts.start and (
                (len(m["n"]) < 3 and facts.dated in ("slash", "dash")) or re.fullmatch(_LONE_Y, m["n"])):
            continue
        if APART.fullmatch(after) or re.match(r"\s*(?:[(\[]|-\s)", after) \
                or any(APART.fullmatch(marked[end:a]) for a, _ in facts.spans if a >= end) \
                or any(APART.fullmatch(marked[b:m.start()]) for _, b in facts.spans if b <= m.start()):
            return found
    return None
