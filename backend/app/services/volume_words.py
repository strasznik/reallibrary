"""Volume and chapter numbers as other languages, scripts and habits write them in file names.

``filename_parser`` knows "Vol. 5" and "Ch. 12". This module rewrites the other forms to these two before it reads a
name: "Example Tome 5", "Example - Kapitel 12", "Example 第05巻", "Example v02c012", "Example S2 Ep. 14", a range
("Example c001-010" is chapter 1 with ``ParsedName.last`` 10), and what a name says in brackets ("[2004]", "(Vol. 04)",
"(3-in-1 Edition)", "[Oneshot]"). The words are data (``app/data/volume_words.json``).

Many of these words are ordinary words or names too ("Rock Band 12", "Tom 001", "V 001", "Lost Episode 003"), so a word
counts only right before a number, only with a series name in front of it, and the ones listed as "ordinary" only in the
places that list gives. ``tests/test_volume_words.py`` holds the names that must be read and the ones that must not
change; a new word needs rows in both. New forms only: a file already in a library is read as when it came in
(``parse_filename(new_forms=False)``)."""

import functools
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .filename_parser import ParsedName

_NUM = r"\d{1,4}(?:\.\d{1,2})?"
_END = r"\d{1,3}(?:\.\d)?(?!\d)"
_TO = r"[-–~〜～&]"
_AGAIN = r"(?:v|c|ch\.?|vol\.?)"  # "v01-v03", "Vol. 1 - Vol. 3"
_RANGE = rf"(?P<a>{_NUM})(?:(?:{_TO}{_AGAIN}?|\s*{_TO}\s*{_AGAIN}\s*)(?P<b>{_END}))?"
_REPEATED = r"(?:\s*[vx]\d)?"  # "c012v2", "c012x1": another version of the scan

_FRENCH_VOLUME = re.compile(r"(?<=\s)T(\d{1,3})(?=\s*(?:$|-\s))")  # "Example T05", "Example - T05 - Subtitle"
_SEASON_EPISODE = re.compile(
    r"(?<!\w)S(?:eason\s*)?0*(\d{1,2})\s*(?:-\s*)?(?:E|Ep\.?|Episode|Ch\.?|Chapter)\s*(\d{1,4}(?:\.\d)?)(?!\w)", re.I)
_GLUED = re.compile(r"(?<!\w)(v\d{1,3}(?:\.\d)?)(c\d{1,4})", re.I)  # "v02c012"
_REVISION = re.compile(r"(?<=\s)(\d{2,4})v\d(?=\s|$)")  # "045v3": the third version of 45
_ADDRESS = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-(?:chapter|vol|volume)-\d{1,4}")  # "paper-crane-chapter-45"
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
_CJK_BRACKET = re.compile(r"(?<=[぀-ヿ㐀-鿿가-힯])\s*\((\d{1,3})\)")
_WIDE = str.maketrans("０１２３４５６７８９（）　", "0123456789() ")
_SQUARE_YEAR = re.compile(r"\[\s*((?:19|20)\d\d)(?:[-.](0[1-9]|1[0-2]))?(?:[-.]\d\d)?\s*\]")
_SQUARE_ONE_SHOT = re.compile(r"\[\s*one[\s-]?shot\s*\]", re.I)
_SQUARE_VOLUME = re.compile(r"\[\s*v(?:ol)?\.?\s*(\d{1,3})\s*\]", re.I)
_ROUND_VOLUME = re.compile(r"\(\s*v(?:ol)?\.?\s*(\d{1,3})\s*\)", re.I)
_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)")
# "3-in-1" in brackets, before "Edition" or before the volume mark: several volumes in one book ("Example 2-in-1 012"
# is a title)
_N_IN_ONE = re.compile(r"(?<![\w-])[2-9]\s*-?\s*in\s*-?\s*1(?:\s+edition\b|(?=[^()]*\))"
                       r"|(?=[\s,-]*v(?:ol)?\.?\s*\d{1,3}(?:\s*[\[(]|\s*$)))", re.I)
_APOSTROPHE = re.compile(r"(?<=[A-Za-z])_(?=(?:s|t)\b)")
_CONTRACTION = re.compile(r"(?<![A-Za-z0-9])(i|you|he|she|it|we|they|who|what|how|that|there)_(re|ll|ve|d|m)\b", re.I)


@dataclass(frozen=True)
class Words:
    """The compiled lists. Every pattern but ``total`` has the groups a (the number) and b (the end of a range)."""
    volume: re.Pattern
    chapter: re.Pattern  # also ``letter`` ("ch. 12a")
    counters: tuple[tuple[re.Pattern, str], ...]  # (pattern, "Vol." | "Ch.")
    total: re.Pattern


def _alternatives(words: list[str], ordinary: dict[str, tuple[str, ...]]) -> str:
    from .filename_parser import base_letter

    out = []
    for word in sorted(words, key=len, reverse=True):
        # "díl" is written "dil" too
        text = "".join(f"[{ch}{plain}]" if len(plain := base_letter(ch)) == 1 and plain != ch and plain.isascii()
                       else re.escape(ch) for ch in word)
        text += "" if word.endswith(".") else r"\.?"
        for place in ordinary.get(word, ("",)):
            out.append({"": "{}", "dash": "(?<=[-,] ){}", "short": r"{}(?=\s*\d\d?(?!\d))",
                        "range": r"{}(?=\s*\d+\s*-)"}[place].format(text))
    return "|".join(out)


@functools.lru_cache(maxsize=1)
def _compiled(table) -> Words:
    ordinary = dict(table.ordinary)

    def words(entries, tail: str) -> re.Pattern:
        return re.compile(rf"(?<!\w)(?:{_alternatives(list(entries), ordinary)})\s*{_RANGE}{tail}(?!\w|\.\d)", re.I)

    ordinal = f"[{''.join(table.ordinal)}]"
    span = rf"(\d{{1,4}}(?:\.\d)?)(?:\s*{_TO}\s*{ordinal}?(\d{{1,4}}))?"

    def counter(after, after_ordinal, before) -> re.Pattern:
        forms = [rf"\s*(?:{ordinal}\s*)?{span}\s*[{''.join(after)}]"]
        if after_ordinal:
            forms.append(rf"\s*{ordinal}\s*{span}\s*[{''.join(after_ordinal)}]")
        if before:
            forms.append(rf"\s*[{''.join(before)}]\s*(\d{{1,4}})(?!\d)")
        return re.compile("|".join(forms))

    return Words(
        words(table.volume, ""),
        # "c12a" is not read ("c4d", "c2c"): a letter only after a written-out word
        words(table.chapter, rf"(?P<letter>(?<!c\d)(?<!c\d\d)(?<!c\d\d\d)[a-d])?{_REPEATED}"),
        ((counter(*table.volume_counters), "Vol."), (counter(*table.chapter_counters), "Ch.")),
        re.compile(rf"\s*[{''.join(table.total)}]\s*(\d{{1,3}})\s*"
                   rf"[{''.join(dict.fromkeys((*table.volume_counters[0], *table.volume_counters[1])))}]"))


def _words() -> Words:
    from .data_lists import shipped

    return _compiled(shipped("volume_words"))


def apostrophes(stem: str) -> str:
    """"_" written for an apostrophe: "Heaven_s", "Don_t", "We_ll"; "Night Shift_re" is no "Night Shift're"."""
    return _CONTRACTION.sub(r"\1'\2", _APOSTROPHE.sub("'", stem))


@dataclass
class Brackets:
    """What the brackets of a name say about its number and date; used once the rest of the name is read."""
    year: int | None = None
    month: int | None = None
    volume: int | None = None


def read_brackets(text: str, out: "ParsedName") -> tuple[str, Brackets]:
    """The name before its brackets are dropped, with letters in one piece (macOS writes "が" as two): "[2004]" and
    "[2002-03]" are its date, "(Vol. 04)" and "[Vol. 04]" its volume when nothing else in the name says a number,
    "(3-in-1 Edition)" an omnibus, "[Oneshot]" a one-shot, "全12巻" how many volumes there are."""
    text, found = unicodedata.normalize("NFC", text), Brackets()
    if _ADDRESS.fullmatch(text):
        text = text.replace("-", " ")
    if _CJK.search(text):
        text = text.translate(_WIDE)
        if m := _words().total.search(text):
            out.count = int(m.group(1))
            text = f"{text[:m.start()]} {text[m.end():]}"
        text = _CJK_BRACKET.sub(r" Vol. \1 ", text, count=1)
    if _SQUARE_ONE_SHOT.search(text):
        out.format_hint = "one_shot"
    if m := _SQUARE_YEAR.search(text):
        found.year, found.month = int(m.group(1)), int(m.group(2)) if m.group(2) else None
    if _N_IN_ONE.search(text):
        out.format_hint = "omnibus"
        text = re.sub(r"\(\s*\)", " ", _N_IN_ONE.sub(" ", text))
    if (m := _SQUARE_VOLUME.search(text)) and not re.search(r"\d", _BRACKETS.sub("", text)):
        found.volume = int(m.group(1))
    if m := _ROUND_VOLUME.search(text):
        found.volume = int(m.group(1))
    return text, found


def _named_before(text: str, end: int) -> bool:
    """A letter outside brackets stands before this place: there is a series name in front of the word."""
    return bool(re.search(r"[^\W\d_]", _BRACKETS.sub("", text[:end])))


def canonical(text: str, out: "ParsedName") -> str:
    """The name (its brackets read already) with its volume and chapter written as " Vol. N " and " Ch. N "; the end of
    a range goes to ``out.last``."""
    from .filename_parser import normalize_number

    words = _words()
    if _CJK.search(text):
        for rx, word in words.counters:
            if m := rx.search(text):
                nums = [g for g in m.groups() if g]
                out.last = normalize_number(nums[1]) if len(nums) > 1 else None
                text = f"{text[:m.start()]} {word} {nums[0]} {text[m.end():]}"
    text = _REVISION.sub(r"\1", _GLUED.sub(r"\1 \2", text))
    if (m := _SEASON_EPISODE.search(text)) and _named_before(text, m.start()):
        # a season is a series of its own: its episodes are numbered from 1
        text = f"{text[:m.start()].rstrip(' -')} Season {m.group(1)} Ch. {m.group(2)} {text[m.end():]}"
    if "#" in text:
        return text  # the number is said already
    chapter, volume = words.chapter.search(text), words.volume.search(text)
    if chapter and not _named_before(text, chapter.start()):
        chapter = None  # "Chapter01.pdf", "C64 ...": no series to cut from
    if chapter and re.match(r"ep", chapter.group(0), re.I) and re.search(r"\d", text[chapter.end():]):
        chapter = None  # "Example Episode 1 - The Title 003": a part of the title, the issue number comes later
    if volume and not _named_before(text, volume.start()):
        volume = None  # "V 001", "Tom 001", "V2 Rocket": the word is the title
    if volume and chapter and chapter.start() < volume.start():
        chapter = None  # "Example - Chapter 2 v01": the arc's own name
    if volume and chapter and chapter.group("b"):
        # "Vol.03 Ch.021-029": the file is volume 3, the chapters say what is in it
        out.last = normalize_number(volume.group("b")) if volume.group("b") else None
        return f"{text[:volume.start()]} Vol. {volume.group('a')} {text[volume.end():chapter.start()]} " \
               f"{text[chapter.end():]}"
    if chapter:
        head = text[:chapter.start()]
        if volume:  # "Vol. 3 Ch. 21": chapter 21 of volume 3
            head = f"{head[:volume.start()]} Vol. {volume.group('a')} {head[volume.end():]}"
        return f"{head} Ch. {_first(chapter, out)}{chapter.group('letter') or ''} {text[_end(chapter, out):]}"
    if volume:
        return f"{text[:volume.start()]} Vol. {_first(volume, out)} {text[_end(volume, out):]}"
    if (m := _FRENCH_VOLUME.search(text)) and _named_before(text, m.start()) and not re.search(r"\d", text[m.end():]):
        return f"{text[:m.start()]} Vol. {m.group(1)} {text[m.end():]}"
    return text


# "Example nr 12", "Example - zeszyt 3", "Example Issue #4". "No." is not one of them: "Monster No. 8" is a title. The
# number ends the name, or a dash or a year follows: "Agent Nr 7 001" and "Agent Nr 7 - 001" are numbered 1.
_ISSUE_WORD = re.compile(r"(?<![\w-])(?:nr|numer|zeszyt|issue|iss)(?![\w-])\.?\s*(?:(?P<hash>#)|(?P<n>\d{1,4}(?:\.\d{1,2})?[a-z]?)"
                         r"(?=\s*(?:$|[-–—:,]\s+(?!\d)|\s(?P<year>(?:19|20)\d\d)\s*$)))", re.I)
# What stands before the word when it belongs to the title: "The Last Issue 3", "Holiday Issue 2", "Czarny zeszyt 1"
_TITLE_BEFORE = re.compile(
    r"(?<!\w)(?:the|an?|my|our|this|that|one|first|last|final|next|new|old|big|special|double|preview|collector'?s|anniversary|"
    r"birthday|christmas|halloween|holiday|valentine'?s?|swimsuit|spring|summer|autumn|fall|winter|"
    r"ten|mój|nasz|pierwszy|ostatni|nowy|stary|specjalny|świąteczny|czarny|biały|czerwony|niebieski|zielony|żółty|szary|"
    r"szkolny|tajny)\s*$", re.I)
_SEGMENT_NUMBER = re.compile(r"(?<![\w#])(?!(?:19|20)\d\d\b)\d{1,4}(?:\.\d+)?[a-z]?\s*(?:$|[-–—:,]\s)", re.I)


def _numbered_before(head: str) -> bool:
    """A part of the name before this place ends in a number of its own: "Example 003 - ...", "Hangar 77 ..."."""
    return bool(_SEGMENT_NUMBER.search(head))


def issue_word(text: str) -> str:
    """The name with the issue number after a word for "issue" written as "#12" ("Example nr 12" -> "Example #12"). A name
    where the word may be a part of the title stays as it is."""
    m = _ISSUE_WORD.search(text)
    if not m or ("#" in text) != bool(m.group("hash")) or not _named_before(text, m.start()):
        return text
    head = text[:m.start()]
    if _TITLE_BEFORE.search(head) or re.search(r"(?<!\w)Ch\. \d", head) \
            or _numbered_before(re.sub(r"(?<!\w)Vol\. \d+(?:\.\d+)?\s*$", "", head.rstrip(" -–—:,"))):
        return text
    if m.group("hash"):
        return f"{head} {text[m.end() - 1:]}"
    if re.fullmatch(r"(?:19|20)\d\d", m.group("n")):
        return text  # "Example Issue 1984": a year or a number
    return f"{head} #{m.group('n')} {text[m.end():]}"


_SPELLED = {word: i for i, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
    "nineteen twenty".split(), 1)}
# "Example Volume One", "Example Book Two - Subtitle", "Example Compendium Three", "Example Book 2": the number ends the
# name, or a dash or a year follows. A number word counts after these words only ("Year One", "Fantastic Four").
_SPELLED_VOLUME = re.compile(rf"(?<![\w-])(?P<word>vol(?:ume)?|book|compendium)(?![\w-])\.?\s*"
                             rf"(?:(?P<spelled>{'|'.join(_SPELLED)})|(?P<n>\d{{1,2}}))(?!\w)"
                             r"(?=\s*(?:$|[-–—:,]\s+(?!\d)|\s(?:19|20)\d\d\s*$))", re.I)
# A "Book" that belongs to the title: "The Jungle Book 2", "Space Patrol Sketch Book 3"
_BOOK_TITLE = re.compile(
    r"(?<!\w)(?:(?:the|an?|my|our|your|his|her|their)(?:\s+[\w'’.-]+)?|\w+ing|\w+['’]s|art|big|black|blue|bumper|children'?s|"
    r"colou?r|comics?|cook|data|fact|first|fun|game|golden|green|gift|good|guide|hand|holy|horror|joke|jungle|last|little|"
    r"love|new|note|old|photo|phrase|picture|play|pocket|pop-?up|puzzle|quiz|record|red|rule|school|scrap|secret|sketch|"
    r"song|source|special|spell|stamp|sticker|story|strip|test|text|toy|white|work|year|yellow)\s*$", re.I)


def spelled_volume(text: str) -> str:
    """The name with "Volume One", "Book Two", "Compendium Three" or "Book 2" written as " Vol. N ", when nothing else in
    it says a number. A name where "Book" may belong to the title stays as it is."""
    m = _SPELLED_VOLUME.search(text)
    if not m or "#" in text or m.group("n") and m.group("word").lower() != "book":
        return text
    head = text[:m.start()]
    words = _words()
    if not _named_before(text, m.start()) or _numbered_before(head) or words.volume.search(text) or words.chapter.search(text):
        return text
    if m.group("word").lower() == "book" and not re.search(r"[-–—:,]\s*$", head) and (
            _BOOK_TITLE.search(head) or m.group("n") and len(head.split()) < 2):
        return text
    kept = m.group("word") if m.group("word").lower() == "compendium" else ""  # it says the format too
    return f"{head}{kept} Vol. {m.group('n') or _SPELLED[m.group('spelled').lower()]} {text[m.end():]}"


_ONLY_NUMBER = re.compile(rf"(?:(?:v|vol(?:ume)?|ch|chapter|issue|no)\b\.?|v(?=\d)|#)?\s*({_NUM})", re.I)


def repeats_number(title: str | None, number: str | None, series: str | None = None) -> bool:
    """Whether a title says nothing but the number the comic has anyway: "v01", "Volume 4", "#12", "第02巻",
    "Example, Vol. 4" of the series "Example". Another number ("Volume 2" of issue 1), a range or any other word is a
    title ("Book One", "Vol. 4: The Return")."""
    from .filename_parser import ParsedName, number_value

    text = unicodedata.normalize("NFC", title or "").strip()
    if not text or not number:
        return False
    name = unicodedata.normalize("NFC", series or "").strip()
    if name and text.casefold().startswith(name.casefold()):
        text = text[len(name):]
    text, out = text.strip(" ,:;-–—()"), ParsedName(series="")
    if _ONLY_NUMBER.fullmatch(text) is None:
        text = canonical(f"X {text.translate(_WIDE)}", out).strip()[1:].strip()
    m = _ONLY_NUMBER.fullmatch(text) if out.last is None else None
    return m is not None and number_value(m.group(1)) == number_value(number)


def _first(m: re.Match, out: "ParsedName") -> str:
    """The number; the end of its range goes to ``out.last`` ("12-1" and "1-002" are no ranges)."""
    from .filename_parser import normalize_number

    a, b = m.group("a"), m.group("b")
    if b and float(b) > float(a) and out.last is None and not (b.startswith("0") and len(b) > len(a)):
        out.last = normalize_number(b)
    return a


def _end(m: re.Match, out: "ParsedName") -> int:
    """Where the rest of the name begins: after the range, or after the number when "-2" belongs to the title."""
    return m.end() if not m.group("b") or out.last else m.end("a")
