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
from collections.abc import Callable

from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from ..models import Comic, Library, Series
from .library import hidden_library_ids

# letters NFKD does not take apart
_FOLD = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i"})
_SPLIT = re.compile(r"[\s.,;:_/\-\u2010-\u2015\u2212]+")  # a hyphen or a dash is a space: "Jean-Claude" = "Jean Claude"
_APOSTROPHES = str.maketrans(dict.fromkeys("’‘ʼʹ`´′", "'"))
CV_ID = re.compile(r"\[\d+\]\s*$")  # the ComicVine id other tools write behind a name in ComicInfo.xml
# apostrophes, and the backslashes JSON puts in front of a quotation mark
_LEFT_OUT = dict.fromkeys(map(ord, "'`\\"))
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


class _Letters(dict):
    """{code of a character: what ``_fold`` leaves of it}, filled as the characters come up."""

    def __missing__(self, code: int) -> str:
        text = unicodedata.normalize("NFKD", chr(code).translate(_APOSTROPHES).casefold().translate(_FOLD))
        self[code] = "".join(ch for ch in text if not unicodedata.combining(ch)).translate(_LEFT_OUT)
        return self[code]


_letters = _Letters()


def _plain(text: str) -> str:
    """A whole ``creators_json`` folded the way ``_fold`` folds a word: a folded word of a name in it stands in it."""
    if not text.isascii():
        return text.translate(_letters)
    return text.lower().replace("'", "").replace("`", "").replace("\\", "")


def holding(words: list[str]) -> Callable[[str | None], bool]:
    """A test for a stored ``creators_json``: every one of these words (``name_words``) stands somewhere in it, in any
    spelling. It lets texts pass that only look so, never the other way: the name decides then."""
    wanted = [w.translate(_LEFT_OUT) for w in words]

    def test(text: str | None) -> bool:
        line = _plain(text or "")
        return all(w in line for w in wanted)
    return test


def _listing(db: Session, words: list[str], *where) -> list[tuple[int, str]]:
    """(id, ``creators_json``) of the listed items whose creators hold every word (``holding``), by id. Every search reads
    the names of the whole library anew, from the index ``ix_comics_people`` alone, and folds them here: an SQL pattern
    that knows every spelling of every letter takes several times as long, and nothing kept can be out of date."""
    if not words:
        return []
    rows = db.execute(select(Comic.id, Comic.creators_json).where(
        Comic.creators_json != literal_column("'{}'"), Comic.missing.is_(False), Comic.book_id.is_(None), *where)
        .execution_options(yield_per=5000))
    holds = holding(words)
    return sorted((comic_id, text) for comic_id, text in rows if holds(text))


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
    """Listed items with a matching person in one of ``roles``."""
    out = []
    same: dict[str, bool] = {}  # each name is compared once, however many items list it
    for cid, cj in _listing(db, name_words(query)):
        try:
            creators = json.loads(cj or "{}")
        except ValueError:
            continue
        if not isinstance(creators, dict):
            continue
        names = {n for role in roles for n in (creators.get(role) or []) if isinstance(n, str)}
        same.update((n, person_matches(query, n)) for n in names if n not in same)
        if any(same[n] for n in names):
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
    found = {}
    for cid, cj in _listing(db, key.split(), Comic.library_id.not_in(hidden_library_ids())):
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
    counts: Counter = Counter()
    spellings: dict[str, Counter] = defaultdict(Counter)
    keys: dict[str, str | None] = {}  # of each name once, however many items list it; None: not what was typed
    for _cid, cj in _listing(db, words, Comic.library_id.not_in(hidden_library_ids())):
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
                if n not in keys:
                    folded = " ".join(name_words(n))
                    keys[n] = author_key(n) if all(w in folded for w in words) else None
                if (key := keys[n]) is not None:
                    spellings[key][n.strip()] += 1
                    if key not in seen:
                        seen.add(key)
                        counts[key] += 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return [{"name": spellings[k].most_common(1)[0][0], "count": n} for k, n in top]
