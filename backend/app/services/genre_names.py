"""One genre under two names: spellings that differ only in case, English next to Polish.

Genres (tags of kind "genre") come from many places, each with its own spelling: ComicVine and ComicInfo.xml, the book
AI, book catalogues, the subjects "Tidy tags" moves out of the tags.

* ``spelling``: an automatic source's genre comes in as the library writes it already ("fantasy" -> "Fantasy");
  the user's own edit is taken as typed. "Tidy tags" joins the ones stored before (``universe_cleanup``).
* ``propose``: several names of one genre ("History" and "Historia", "Science Fiction" and "Sci-Fi";
  ``app/data/genre_names.json``) become waiting merge proposals (``TagMergeProposal`` of kind "genre", source
  ``SOURCE``), made by "Tidy tags" and by "Find duplicate tags". The user decides: a merge proposal they rejected or a
  merge they undid is not made again.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, Tag, TagMergeProposal, comic_tags
from .tag_filter import fold
from .tags import tag_key

GENRE = "genre"
SOURCE = "genre-names"  # TagMergeProposal.source of the proposals made here
LANGUAGES = ("en", "pl")
DECIDED = ("pending", "rejected", "undone")  # a proposal in one of these is not made again


# --- the shipped table (shape "genres" of data_lists) ----------------------------------------------------------------

class TableError(ValueError):
    """A problem of the data file (data_lists turns it into DataFileError naming the file)."""


@dataclass(frozen=True)
class Table:
    entries: tuple[dict[str, tuple[str, ...]], ...]  # language -> the names of one genre, the main one first
    index: dict[str, int]  # fold(name) -> the entry


def parse(items) -> Table:
    if not isinstance(items, list) or not items:
        raise TableError("'genres' must be a list of genres ({\"en\": [...], \"pl\": [...]})")
    entries, index = [], {}
    for i, item in enumerate(items):
        if not isinstance(item, dict) or set(item) != set(LANGUAGES) or not all(
                isinstance(names, list) and names and all(isinstance(n, str) and fold(n) for n in names)
                for names in item.values()):
            raise TableError(f"genre {i + 1} needs its names in each language ({', '.join(LANGUAGES)})")
        for name in (n for names in item.values() for n in names):
            if index.setdefault(fold(name), i) != i:
                raise TableError(f"{name!r} is a name of two genres")
        entries.append({lang: tuple(names) for lang, names in item.items()})
    return Table(tuple(entries), index)


def _table() -> Table:
    from .data_lists import shipped

    return shipped("genre_names")


def known(name: str) -> bool:
    """The table knows this genre, in any spelling ("self-help")."""
    return fold(name) in _table().index


# --- names that differ only in case ----------------------------------------------------------------------------------

def best_spelling(rows) -> str:
    """The spelling to keep of names that differ only in case: ``rows``: (name, items carrying it). A name written like
    one ("Fantasy") before an all-lower-case or all-capitals one, then the most used."""
    return max(rows, key=lambda r: (r[0][:1].isupper() and not r[0].isupper(), r[1], r[0]))[0]


def spelling(db: Session, name: str) -> str:
    """The genre of this name as the library writes it, ``name`` itself when no item carries it in another case."""
    key = tag_key(name)
    same = [i for i, n in db.execute(select(Tag.id, Tag.name).where(Tag.kind == GENRE)) if tag_key(n) == key]
    rows = _in_use(db, same) if same else []
    return best_spelling(rows) if rows else name


def _in_use(db: Session, tag_ids: list[int] | None = None) -> list[tuple[str, int]]:
    """(name, items) of every genre an item carries (of ``tag_ids`` only)."""
    query = (select(Tag.name, func.count()).join(comic_tags, comic_tags.c.tag_id == Tag.id)
             .join(Comic, Comic.id == comic_tags.c.comic_id).where(Tag.kind == GENRE, Comic.missing.is_(False))
             .group_by(Tag.id))
    if tag_ids is not None:
        query = query.where(Tag.id.in_(tag_ids))
    return [tuple(r) for r in db.execute(query)]


# --- several names of one genre ---------------------------------------------------------------------------------------

def pairs(db: Session) -> list[tuple[str, list[str]]]:
    """(name to keep, the other names) of every genre of the table the library uses under several names. Kept: the
    most used name in the install's language, else the most used one."""
    from ..install_language import current

    table = _table()
    used: dict[int, dict[str, list[tuple[str, int]]]] = defaultdict(lambda: defaultdict(list))
    for name, n in _in_use(db):
        if (i := table.index.get(fold(name))) is not None:
            used[i][fold(name)].append((name, n))
    out = []
    for i, by_name in sorted(used.items()):
        if len(by_name) < 2:
            continue
        mine = {fold(n) for n in table.entries[i].get(current(), ())}
        order = sorted(by_name, key=lambda k: (k not in mine, -sum(n for _, n in by_name[k]), k))
        names = [best_spelling(by_name[k]) for k in order]
        out.append((names[0], names[1:]))
    return out


def propose(db: Session) -> int:
    """Stores the pairs nobody decided yet as waiting merge proposals; the caller commits. Returns how many."""
    decided = [{fold(p.target), *(fold(n) for n in json.loads(p.members_json))} for p in db.scalars(
        select(TagMergeProposal).where(TagMergeProposal.kind == GENRE, TagMergeProposal.status.in_(DECIDED)))]
    made = 0
    for target, members in pairs(db):
        members = [m for m in members if not any({fold(target), fold(m)} <= names for names in decided)]
        if members:
            db.add(TagMergeProposal(kind=GENRE, target=target, members_json=json.dumps(members, ensure_ascii=False),
                                    source=SOURCE))
            made += 1
    db.flush()
    return made
