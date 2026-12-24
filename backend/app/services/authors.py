"""Authors across the libraries (0.35): who made what, for the author page ("other works in the library").

Creators live per comic in ``Comic.creators_json`` ({role: [names]}). A person is matched by ``author_key``: the
words of the name folded (case, diacritics, dots, commas, hyphens, apostrophes) and sorted, so "Adam Zorn", "Zorn Adam",
"DRAGAN, Andrzej" and "Andrzej Dragán" are one person, and so are "Brian K. Vaughan" and "Brian Vaughan" across comics,
manga and books (books may write the surname first, ``person_names.given_first``). ``one_each``: the people of one role
as they are stored. Database only, no file access."""

import json
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Comic, Library, Series
from .library import hidden_library_ids

# letters NFKD does not take apart
_FOLD = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i"})
_SPLIT = re.compile(r"[\s.,;:_/\-\u2010-\u2015\u2212]+")  # a hyphen or a dash is a space: "Jean-Claude" = "Jean Claude"
_APOSTROPHES = str.maketrans(dict.fromkeys("’‘ʼʹ`´′", "'"))
CV_ID = re.compile(r"\[\d+\]\s*$")  # the ComicVine id other tools write behind a name in ComicInfo.xml
SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})  # "John Romita Jr.": no surname
_GLUED = re.compile(r"[^\W\d_]{2,3}")
# two or three letters without a vowel that are a word also when written in capitals: titles and family names
_NO_INITIALS = SUFFIXES | {"dr", "mr", "mrs", "ms", "st", "ng", "srb", "vlk"}
# the order roles are listed in (the editor's own list); unknown roles come last
ROLE_ORDER = ("author", "writer", "penciller", "artist", "inker", "colorist", "letterer", "cover", "editor")


def _fold(word: str) -> str:
    word = unicodedata.normalize("NFKD", word.casefold().translate(_FOLD))
    return "".join(ch for ch in word if not unicodedata.combining(ch)).strip("'\"()[]-").replace("'", "")


def glued_initials(parts: list[str]) -> set[str]:
    """The words of a name that are initials written together: two or three capitals without a vowel next to a word in
    small letters ("JRR Tolkien", "CJ Zorn"), but no title or family name ("Ng", "Dr") and nothing in a name written all
    in capitals."""
    if any(len(p) > 3 and p.isupper() for p in parts) or not any(len(p) > 2 and not p.isupper() for p in parts):
        return set()
    return {p for p in parts if p.isupper() and _GLUED.fullmatch(p)
            and not set(folded := _fold(p)) & set("aeiouy") and folded not in _NO_INITIALS}


def _pieces(name: str) -> list[str]:
    """The words of a name as written, without the id of ``CV_ID``; initials written together one by one."""
    parts = [p for p in _SPLIT.split(CV_ID.sub("", name or "").translate(_APOSTROPHES)) if p]
    glued = glued_initials(parts)
    return [q for p in parts for q in (p if p in glued else (p,))] if glued else parts


def name_words(name: str) -> list[str]:
    return [w for w in (_fold(p) for p in _pieces(name)) if w]


def one_each(names) -> list[str]:
    """The people of one role: without the ComicVine id ("Ann Example [12345]"), each person (``author_key``) once, in
    the spelling that keeps the most letters with accents ("Ana Ibáñez" over "Ana Ibanez"), else the first one."""
    people: dict[str, str] = {}
    for name in names:
        name = CV_ID.sub("", name).strip()
        key = author_key(name) or name
        if name and (key not in people or _accents(name) > _accents(people[key])):
            people[key] = name
    return list(people.values())


def _accents(name: str) -> int:
    return sum(ch.isalpha() and not ch.isascii() for ch in unicodedata.normalize("NFC", name))


def author_key(name: str) -> str:
    """One key per person: folded words in sorted order ("Zorn, Adam" == "adam zorn"; "O’Zorn" == "O'Zorn"). Single-letter
    initials are dropped when at least two full words (2+ letters) remain: "Brian K. Vaughan"
    == "Brian Vaughan" == "Vaughan, Brian K."; "J.R.R. Tolkien" and "J. Tolkien" keep their initials (a surname
    alone would merge too much), so they stay two people."""
    words = name_words(name)
    full = [w for w in words if len(w) >= 2]
    return " ".join(sorted(full if len(full) >= 2 else words))


def _terms(name: str) -> list[str]:
    """The words of a name for the search in the database: as written, cut at apostrophes too (they are stored in several ways)."""
    return [w for p in _pieces(name) for w in (part.strip("\"()[]-") for part in p.split("'")) if w]


@lru_cache(maxsize=1)
def _letters() -> dict[str, str]:
    """{a folded letter: every letter that is folded to it}, for the alphabets with capitals or accents."""
    out: dict[str, str] = defaultdict(str)
    for ch in map(chr, (*range(0x41, 0x3100), *range(0xFF00, 0xFFF0))):
        if ch.isalpha() and len(folded := _fold(ch)) == 1 and folded != ch:
            out[folded] += ch
    return dict(out)


def _written(word: str):
    """SQL: ``creators_json`` holds the word in any spelling ``_fold`` reads as the same: "zolc" finds "Żółć" (LIKE folds
    ASCII capitals only). It may find more, never less: the name decides in Python. "O'Zorn" is found by "ozorn" too."""
    def one(part: str) -> str:
        if part in ("ae", "oe", "ss"):
            return "*"  # one letter or two
        return f"[{part}{_letters().get(part, '')}]" if part in _letters() or part in "*?[" else part

    parts = [one(p) for p in re.findall("ae|oe|ss|.", unicodedata.normalize("NFC", _fold(word)))]
    return or_(*(Comic.creators_json.op("GLOB")(f"*{parts[0]}{gap}{''.join(parts[1:])}*") for gap in ("", "?")))


def _prefilter(name: str):
    """SQL terms one of which every matching ``creators_json`` hits: the longer words of the name (``_written``)."""
    raw = [w for w in _terms(name) if _fold(w)]
    return [_written(w) for w in dict.fromkeys([w for w in raw if len(w) >= 3] or raw)]


# 0.37: the person filter of /comics (the AI search's "writer=Snyder")
WRITER_ROLES = ("writer", "author")
ARTIST_ROLES = ("artist", "penciller", "inker", "cover", "colorist")


def person_matches(query: str, name: str) -> bool:
    """The same person (``author_key``), or a name holding every word asked for ("Snyder" finds "Scott Snyder",
    "Scott Snyder" finds "Snyder, Scott"; folded like the key: case, diacritics, dots)."""
    if not query or not name:
        return False
    if author_key(query) == author_key(name):
        return True
    words = [w for w in name_words(query) if len(w) >= 2] or name_words(query)
    have = set(name_words(name))
    return bool(words) and all(w in have for w in words)


def comic_ids_by_person(db: Session, query: str, roles: tuple[str, ...]) -> list[int]:
    """Comics listing a matching person in one of ``roles``: an SQL prefilter per word, the match in Python."""
    terms = [_written(w) for w in _terms(query) if _fold(w)]
    if not terms:
        return []
    out = []
    for cid, cj in db.execute(select(Comic.id, Comic.creators_json).where(*terms)).all():
        try:
            creators = json.loads(cj or "{}")
        except ValueError:
            continue
        if not isinstance(creators, dict):
            continue
        if any(isinstance(n, str) and person_matches(query, n)
               for role in roles for n in (creators.get(role) or [])):
            out.append(cid)
    return out

def roles_of(creators_json: str | None, key: str) -> tuple[list[str], list[str]]:
    """The roles one person has on a comic and the spellings used there."""
    try:
        creators = json.loads(creators_json or "{}")
    except ValueError:
        return [], []
    roles, spellings = [], []
    if not isinstance(creators, dict):
        return [], []
    for role, names in creators.items():
        for n in names or []:
            if isinstance(n, str) and author_key(n) == key:
                roles.append(role)
                spellings.append(n.strip())
                break
    return sorted(set(roles), key=role_rank), spellings


def role_rank(role: str) -> tuple[int, str]:
    return (ROLE_ORDER.index(role) if role in ROLE_ORDER else len(ROLE_ORDER), role)


def matching_comics(db: Session, name: str) -> list[tuple[Comic, list[str]]]:
    """Library comics (no Dump, no switched-off library, no missing/trashed file, no book's other format or
    attachment) that list this person in any role, with the roles."""
    key = author_key(name)
    terms = _prefilter(name)
    if not key or not terms:
        return []
    rows = db.execute(
        select(Comic.id, Comic.creators_json).where(
            Comic.missing.is_(False), Comic.book_id.is_(None),
            Comic.library_id.not_in(hidden_library_ids()), or_(*terms))
    ).all()
    found = {}
    for cid, cj in rows:
        roles, _ = roles_of(cj, key)
        if roles:
            found[cid] = roles
    if not found:
        return []
    comics = db.scalars(select(Comic).where(Comic.id.in_(list(found)))).all()
    return [(c, found[c.id]) for c in comics]


def display_name(name: str, comics: list[Comic]) -> str:
    """The spelling most comics use (ties: the one clicked)."""
    key = author_key(name)
    spellings = Counter()
    for c in comics:
        spellings.update(roles_of(c.creators_json, key)[1])
    if not spellings:
        return name.strip()
    best = max(spellings.values())
    if spellings.get(name.strip()) == best:
        return name.strip()
    return next(n for n, k in spellings.most_common() if k == best)


def series_totals(db: Session, series_ids: list[int]) -> dict[int, int]:
    """How many visible items each series holds (the "3 of 12" on a series card)."""
    if not series_ids:
        return {}
    return dict(db.execute(
        select(Comic.series_id, func.count(Comic.id)).where(
            Comic.series_id.in_(series_ids), Comic.missing.is_(False), Comic.book_id.is_(None))
        .group_by(Comic.series_id)
    ).all())


def libraries_in_order(db: Session, ids: set[int]) -> list[Library]:
    if not ids:
        return []
    return list(db.scalars(select(Library).where(Library.id.in_(ids)).order_by(Library.sort_order, Library.id)))


def series_by_id(db: Session, ids: set[int]) -> dict[int, Series]:
    if not ids:
        return {}
    return {s.id: s for s in db.scalars(select(Series).where(Series.id.in_(ids)))}


def group_by_series(pairs: list[tuple[Comic, list[str]]]) -> dict[tuple[int, int | None], list[tuple[Comic, list[str]]]]:
    """(library id, series id) -> the person's comics there; a comic without a series is a group of its own
    (series id None is keyed by the negative comic id)."""
    groups: dict = defaultdict(list)
    for c, roles in pairs:
        groups[(c.library_id, c.series_id if c.series_id is not None else -c.id)].append((c, roles))
    return groups


def search(db: Session, q: str, limit: int = 12) -> list[dict]:
    """People whose name holds every word of ``q`` (folded, any order): [{name, count}], most items first. For the
    search results ("Authors"), so a name typed in the search box leads to the author page."""
    words = name_words(q)
    terms = _prefilter(q)
    if not words or not terms:
        return []
    rows = db.scalars(
        select(Comic.creators_json).where(
            Comic.missing.is_(False), Comic.book_id.is_(None),
            Comic.library_id.not_in(hidden_library_ids()), or_(*terms))
    )
    counts: Counter = Counter()
    spellings: dict[str, Counter] = defaultdict(Counter)
    for cj in rows:
        try:
            creators = json.loads(cj or "{}")
        except ValueError:
            continue
        if not isinstance(creators, dict):
            continue
        seen = set()
        for names in creators.values():
            for n in names or []:
                if not isinstance(n, str) or not n.strip():
                    continue
                folded = " ".join(name_words(n))
                if all(w in folded for w in words):
                    key = author_key(n)
                    spellings[key][n.strip()] += 1
                    if key not in seen:
                        seen.add(key)
                        counts[key] += 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return [{"name": spellings[k].most_common(1)[0][0], "count": n} for k, n in top]
