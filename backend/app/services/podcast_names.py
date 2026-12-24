"""What the names of podcast episodes and folders say (used by services/podcasts.py): dates, episode numbers, titles,
the order of the episodes, season and year folders.

Pure functions over names: no database, no file read. The words of all languages ("Episode", "Odcinek", "Season") are
data (``app/data/audio_words.json``, groups "episode", "season", "bonus_episode", "first_episode").

One name often cannot tell: "05-01-2024" is a day in May or in January, "3 Things to Try" is no episode 3 while
"3 The Harbour" between "2 The Ferry" and "4 The Lock" is. So ``style_of`` looks at all names of a podcast first and the
other functions read each name in that ``Style``.

Order (``order_episodes``): by the date when two of three episodes have one, else by the episode number when as many
have one and the numbers differ, else by name when most names carry numbers, else by the files' dates. An episode
without a date or a number (a trailer, a bonus) then goes in by the date of its file, when the file dates follow the
order; otherwise a trailer or pilot goes first and the rest last.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from . import videos
from .audio_names import MAX_NAME, words
from .dump_search import fold
from .filename_parser import natural_key
from .highlight_parsers import MONTHS

_BEFORE, _AFTER = r"(?<![^\W_])", r"(?![^\W_])"
_YEAR = r"((?:19|20)\d\d)"
# the time of day some recorders put after the date: "20240501_0600", "2024-05-01T06:00:15Z"; four digits after a
# space that can be a year stay in the title ("2024-05-01 2001 A Space Odyssey")
_CLOCK = (r"(?:(?:T|[_ -](?!(?:19|20)\d\d(?!\d)))(?:[01]\d|2[0-3])"
          r"(?:[0-5]\d(?:[0-5]\d)?|[:.h_-][0-5]\d(?:[:._-][0-5]\d)?)Z?(?!\d))?")
_GLUED_CLOCK = r"(?:[01]\d|2[0-3])[0-5]\d(?:[0-5]\d)?(?!\d)"
_YMD = re.compile(rf"(?<!\d){_YEAR}([-._ ]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])(?:{_GLUED_CLOCK}|(?!\d){_CLOCK})")
_DMY = re.compile(rf"(?<![\d.])(0?[1-9]|[12]\d|3[01])([-._])(0?[1-9]|1[0-2])\2{_YEAR}(?!\d)")
_MDY = re.compile(rf"(?<!\d)(0?[1-9]|1[0-2])([-._])(1[3-9]|2\d|3[01])\2{_YEAR}(?!\d)")  # only month first is a date
_MDY_ANY = re.compile(rf"(?<!\d)(0?[1-9]|1[0-2])([-._])(0?[1-9]|[12]\d|3[01])\2{_YEAR}(?!\d)")
_YYMMDD = re.compile(r"(?<!\d)(\d\d)([-.]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])(?!\d)")
_MONTHS = MONTHS | {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH = "|".join(sorted(map(re.escape, _MONTHS), key=len, reverse=True))
_D_MONTH_Y = re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\.?\s+(?:of\s+)?({_MONTH})\.?,?\s+{_YEAR}(?!\d)", re.I)
_MONTH_D_Y = re.compile(rf"{_BEFORE}({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+{_YEAR}(?!\d)", re.I)
_EMPTY_BRACKETS = re.compile(r"[\[({]\s*[\])}]")

_WORD = f"(?:{words('episode')})"
_SEASON_WORD = f"(?:{words('season')})"
_SXE = re.compile(r"(?<![a-z])s(\d{1,2})\s*[._-]?\s*e(\d{1,4})(?!\d)", re.I)
_SEASON = re.compile(rf"{_BEFORE}{_SEASON_WORD}[\s_.-]*(\d{{1,2}})[\s_.,\-–]*(?:{_WORD}|e|nr|no)?[\s_.#-]*(\d{{1,4}})"
                     r"(?!\d)", re.I)
_X = re.compile(r"(?<![\dxX.,])(\d{1,2})[xX](\d{2,3})(?![\dxX])")
_BONUS = re.compile(rf"{_BEFORE}(?:{words('bonus_episode')}){_AFTER}", re.I)
_EPISODE = re.compile(rf"{_BEFORE}{_WORD}[\s_.\-]*(?:nr|no)?[\s_.]*#?\s*(\d{{1,5}})(?!\d)", re.I)
_E = re.compile(rf"^[\s\[(]*e(\d{{1,4}}){_AFTER}", re.I)
_HASH = re.compile(r"#\s*(\d{1,5})(?!\d)")
_NR = re.compile(rf"(?:{_BEFORE}(?:nr|no|vol)\.\s*#?\s*|^\s*(?:nr|no|vol)\s*#?\s*|{_BEFORE}nr\s+)(\d{{1,5}})(?!\d)", re.I)
_BRACKET = re.compile(r"^\s*[\[(](\d{1,4})[\])]")
_LEADING = re.compile(r"^\s*(\d{1,5})(?=\s*[-–._)\]:](?!\d)|\s*$)")  # a number and a mark after it: "012 - Title"
_BARE = re.compile(r"^\s*(\d{1,5})\s+(?=\D)")  # "12 Title", "3 Things": only the other names can tell
_TAIL = re.compile(r"^(.*?[^\W\d_])[\s_#-]*(\d{1,5})(?=$|\s+[-–—|]\s|\s*:\s)")  # "The Show 45", "The Show 45 - Title"
_FIRST = re.compile(rf"{_BEFORE}(?:{words('first_episode')}){_AFTER}", re.I)

_SPAN = r"(?:\s*[-–/]\s*(?:(?:19|20)?\d\d))?"
_SEASON_FOLDER = re.compile(rf"(?:{_YEAR}{_SPAN}|s\s*\d{{1,2}}|{_SEASON_WORD}[\s._-]*(?:\d{{1,2}}|[ivx]{{1,5}})"
                            rf"|\d{{1,2}}\.?\s*{_SEASON_WORD})(?:\s*[(\[]?{_YEAR}{_SPAN}[)\]]?)?", re.I)


@dataclass(frozen=True)
class Style:
    """How the names of one podcast are written. ``month_first``: "05-13-2024"; ``short_dates``: "240513 Title";
    ``counted``: a number without a mark counts the episodes ("12 Title", "The Show 45")."""
    month_first: bool = False
    short_dates: bool = False
    counted: bool = False


PLAIN = Style()


def _cut(name: str) -> str:
    return unicodedata.normalize("NFC", (name or "")[:MAX_NAME])


def valid_date(y: str, m: str, d: str) -> str | None:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def date_in(name: str, style: Style = PLAIN) -> tuple[str | None, str]:
    """(YYYY-MM-DD, the name without it) from "2024-05-01 Title", "Title 20240501", "1.5.2024 Title",
    "May 1, 2024 - Title", "1 maja 2024"."""
    name = _cut(name)
    numbers = [(_MDY_ANY, (4, 1, 3))] if style.month_first else [(_DMY, (4, 3, 1)), (_MDY, (4, 1, 3))]
    short = [(_YYMMDD, (1, 3, 4))] if style.short_dates else []
    for rx, order in ((_YMD, (1, 3, 4)), *numbers, (_D_MONTH_Y, (3, 2, 1)), (_MONTH_D_Y, (3, 1, 2)), *short):
        if m := rx.search(name):
            y, month, day = (m.group(i) for i in order)
            found = valid_date(f"20{y}" if len(y) == 2 else y, _MONTHS.get(month.lower(), month), day)
            if found:
                rest = _EMPTY_BRACKETS.sub(" ", f"{name[:m.start()]} {name[m.end():]}")
                return found, re.sub(r"\s+", " ", rest).strip(" -–_.,")
    return None, name


def number_in(name: str, style: Style = PLAIN) -> int | None:
    """The episode number of a name: "S02E05", "Season 2 Episode 5" and "2x05" (as 2005), "Episode 12", "Odcinek 12",
    "#12", "E12", "012 - Title", "The Show 012 - Title". A date, a year and the count of the bonus episodes are never read
    as a number."""
    _d, name = date_in(name, style)
    for rx in (_SXE, _SEASON, _X):
        if m := rx.search(name):
            return int(m[1]) * 1000 + int(m[2])
    if _BONUS.search(name):
        return None
    for rx in (_EPISODE, _E, _HASH, _NR, _BRACKET):
        if m := rx.search(name):
            return int(m[1])
    if m := _LEADING.match(name) or _BARE.match(name):
        if len(m[1]) == 4 and 1900 <= int(m[1]) <= 2099:
            return None  # a year at the start
        if m.re is _LEADING or style.counted or m[1].startswith("0"):
            return int(m[1])
    if (m := _TAIL.match(name.strip())) and (style.counted or m[2].startswith("0") and m.end() < len(name.strip())):
        return int(m[2])
    return None


def title_from_name(stem: str, style: Style = PLAIN) -> str:
    """A file name as an episode title: underscores as spaces, a date (shown on its own) taken out."""
    raw = re.sub(r"\s+", " ", _cut(stem).replace("_", " ")).strip()
    rest = re.sub(r"\s+", " ", date_in(stem, style)[1].replace("_", " ")).strip(" -–.")
    return rest or raw


def _counted(names: Sequence[str]) -> bool:
    """Most names carry a number without a mark in the same place, all different and close together: a count of the
    episodes, not "3 Things", "7 Habits", "10 Tips"."""
    found: list[tuple[str | None, int]] = []
    for name in names:
        if m := _BARE.match(name):
            found.append((None, int(m[1])))
        elif m := _TAIL.match(name.strip()):
            found.append((fold(m[1]), int(m[2])))
    if not found:
        return False
    place, count = Counter(p for p, _n in found).most_common(1)[0]
    numbers = [n for p, n in found if p == place]
    return (count >= max(2, 0.8 * len(names)) and len(set(numbers)) == count
            and max(numbers) - min(numbers) < 2 * count)


def style_of(names: Sequence[str]) -> Style:
    """How the names of one podcast's episodes are written (see the module text)."""
    names = [_cut(n) for n in names]
    # month first: proven by one name ("05-13-2024") while none says the opposite ("13-05-2024")
    month_first = (any(_MDY.search(n) and not _YMD.search(n) for n in names)
                   and not any((m := _DMY.search(n)) and int(m[1]) > 12 for n in names))
    undated = [n for n in names if date_in(n, Style(month_first))[0] is None]
    short = len(undated) >= 2 and sum(bool(_YYMMDD.search(n)) for n in undated) >= 0.8 * len(names)
    style = Style(month_first, short)
    return Style(month_first, short, _counted([date_in(n, style)[1] for n in names]))


# --- the order of the episodes -----------------------------------------------------------------------------------

ORDER_RULES = ("date", "number", "name", "file_date")


def order_rule(rows: Sequence[dict]) -> str:
    """How a podcast's episodes go in time order (see the module text): one of ``ORDER_RULES``."""
    n = len(rows)
    if not n:
        return "name"

    def most(count: int) -> bool:
        return 3 * count >= 2 * n

    if most(sum(bool(r.get("date")) for r in rows)):
        return "date"
    numbers = [r["number"] for r in rows if r.get("number") is not None]
    if most(len(numbers)) and len(set(numbers)) >= 0.9 * len(numbers):
        return "number"
    # numbers that repeat (tags that are all 1) say nothing: then neither do the names they were read from
    if len(numbers) < n and sum(videos.has_lesson_number(r["key"]) for r in rows) >= 0.6 * n:
        return "name"
    return "file_date"


def order_episodes(rows: Sequence[dict]) -> tuple[list[dict], str]:
    """``rows`` ({"key", "date", "number", "mtime"}) oldest first, and the rule used."""
    rule = order_rule(rows)

    def name(r: dict) -> tuple:
        return natural_key(r["key"])

    def written(r: dict) -> tuple:
        return r.get("mtime") or 0, name(r)

    if rule == "name":
        return sorted(rows, key=name), rule
    if rule == "file_date":
        return sorted(rows, key=written), rule
    out = sorted((r for r in rows if r.get(rule) is not None), key=lambda r: (r[rule], name(r)))
    rest = sorted((r for r in rows if r.get(rule) is None), key=written)
    times = [written(r)[0] for r in out]
    if len(set(times)) > 1 and sum(a <= b for a, b in zip(times, times[1:])) >= 0.9 * (len(times) - 1):
        for r in rest:
            out.insert(sum(written(o)[0] <= written(r)[0] for o in out), r)
        return out, rule
    opening = [bool(_FIRST.search(r["key"])) for r in rest]
    return [r for r, o in zip(rest, opening) if o] + out + [r for r, o in zip(rest, opening) if not o], rule


# --- season and year folders --------------------------------------------------------------------------------------

def is_season(folder: str) -> bool:
    """A folder name that names only a season or a year of a show: "Season 1", "S02", "2023", "Sezon 3 (2021)"."""
    return bool(_SEASON_FOLDER.fullmatch(re.sub(r"\s+", " ", _cut(folder).replace("_", " ")).strip()))
