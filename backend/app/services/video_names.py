"""What the names of video files and folders say: a course's author and title, which folders are chapters, the order
and the titles of lessons. Names only: no disk, no database (services/videos.py reads the folders and asks here).

* Author and title of a Dump course (``dump_name_hints``): a known course platform ("Udemy - Example Course") or a
  person there is evidence for (a known given name, an author the library has already) is the author; without evidence
  the whole name is the title and the user fills in the author. A wrong author hides, an empty one is seen.
* Chapters (``are_chapters``): folders named with a chapter word and a number ("Section 2", "Moduł 3") or with numbers
  that run ("01 - ...", "02 - ..."). "10 Things to Know" and "3D Modelling" are titles.
* Order (``order_key``): by the parts of the path, numbers by value; the file type counts last, so "Riff.mp4" comes
  before "Riff 2.mp4". ``has_lesson_number`` / ``by_date``: names without an ordering number go by file date.
* Lesson titles (``lesson_titles``): the file name without what a download adds: resolution, codec, a YouTube id, the
  full-width signs yt-dlp writes for ":" and "?", the site's or the course's name repeated on most lessons. The names
  on disk stay; a cleaned title is never empty and never the same for two lessons of a chapter.

The word lists are ``app/data/video_words.json``."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from .filename_parser import natural_key


@dataclass(frozen=True)
class Words:
    """``app/data/video_words.json``, checked by ``data_lists``."""

    platforms: dict[str, str]  # a spelling (``_plain``) -> the name shown
    chapter_words: frozenset[str]
    extras_folders: frozenset[str]
    subtitle_folders: frozenset[str]
    languages: dict[str, str]  # a language's name (``fold``) -> its ISO 639-1 code


def parse_words(data: dict) -> Words:
    """The data file's content; ValueError says what is wrong with it."""
    def strings(key: str) -> frozenset[str]:
        items = data.get(key)
        if not isinstance(items, list) or not items or not all(isinstance(x, str) and x.strip() for x in items):
            raise ValueError(f"'{key}' must be a list of texts")
        if len(set(items)) != len(items) or any(fold(x) != x for x in items):
            raise ValueError(f"'{key}' must hold each word once, in lower case and without diacritics")
        return frozenset(items)

    platforms: dict[str, str] = {}
    for entry in data.get("platforms") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or set(entry) - {"name", "aliases"}:
            raise ValueError("'platforms' entries need a 'name' and may have 'aliases'")
        for spelling in (entry["name"], *entry.get("aliases", [])):
            if _plain(spelling) in platforms:
                raise ValueError(f"'platforms' lists {spelling!r} twice")
            platforms[_plain(spelling)] = entry["name"]
    languages = data.get("languages")
    if not platforms or not isinstance(languages, dict) or not all(
            fold(k) == k and re.fullmatch(r"[a-z]{2}", str(v)) for k, v in languages.items()):
        raise ValueError("'platforms' and 'languages' (a name in lower case: its two-letter code) are needed")
    return Words(platforms, strings("chapter_words"), strings("extras_folders"), strings("subtitle_folders"),
                 dict(languages))


def words() -> Words:
    from .data_lists import shipped

    return shipped("video_words")


def fold(text: str) -> str:
    """Lower case without diacritics ("Część" -> "czesc"); other scripts keep their letters."""
    text = unicodedata.normalize("NFKD", (text or "").casefold().replace("ł", "l"))
    return unicodedata.normalize("NFC", _LATIN_MARKS.sub(r"\1", text))


_LATIN_MARKS = re.compile(r"([a-z])[\u0300-\u036f]+")


def _plain(text: str) -> str:
    return " ".join(fold(text).replace("’", "'").split())


# --- tidying a name -----------------------------------------------------------------------------------------------

_TAGS = re.compile(r"\[[^\]]*\]|\{[^}]*\}")


def clean_name(text: str) -> str:
    """A folder or file name as a title: no "[FreeCourseSite.com]" tags, underscores; dots as spaces when the name
    has no spaces ("Container.Mastery.2024"). Never empty when the name was not."""
    raw = text.replace("_", " ")
    if " " not in raw.strip() and raw.count(".") >= 2:
        raw = raw.replace(".", " ")
    out = re.sub(r"\s+", " ", _TAGS.sub(" ", raw)).strip(" -–.")
    return out or re.sub(r"\s+", " ", raw).strip(" -–.") or text


# yt-dlp writes these for the signs a file name cannot hold; in a Chinese, Japanese or Korean name they are the text's own
_WIDE = str.maketrans({"：": ":", "？": "?", "｜": "|", "＂": '"', "＊": "*", "＜": "<", "＞": ">", "⧸": "/", "⧹": "\\"})
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def tidy(text: str) -> str:
    """One Unicode form (a name copied from a Mac is decomposed) and ordinary signs for yt-dlp's full-width ones."""
    text = unicodedata.normalize("NFC", text)
    return text if _CJK.search(text) else text.translate(_WIDE)


# the technical end of a downloaded file's name: a resolution, codec or source, with a bitrate or sound format after it
_STRONG = (r"\d{3,4}\s?[x×]\s?\d{3,4}|(?:240|360|480|540|576|720|1080|1440|2160)[pi](?:\s?\d{2}(?:\s?fps)?)?"
           r"|web-?(?:rip|dl)|hdtv|(?:tv|dvd|bd)rip|blu-?ray|xvid|divx|[hx]\.?26[45]|hevc"
           r"|(?-i:TUTORiAL|BOOKWARE)-\w{2,12}")  # a release group's mark
_WEAK = r"\d{2,6}\s?k(?:bps)?|\d{2}\s?fps|aac|ac3|4k|u?hd"
_TECH_TAIL = re.compile(r"(?i)(?:[\s_-]|(?<!\.)\.(?!\.))*(?:(?<=[\s._\])-])|(?=[\[(])|^)[\[(]?\s*"
                        rf"(?:{_STRONG})(?:[\s._-]+(?:{_STRONG}|{_WEAK}))*"
                        r"\s*[\])]?(?:[\[(]\d{1,2}[\])])?\s*$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
# a piece between dashes that reads as text: words with a vowel ("MasterClass", "Kubernetes1"), capitals, a number
_WORD = r"[A-Z]?[a-z]*[aeiouy][a-z]+|[AEIOUY][a-z]{2,}|[A-Z]?[a-z]+[aeiouy]|[A-Z]{2,5}"
_PIECE = re.compile(rf"(?:{_WORD}){{1,3}}\d{{0,4}}|[A-Z]{{2,11}}|\d+[a-z]?|[A-Za-z]{{1,2}}")
_PLAIN_PIECE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+|\d+")
_COPY = r"(?:\s*[\[(]\d{1,2}[\])]|\s-\s(?:copy|kopia|kopie))"
_YT_TAIL = re.compile(rf"(?:\s*\[(?P<bracket>[A-Za-z0-9_-]{{11}})\]|\s*\((?P<paren>[A-Za-z0-9_-]{{11}})\)"
                      rf"|-(?P<dash>[A-Za-z0-9_-]{{11}}))(?P<after>(?:{_COPY}|\.[a-z]{{2,3}}(?:-[A-Za-z]{{2,4}})?)*)$")


def _reads_as_words(text: str, piece: re.Pattern = _PIECE) -> bool:
    """"hello-world", "MasterClass", "CVE-2024-10": up to four pieces, each of them text. Of random ids 1 in 100 does."""
    pieces = [p for p in re.split(r"[-_]", text) if p]
    return len(pieces) <= 4 and all(_PIECE.fullmatch(p) and piece.fullmatch(p) for p in pieces)


def id_like(text: str) -> bool:
    """An 11-character text that looks like a YouTube id, not like words: a digit, or upper and lower case mixed inside
    it (not just a capital first letter). "Programming", "o-the-cours", "MasterClass" and "Kubernetes1" are not."""
    if not ID_RE.match(text) or _reads_as_words(text):
        return False
    return any(ch.isdecimal() for ch in text) or bool(re.search(r"[A-Z]", text[1:]) and re.search(r"[a-z]", text))


def split_id(stem: str, *, any_bracket: bool = False) -> tuple[str, str, str] | None:
    """(the name before it, the YouTube id, its form) of a name in one of yt-dlp's forms: "Title [ID]" ("bracket"),
    "Title-ID" ("dash"), "ID" ("stem"); a technical tail, a copy counter "(1)" and a language after it do not hide it.
    A bracket may hold any id but plain words ("[Programming]"), with ``any_bracket`` those too (yt-dlp's default form,
    for a caller that checks the id); the other forms need ``id_like``."""
    stem = stem.strip()
    for name in dict.fromkeys((stem, _TECH_TAIL.sub("", stem).rstrip())):
        if id_like(name):
            return "", name, "stem"
        m = _YT_TAIL.search(name)
        if m is None:
            continue
        found = m["bracket"] or m["paren"] or m["dash"]
        rest = name[:m.start()].rstrip()
        sure = id_like(found) or (m["bracket"] and (any_bracket or not _reads_as_words(found, _PLAIN_PIECE)))
        if rest and sure:
            return rest, found, "dash" if m["dash"] else "bracket"
    return None


_LOOSE_END = re.compile(r"(?:[\s_–—-]|(?<!\.)\.)+$")  # what joined the part taken off; an ellipsis stays


def strip_tail(text: str) -> str:
    """The name without its technical end and YouTube id ("Topic - 1280x720 240K", "Topic-a1B2c3D4e5F" -> "Topic");
    a name that is nothing else stays."""
    text = text.strip()
    for _ in range(4):
        found = split_id(text)
        out = found[0] if found is not None and found[0] else _TECH_TAIL.sub("", text)
        if out != text:
            out = _LOOSE_END.sub("", out)
        if out == text or not re.search(r"\w", out):
            break
        text = out
    return text


def course_title(text: str) -> str:
    """A course's title from its folder name: ``clean_name`` without the technical end and a YouTube id."""
    return clean_name(strip_tail(tidy(text)))


# --- author and title of a Dump course ----------------------------------------------------------------------------

_SEP = re.compile(r"\s+[-–—|]\s+")
_BRACKET_FIRST = re.compile(r"^\s*\[([^\[\].]{2,40})\]\s*(.+)$")  # "[Platform] Course" (a "[site.com]" tag is noise)
# words that make a side of "X - Y" a course title, never a person ("Container Mastery - Jan Example")
_COURSE_WORDS = frozenset("""course courses tutorial tutorials bootcamp masterclass mastery complete guide training crash
essentials fundamentals beginners beginner advanced zero hero edition part version introduction intro kurs kursu
szkolenie podstawy od zera dla poradnik""".split())
_NAME_WORD = re.compile(r"^[^\W\d_a-z][\w'.-]*$")
_PEOPLE_JOIN = re.compile(r"\s+(?:i|oraz|and|und|et|y|&)\s+|\s*,\s*")
MAX_PEOPLE = 3


@dataclass(frozen=True)
class Known:
    """The authors a library has already: ``courses`` (whole names of its video courses' authors, a one-word channel
    too) and ``people`` (``authors.author_key`` of the authors of books and audiobooks)."""

    courses: frozenset[str] = frozenset()
    people: frozenset[str] = frozenset()


NOBODY = Known()


def known_authors(courses: Iterable[str], people: Iterable[str]) -> Known:
    """``Known`` from the stored authors of courses and the author keys of books and audiobooks."""
    return Known(frozenset(_plain(a) for a in courses if a), frozenset(people))


def platform(text: str) -> str | None:
    """The course platform a whole text names, as the app writes it."""
    return words().platforms.get(_plain(text))


def _capitalised(text: str, least: int) -> bool:
    """Shaped like a name: ``least``-4 capitalised words, no digits, no word of a course title."""
    parts = text.split()
    return (least <= len(parts) <= 4 and len(text) <= 40 and not re.search(r"\d", text)
            and all(_NAME_WORD.match(w) for w in parts) and not {w.casefold() for w in parts} & _COURSE_WORDS)


def person_evidence(text: str, known: Known = NOBODY) -> int:
    """How sure it is that ``text`` names people: 2 = the library has them as authors, 1 = every one of them carries a
    known given name or initials, 0 = nothing says so."""
    from .authors import author_key
    from .person_names import is_given

    if _plain(text) in known.courses:
        return 2
    people = [p for p in _PEOPLE_JOIN.split(text) if p]
    if not people or len(people) > MAX_PEOPLE:
        return 0
    sure = 2
    for person in people:
        if not _capitalised(person, 2):
            return 0
        if author_key(person) in known.people:
            continue
        sure = 1
        parts = person.split()
        given = is_given(parts[0].split("-")[0], strict=True) or is_given(parts[-1], strict=True)
        if not given and not re.fullmatch(r"(?:[^\W\d_]\.){1,3}", parts[0]):
            return 0
    return sure


def dump_name_hints(name: str, known: Known = NOBODY) -> tuple[str, str]:
    """(author, title) of a Dump course from its folder name: "[Platform] Course", "Platform - Course", "Course Name -
    Author", "Author - Course"; no author ("") when the name gives no evidence of one (the user fills it on the card)."""
    m = _BRACKET_FIRST.match(name)
    if m:
        who = clean_name(m.group(1))
        if platform(who) or person_evidence(who, known) or (_capitalised(who, 1) and not _code(who)):
            return platform(who) or who, course_title(m.group(2))
    title = course_title(name)
    seps = list(_SEP.finditer(title))
    if seps:
        left, after = title[:seps[0].start()], title[seps[0].end():]
        before, right = title[:seps[-1].start()], title[seps[-1].end():]
        if platform(left):
            return platform(left), after
        if platform(right):
            return platform(right), before
        first, last = person_evidence(left, known), person_evidence(right, known)
        if last > first:
            return right, before
        if first > last:
            return left, after
        if not first and _reads_as_title(left) and _surname_pair(right):
            return right, before  # "Container Mastery - Ola Example": the first half cannot be the author
    elif " " not in name.strip() and " " in title:  # "Udemy.Example.Course", "Udemy_Example_Course"
        parts = title.split()
        for n in (3, 2, 1):
            if len(parts) > n and platform(" ".join(parts[:n])):
                return platform(" ".join(parts[:n])), " ".join(parts[n:])
    return "", title


def _code(text: str) -> bool:
    """A tag of up to three capitals ("ENG", "PL"): a language or a quality, no author."""
    return bool(re.fullmatch(r"[A-Z]{2,3}", text))


def _reads_as_title(text: str) -> bool:
    return bool({w.casefold() for w in text.split()} & _COURSE_WORDS)


def _surname_pair(text: str) -> bool:
    """Exactly two capitalised words with lower-case endings ("Ola Example")."""
    return bool(re.fullmatch(r"[^\W\d_a-z][^\W\d_A-Z]+ [^\W\d_a-z][\w'-]*[^\W\d_A-Z]", text)) and _capitalised(text, 2)


# --- chapters -----------------------------------------------------------------------------------------------------

_SEP_NUMBER = re.compile(r"^\s*[\[(]?0*(\d{1,3})(?:\.\d+)?\s*[-–—._:)\]]")  # "01 - Basics", "2. Tools", "[3] End"
_PLAIN_NUMBER = re.compile(r"^\s*(\d{1,3})(?=\s|$)")  # "1 Start", but also "10 Things to Know"
_WORD_NUMBER = re.compile(r"^\s*([^\W\d_]+)\s*[-_.#]?\s*(?:\d|[ivx]+\b)")
_ROMAN = re.compile(r"^\s*([IVXL]+)(?=[.)\s_-])")
_ROMAN_VALUE = {"I": 1, "V": 5, "X": 10, "L": 50}


def are_chapters(names: Collection[str]) -> bool:
    """Whether sibling folders are the chapters of one course: at least half of them are named with a chapter word and
    a number, or with numbers. Numbers followed by a separator count when one is 0-2 or there are two of them; bare
    numbers with a zero in front may have some gaps; other bare ones ("7 Habits", "100 Days of Code") count only in an
    unbroken run from 0 or 1."""
    if not names:
        return False
    chapter_words = words().chapter_words
    named = 0
    separated, plain = [], []
    zero = False
    for name in names:
        m = _WORD_NUMBER.match(fold(tidy(name)))
        if m and m.group(1) in chapter_words:
            named += 1
        elif m := _SEP_NUMBER.match(name):
            separated.append(int(m.group(1)))
        elif m := _PLAIN_NUMBER.match(name):
            plain.append(int(m.group(1)))
            zero = zero or m.group(1).startswith("0")
    numbers = separated + plain
    counted = 0
    if separated or zero:
        near = max(numbers) - min(numbers) <= 2 * len(numbers) + 2
        if (near or not plain) and (min(numbers) <= 2 or len(separated) >= 2):
            counted = len(numbers)
    elif len(plain) >= 2 and min(plain) <= 1 and max(plain) - min(plain) <= len(plain) - 1 + len(plain) // 4:
        counted = len(plain)
    return (named + counted) * 2 >= len(names)


def _roman(name: str) -> int | None:
    m = _ROMAN.match(name)
    if m is None:
        return None
    values = [_ROMAN_VALUE[ch] for ch in m.group(1)]
    return sum(-v if v < after else v for v, after in zip(values, values[1:] + [0]))


def chapter_order(names: Collection[str]) -> dict[str, int]:
    """name -> its place among the chapters of a course: numbers by value, Roman ones when every chapter has one."""
    romans = {n: _roman(n) for n in names}
    if len(romans) > 1 and all(v is not None for v in romans.values()):
        ordered = sorted(romans, key=lambda n: (romans[n], _natural(n)))
    else:
        ordered = sorted(romans, key=_natural)
    return {n: i for i, n in enumerate(ordered)}


# --- the order of lessons -----------------------------------------------------------------------------------------

def _natural(text: str) -> list:
    return natural_key(unicodedata.normalize("NFC", text))


def order_key(rel: str) -> tuple:
    """The place of a file by its path in the course: folder by folder, then its name, the file type last."""
    p = PurePosixPath(rel)
    return [_natural(x) for x in (*p.parts[:-1], p.stem)], p.suffix.lower()


# technical numbers of a name: a resolution, a bitrate, a frame rate, a codec, a year
_TECH_NUMBERS = re.compile(r"(?i)\b\d{2,5}\s*[x×]\s*\d{2,5}\b|\b\d+(?:[.,]\d+)?\s*(?:k|kb|kbps|m|mb|mbps|gb|fps|hz|khz|bit)\b"
                           r"|\b\d{3,4}[pi]\b|\b[xh]\.?26[45]\b|\b(?:mp4|mp3|m4v|h264|h265|aac|ac3|5\.1|7\.1)\b"
                           r"|\b(?:19|20)\d{2}\b|\b[48]k\b")
_COPY_TAIL = re.compile(_COPY + r"+\s*$", re.I)


def has_lesson_number(name: str) -> bool:
    """A lesson name (without its file type) carries an ordering number: a digit is left once a copy counter ("(1)",
    "[2]"), a YouTube id and technical numbers (resolution, bitrate, frame rate, codec, a year) are taken out."""
    stem = _COPY_TAIL.sub("", name)
    found = split_id(stem)
    return bool(re.search(r"\d", _TECH_NUMBERS.sub(" ", found[0] if found is not None else stem)))


def by_date(rels: Iterable[str]) -> bool:
    """True when nothing in the lessons' paths (inside their chapter, without the file type) carries an ordering
    number: then file dates are the best evidence of their order."""
    rels = list(rels)
    return len(rels) > 1 and not any(has_lesson_number(part) for rel in rels for part in PurePosixPath(rel).parts)


# --- lesson titles ------------------------------------------------------------------------------------------------

_LEAD_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)*\s*[-–—._:)]*\s*")
_LAST_SEP = re.compile(r"\s+[-–—|]\s+|\s*\|\s+")
_FIRST_SEP = re.compile(r"\s+[-–—|]\s+|:\s+")
_LENGTH = re.compile(r"\s*\((?:(\d{1,2})[ :_.])?(\d{1,2})[ :_.](\d{2})\)\s*$")
_COUNTER = re.compile(r"(?:[\s_]?[\[(](\d{1,2})[\])]|[\s_](\d{1,2}))$")
_GENERIC = re.compile(r"(?i)(?:video|lesson|lecture|index|media|movie|output|\d+)")
SHARED_LEAST = 3  # a text repeated on fewer lessons is no site or course name
SHARED_PART = 0.6


def file_title(stem: str) -> str:
    """A file's name as it is, on one line and without underscores."""
    return " ".join(stem.replace("_", " ").split())


def _base_title(stem: str) -> tuple[str, str]:
    """One name cleaned on its own (signs, dots between words, the technical end, a YouTube id), and the copy counter
    " (2)" that stood behind the part taken off: twins of a lesson stay apart."""
    text = " ".join(tidy(stem).split())
    counter = ""
    m = _COUNTER.search(text)
    if m and strip_tail(text[:m.start()]) != text[:m.start()]:
        text, counter = text[:m.start()], f" ({m.group(1) or m.group(2)})"
    found = split_id(text)  # before the underscores go: an id may hold one
    text = file_title(found[0] if found is not None and found[0] else text)
    if " " not in text and len(re.findall(r"(?<=[^\W\d_])\.(?=\w)", text)) >= 2 \
            or len(re.findall(r"(?<=[^\W\d_])\.(?=[A-Z][a-z])", text)) >= 2:  # "01.Example.Course.Basics"
        text = re.sub(r"^(\d+(?:\.\d+)*)\.(?=[^\W\d_])", r"\1. ", text)
        text = re.sub(r"(?<=[^\W_])\.(?=[^\W\d_])|(?<=[^\W\d_])\.(?=\d)", " ", text)
    out = strip_tail(text)
    return (out if _LEAD_NUMBER.sub("", out) else text), counter


_ORDER_NUMBER = re.compile(r"^\s*(?:0\d*(?:\.\d+)*(?:(?<=\d\d)[A-Za-z])?[\s._:)–—-]+"  # "01 - ", "01.05A "
                           r"|\d{1,3}(?:\.\d+)*\s*[-–—._:)]+\s+|\d+(?:\.\d+)+\s+)+(?=\S)")


def without_order_number(title: str) -> str:
    """A title without the number that orders it ("01 Intro", "3. Setup", "1.2 Tools"); a number that belongs to the
    title stays ("100 days of code", "3D modelling"). A title that is only a number gives ""."""
    return "" if re.fullmatch(r"[\d\s._:)–—-]*", title) else _ORDER_NUMBER.sub("", title)


def _numbered(text: str) -> bool:
    """A shared part that orders the lessons ("Part 2", "Day 1", "3"): never taken off."""
    m = _WORD_NUMBER.match(fold(text))
    return bool(re.fullmatch(r"[\d\s.]+", text)) or bool(m and m.group(1) in words().chapter_words)


def _drop_shared(titles: list[str], group: Sequence[int]) -> None:
    """Takes a last or first part ("... - Example Academy", "Example Course: ...") that most titles of the group share
    off those titles; in place."""
    least = max(SHARED_LEAST, SHARED_PART * len(group))
    if len(group) < SHARED_LEAST:
        return

    def last(text: str) -> tuple[str, str] | None:
        cut = None
        for cut in _LAST_SEP.finditer(text):
            pass
        return (text[:cut.start()], text[cut.end():]) if cut and _LEAD_NUMBER.sub("", text[:cut.start()]) else None

    def first(text: str) -> tuple[str, str] | None:
        m = _LEAD_NUMBER.match(text)
        number = m.group(0) if m else ""
        cut = _FIRST_SEP.search(text, len(number))
        return (number + text[cut.end():], text[len(number):cut.start()]) if cut and text[cut.end():].strip() else None

    for split in (last, first):
        for _ in range(3):
            cuts = {i: c for i in group if (c := split(titles[i])) is not None and not _numbered(c[1])}
            shared, count = Counter(c[1].casefold() for c in cuts.values()).most_common(1)[0] if cuts else ("", 0)
            if count < least:
                break
            for i, (rest, part) in cuts.items():
                if part.casefold() == shared:
                    titles[i] = strip_tail(rest.rstrip())


def _drop_length(title: str, seconds: float) -> str:
    """"Topic (12 34)" without the length a site writes into the name, when it is this file's length."""
    m = _LENGTH.search(title)
    if m is None or not seconds:
        return title
    told = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return title[:m.start()].rstrip() or title if abs(told - seconds) <= 3 else title


def lesson_titles(lessons: Sequence[tuple[int, str, float]]) -> list[str]:
    """The titles of a course's lessons ((chapter, path in the course, seconds) each)."""
    paths = [PurePosixPath(rel) for _ch, rel, _s in lessons]
    raw = [file_title(p.stem) or p.name for p in paths]
    based = [_base_title(p.stem) for p in paths]
    titles = [title or p.name for (title, _counter), p in zip(based, paths)]
    chapters: dict[int, list[int]] = defaultdict(list)
    for i, (chapter, _rel, _s) in enumerate(lessons):
        chapters[chapter].append(i)
    _drop_shared(titles, range(len(titles)))
    if len(chapters) > 1:
        for group in chapters.values():
            _drop_shared(titles, group)
    titles = [_drop_length(t, lessons[i][2]) + based[i][1] for i, t in enumerate(titles)]
    for group in chapters.values():
        times = Counter(titles[i].casefold() for i in group)
        for i in group:
            if times[titles[i].casefold()] > 1:  # the whole name tells them apart, or the folder each lies in
                folder = file_title(paths[i].parent.name)
                titles[i] = folder if _GENERIC.fullmatch(raw[i]) and folder else raw[i]
    return titles
