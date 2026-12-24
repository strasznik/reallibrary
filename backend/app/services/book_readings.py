"""A book's file name and its metadata read together: which side of "A - B" is the author, what is a cycle, what is junk.

A file name alone is often a riddle: "Quiet Rooms - Mara Ellwood" and "Mara Ellwood - Quiet Rooms" have the same shape.
``read_text`` reads each outer part as people (``person_names.people_in``) and lets evidence decide (``Seen``): the
metadata names one of the sides, the folder does, the library knows the author; else the words themselves (a listed given
name, an initial, "Family, Given"). When only the shape speaks, the first side that can be a person is taken and the
reading is marked ``unsure``: a later, better source may replace it (``library.unsure_fields``). A name that never reads
as people stays a title.

``read_book_names`` joins that with the metadata, field by field as before (metadata over file name over folders), after
the metadata lost what is no name: a program's default title, a path, a computer account, a placeholder. Text only: no
database, no file."""

from __future__ import annotations

import re
from collections.abc import Container
from dataclasses import dataclass, field
from itertools import islice
from typing import TYPE_CHECKING

from . import person_names
from .authors import author_key, name_words

if TYPE_CHECKING:
    from .books import BookInfo

# how much a side of "A - B" must have for its reading as people to be more than a guess (``_score``)
SURE = 3
SAME_PERSON, SAME_FOLDER, SAME_TITLE = 8, 6, 6
_SEPARATORS = (" - ", " – ", " — ")
_YEAR = re.compile(r"(?:1[5-9]|20)\d\d")
_FOLDER_ID = re.compile(r"\s*\(\d+\)$")  # "Quiet Rooms (12)": the number a library manager adds to its folders
# a name a program made of another file: a path, an address, a working file of a layout or office program
_WORKING_TITLE = re.compile(r"(?:https?://|www\.|[a-z]:\\|microsoft (?:word|powerpoint) - ).*|[\w-]+\.(?:com|net|org|pl|ru)|"
                            r".*\.(?:qxd|qxp|indd|indb|p65|pmd|cdr|docx?|rtf|odt|pdf|tex|dvi|fm|ps|eps|pptx?|xlsx?|html?)"
                            r"(?:\W.*)?|.*\s[-–|]\s*(?:www\.\S+|\w+-[\w-]+\.(?:com|net|org|info|pl|ru))", re.I | re.S)


@dataclass(frozen=True)
class Seen:
    """What is known about a book besides its file name: the metadata's ``authors``, ``titles`` it has elsewhere (the
    metadata, its folder), the ``folder`` above it, and the ``authors.author_key`` of the library's authors."""

    authors: tuple[str, ...] = ()
    titles: tuple[str, ...] = ()
    folder: str | None = None
    known: Container[str] = frozenset()

    def __contains__(self, key: str) -> bool:
        """``key`` (``authors.author_key``) is an author the metadata or the library names."""
        return bool(key) and (key in self.known or key in {author_key(a) for a in self.authors})


@dataclass
class Reading:
    """A book's names from every source: ``unsure`` = the fields only a guess gave ("creators", "title")."""

    title: str
    authors: list[str]
    series: str | None
    number: str | None
    named: dict
    unsure: set[str] = field(default_factory=set)


# --- one text ----------------------------------------------------------------------------------------------------------

def _score(side: str, people: list[str], other: str, seen: Seen) -> int:
    """How much says that ``side`` is the author and ``other`` the title; below 0: the other way round."""
    from .books import fold_words

    keys = {author_key(p) for p in people}
    score = 0
    if keys & {author_key(a) for a in seen.authors}:
        score += SAME_PERSON
    if any(k in seen.known for k in keys if k):
        score += SAME_PERSON if " " in next(iter(keys)) else 2  # one word ("Homer") may be anything
    if seen.folder and author_key(seen.folder) in keys:
        score += SAME_FOLDER
    mine, others = fold_words(side), fold_words(other)
    for title in seen.titles:
        text = f"{fold_words(title)} "
        if not text.strip() or (mine in text and others in text):
            continue
        if text.startswith(f"{mine} ") or f"{mine} ".startswith(text):
            score -= SAME_TITLE
        if text.startswith(f"{others} ") or f"{others} ".startswith(text):
            score += SAME_TITLE
    words = [w for p in people for w in p.split()]
    if "," in side and len(people) == 1:
        score += SURE
    if any(person_names.is_initial(w) for w in words):
        score += SURE
    if any(person_names.is_given(p.split()[0]) or person_names.is_given(p.split()[-1]) for p in people):
        score += SURE
    if len(people) > 1:
        score += 1
    if side.isupper() and not other.isupper():
        score += 2
    return score


def _people(side: str, seen: Seen) -> list[str] | None:
    """The people a side names; one word ("Homer") only when the metadata or the library names that author."""
    people = person_names.people_in(side)
    if people is None and " " not in side and side[:1].isalpha():
        return [side] if author_key(side) in seen else None
    return people


def _author_side(parts: list[str], sep: str, seen: Seen, dotted: bool) -> tuple[list[str], list[str], bool]:
    """(people, the parts that are left, unsure) of a name's parts; no people: ([], every part, False). The side with more
    evidence is the author, the first one when both have the same; the last of three and more parts needs some."""
    for at in (-1, 0):
        rest = parts[:-1] if at else parts[1:]
        if person_names.placeholder(parts[at]):
            return [], rest, False
        if person_names.collective(parts[at]):
            return [parts[at]], rest, False
    first, last = _people(parts[0], seen), _people(parts[-1], seen)
    a = _score(parts[0], first, sep.join(parts[1:]), seen) if first else -SAME_TITLE
    b = _score(parts[-1], last, sep.join(parts[:-1]), seen) if last else -SAME_TITLE
    # "Verrill.Brandt.-.Title": dots may join two family names: only a clear name counts there
    least = SURE if dotted else 0
    if first and a >= max(b, least):
        return first, parts[1:], a < SURE or (b >= SURE and a < SAME_TITLE)
    if last and b >= least and (first or b > 0 or len(parts) == 2 or part_cycle(parts[0])):
        return last, parts[:-1], b < SURE or (a >= SURE and b < SAME_TITLE)
    return [], parts, False


def part_cycle(part: str) -> tuple[str, str, bool] | None:
    """(cycle, number, clear) of a part that ends with a volume ("Valdor 02", "Valdor tom 2", "[Valdor 2]", "Valdor #2");
    ``clear``: a volume word, brackets or a leading zero say it, not a bare number ("Windows 10"). None: no volume, or
    nothing before it that names a cycle ("Part 02")."""
    from .book_titles import distinctive_cycle
    from .books import PART_CYCLE, _index, roman_or_int

    text = part.strip()[:255]
    bracketed = text[:1] in "[(" and text[-1:] in "])"
    text = text.strip("[]() ") if bracketed else text
    m = PART_CYCLE.search(text)
    if m is None or (series := text[:m.start()].strip(" -–,.:#[(")) == "" or not distinctive_cycle(series):
        return None
    number = re.sub(r"\s", "", m.group("n")).replace("–", "-").replace(",", ".")
    marked = m.group("mark") or m.group("hash") or (m.group("soft") and m.group("sep").strip())
    if not number[0].isdecimal():
        if not (marked or m.group("soft")) or roman_or_int(number) is None:
            return None  # "World War II"
        number = str(roman_or_int(number))
    return series, _index(number), bool(bracketed or marked or re.match(r"0\d", number))


def _cut_cycle(parts: list[str], author_first: bool) -> tuple[list[str], dict]:
    """The cycle of a name without its author -> (the parts left, {"series", "number", "volume", "bare"}): "Valdor 02 -
    Title"; a bare number only where the author stands before it ("Author - Valdor 2 - Title", not "Windows 10 - Guide -
    Author"); "02 - Title" gives the volume alone."""
    if len(parts) < 2:
        m = re.match(r"^\[(?P<cycle>[^\]]+)\]\s*(?P<title>\w.*)$", parts[0]) if parts else None
        if m and (cycle := part_cycle(f"[{m.group('cycle')}]")):
            return [m.group("title")], {"series": cycle[0], "number": cycle[1]}
        return parts, {}
    if (cycle := part_cycle(parts[0])) and (cycle[2] or author_first):
        return parts[1:], {"series": cycle[0], "number": cycle[1], "bare": not cycle[2]}
    if len(parts) > 2 and (cycle := part_cycle(parts[1])) and cycle[2]:
        return parts[2:], {"series": cycle[0], "number": cycle[1]}
    if re.fullmatch(r"0\d{1,2}", parts[0]):
        return parts[1:], {"volume": str(int(parts[0]))}
    return parts, {}


def read_text(text: str, seen: Seen | None = None, *, tagged: bool = False, dotted: bool = False) -> dict:
    """{"authors", "title", "series", "number", "volume", "bare", "unsure"} of a file name without its type, tags, ISBN and
    year. ``tagged``: it carried the tag of a site that writes "Title (Author)" and "Title by Author"; ``dotted``: dots
    stood for its spaces. ``volume``: a volume number whose cycle the name does not say; ``bare``: only a bare number makes
    ``series`` a cycle ("Author - Valdor 2 - Title")."""
    seen = seen or Seen()
    out = {"authors": [], "title": text, "series": None, "number": None, "volume": None, "bare": False, "unsure": False}
    if found := _title_then_author(text, seen, tagged):
        out["title"], out["authors"] = found
        return out
    sep = next((s for s in _SEPARATORS if s in text), None)
    parts = [p.strip() for p in text.split(sep) if p.strip()] if sep else [text]
    if len(parts) > 2:  # "Ellwood et al. - 2019 - Title"
        parts = [parts[0], *(p for p in parts[1:-1] if not _YEAR.fullmatch(p)), parts[-1]]
    author_first = False
    if len(parts) > 1:
        whole = parts
        out["authors"], parts, out["unsure"] = _author_side(parts, sep, seen, dotted)
        author_first = bool(out["authors"]) and parts[-1:] == whole[-1:]
    parts, cycle = _cut_cycle(parts, author_first)
    out.update(cycle)
    out["title"] = (sep or " ").join(parts)
    return out


def _title_then_author(text: str, seen: Seen, tagged: bool) -> tuple[str, list[str]] | None:
    """"Title (Author)" and "Title by Author": with a site's tag, or when the people are ones somebody knows."""
    if m := re.match(r"^(?P<title>.*\S)\s*\((?P<people>[^()]+)\)$", text):
        people = person_names.people_in(m.group("people"))
        if people and (tagged or _score(m.group("people"), people, m.group("title"), seen) >= SAME_PERSON):
            return m.group("title"), people
    if any(s in text for s in _SEPARATORS):
        return None
    if m := re.match(r"^(?P<title>.*?\S)\s+(?:by|von|par|por|autor:?)\s+(?P<people>\S.*)$", text):
        people = person_names.people_in(m.group("people"))
        if people and (tagged or all(person_names.is_given(p.split()[0]) or person_names.is_initial(p.split()[0])
                                     for p in people)):
            return m.group("title"), people
    return None


# --- the metadata ------------------------------------------------------------------------------------------------------

def junk_title(title: str | None, stem: str) -> bool:
    """A metadata title that names no book: a program's default ("Untitled", "Full page photo"), a path, an address, a
    working file ("Chapter 1.indd"), a number the file name does not have; or one word that shares nothing with a file name
    of several words."""
    from .books import fold_words, read_slug
    from .data_lists import merged_set

    text = " ".join((title or "").split())
    if not text:
        return False
    if re.sub(r"[\W_]*\d*[\W_]*$", "", text).casefold() in merged_set("junk_titles") or _WORKING_TITLE.fullmatch(text):
        return True
    words, name = fold_words(text).split(), fold_words(stem)
    if words and all(w.isdigit() for w in words):
        return f" {' '.join(words)} " not in f" {name} "
    if len(words) != 1 or not re.search(r"[a-z]", words[0]) or len(words[0]) < 3 or read_slug(stem):
        return False
    named = [w for w in name.split() if len(w) > 2 and not w.isdigit()]
    return len(named) >= 2 and words[0][:5] not in name.replace(" ", "")


def real_part(title: str | None, stem: str) -> str | None:
    """The title in the name of a working file ("Quiet Rooms.indd" -> "Quiet Rooms") when the file name has its words."""
    from .books import fold_words

    m = re.fullmatch(r"(?P<title>[^\\/]*[^\W\d_]{2}[^\\/]*)\.[a-z]{2,5}", " ".join((title or "").split()), re.I)
    words = fold_words(m.group("title")) if m else ""
    return m.group("title").strip() if " " in words and f" {words} " in f" {fold_words(stem)} " else None


def _name_words(text: str) -> list[str]:
    """``authors.name_words`` with hyphens as spaces, as a file name writes a name."""
    return name_words(re.sub(r"[-–—]", " ", text))


def real_authors(info: BookInfo, stem: str) -> list[str]:
    """The metadata's authors without what names nobody. A PDF's single word is mostly the login of who made it: it counts
    only when the file name has it too and it is not all lower case ("mstone", "Jan")."""
    authors = [a for a in info.authors if not person_names.no_person(a)]
    if info.source == "pdf" and len(authors) == 1 and re.fullmatch(r"[A-Za-zÀ-ɏ0-9.\-]+", word := authors[0].strip(" <>")):
        if word == word.lower() or not set(_name_words(word)) <= set(_name_words(stem)):
            return []
    return authors


def no_names(authors: list[str], people: list[str]) -> bool:
    """Every entry is a piece of text, no person's or group's name ("Quiet Rooms. The Long Way Home") and none of ``people``
    with something more ("Mara \"Moth\" Ellwood")."""
    return bool(authors) and all(len(n.split()) > 2 and not (person_names.one_person(n) or person_names.collective(n))
                                 and not any(set(name_words(p)) <= set(name_words(n)) for p in people) for n in authors)


def cut_known_cycle(title: str, series: str | None, number: str | None) -> str:
    """"Valdor 02 - Title", "Valdor. Tom 2. Title", "Title (Valdor #2)", "02. Title" -> "Title", when that is the cycle and
    number the book has anyway."""
    from .books import CYCLE_TAIL, _index, fold_words

    if not series or number is None or not (key := fold_words(series)):
        return title
    wanted = _index(number)
    for m in islice(re.finditer(r"\s+[-–—]\s+|[.:]\s+(?:-\s+)?", title), 6):
        cycle, rest = part_cycle(title[:m.start()]), title[m.end():].strip()
        if cycle and cycle[1] == wanted and fold_words(cycle[0]) == key and re.search(r"[^\W\d_]{2}", rest):
            return rest
    if (m := re.match(r"0?(\d{1,3})\s*[.)-]\s+(?=[^\W\d_]{2})", title)) and _index(m.group(1)) == wanted:
        return title[m.end():].strip()
    m = CYCLE_TAIL.match(title)
    if m and fold_words(m.group("series")) == key and _index(m.group("number")) == wanted:
        return m.group("title").strip(" -")
    return title


def cut_author(title: str, authors: list[str]) -> str:
    """"Quiet Rooms - Mara Ellwood", "Mara Ellwood - Quiet Rooms" -> "Quiet Rooms" for a book of hers; only a name with a
    listed given name or initials ("Quiet Rooms" stored as an author by mistake cuts nothing)."""
    from .books import people

    keys = {author_key(a) for a in authors} - {""}
    parts = [p.strip() for p in title.split(" - ") if p.strip()]
    for at in (-1, 0):
        if len(parts) > 1 and any(person_names.is_given(w) or person_names.is_initial(w) for w in parts[at].split()) \
                and (named := people(person_names.people_in(parts[at]))) and {author_key(n) for n in named} <= keys:
            del parts[at]
            title = " - ".join(parts)
    return title


def _cut_short(name: str, whole: str) -> bool:
    """"Mara Ellwo" of "Mara Ellwood": the last letters are missing."""
    words, full = name_words(name), name_words(whole)
    return len(words) == len(full) > 1 and words[:-1] == full[:-1] and words[-1] != full[-1] \
        and len(words[-1]) > 3 and full[-1].startswith(words[-1])


def _changed_places(title: str, author: str, stem: str) -> bool:
    """The metadata's title is a person and its author is none, and the file name writes both: the two fields changed
    places when the file was made."""
    text = f" {' '.join(_name_words(stem))} "
    return person_names.one_person(title) and person_names.is_given(title.split()[0], strict=True) \
        and not person_names.one_person(author) and " " in author.strip() \
        and all(f" {' '.join(name_words(t))} " in text for t in (title, author))


# --- both together -----------------------------------------------------------------------------------------------------

def _folder_people(folder: str | None, filed: bool, layered: bool, known: Container[str]) -> tuple[list[str], bool]:
    """(authors, unsure) of the folder a book lies in. ``filed``: a library manager's "Author/Title (12)": the folder is the
    author; ``layered``: "Folder/Folder/file", the usual "Author/Cycle"; a single folder ("New Downloads") counts only
    when it is clearly a person."""
    if not folder or person_names.no_person(folder):
        return [], False
    people = person_names.people_in(folder)
    if people is None:
        return ([folder], False) if filed or person_names.collective(folder) or author_key(folder) in known else ([], False)
    clear = filed or _score(folder, people, "", Seen(known=known)) >= SURE
    return (people, not clear) if clear or layered else ([], False)


def read_book_names(info: BookInfo, stem: str, *, folders: tuple[str | None, str | None] = (None, None),
                    known: Container[str] = frozenset()) -> Reading:
    """Title, authors and cycle of a book from its metadata, its file name and its ``folders`` (author, cycle)."""
    from .books import _index, fold_words, parse_book_filename, people

    title = real_part(info.title, stem) if junk_title(info.title, stem) else info.title
    authors = real_authors(info, stem)
    if title and len(authors) == 1 and _changed_places(title, authors[0], stem):
        title, authors = authors[0], [title]
    above, folder = folders
    inner = _FOLDER_ID.sub("", folder) if folder else None  # the folder's name without a library manager's number
    titles = tuple(t for t in (title, inner) if t)
    written = people(authors)  # "Ellwood, Mara and Tom Verrill": the people of the metadata
    seen = Seen(tuple(written), titles, above, known)
    named = parse_book_filename(stem, seen=seen)
    unsure = set()
    if written and named["authors"] and all(" " not in a.strip() for a in written) \
            and all(" " in a for a in named["authors"]) and not person_names.collective(named["authors"][0]) \
            and (not named.get("unsure") or set(name_words(written[0])) <= set(name_words(named["authors"][0]))):
        authors = []  # "Ellwood" against "Mara Ellwood" of the file name
    if len(written) == 1 and any(_cut_short(written[0], a) for a in named["authors"]):
        authors = []  # "Mara Ellwo" of the metadata
    if named["authors"] and not named.get("unsure") and no_names(written, named["authors"]):
        authors = []  # the title in the author's place, and a clear name in the file name
    # "Author/Quiet Rooms (12)/file" or "Author/Quiet Rooms/file": the folder is the book, no cycle
    same, inside = {fold_words(t) for t in (title, named["title"]) if t} - {""}, fold_words(inner or "")
    of_title = bool(inside) and (inside in same or (inner != folder and any(
        t.startswith(inside) or inside.startswith(t) for t in same)))
    if not authors:
        authors = named["authors"]
        if authors and named.get("unsure"):  # a title that is only the file's name knows no more than the name
            unsure = {"creators", "title"} if title is None or fold_words(title) == fold_words(stem) else {"creators"}
    if not authors:
        authors, guess = _folder_people(above, of_title and inner != folder, folder is not None, known)
        unsure = {"creators"} if guess else set()
    series, number = info.series or named["series"], info.series_index if info.series else named["number"]
    if not series and inner and not of_title and author_key(inner) not in {author_key(a) for a in authors}:
        series, number = inner, named.get("volume")
    title = cut_author(title or named["title"], people(authors))
    for cycle, volume in ((named["series"], named["number"]), (series, number)):
        title = cut_known_cycle(title, cycle, _index(volume))
    return Reading(title, authors, series, number, named, unsure)
