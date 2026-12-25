"""Applying metadata to comics, grouping them into series, tags, publishers."""

import json
import re
import logging
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import (
    COLLECTED_FORMATS,
    FMT_BOOK,
    FMT_MANGA,
    FMT_TPB,
    KIND_ARTBOOK,
    KIND_BOOK,
    KIND_COMIC,
    KIND_MANGA,
    VOLUME_FORMATS,
    Comic,
    Library,
    Publisher,
    Series,
    Tag,
    comic_tags,
)
from . import series_rules, sidecar
from .collected import parse_collected, ranges_to_json
from .comicvine import CvMetadata
from .fan_made import fan_made
from .filename_parser import clean_cv_series, number_value, real_number, real_volume, series_key
from .volume_words import repeats_number

log = logging.getLogger(__name__)

# Fields a user can correct by hand; once edited they are "locked".
LOCKABLE = {
    "series_name", "number", "volume", "year", "month", "title", "publisher_name",
    "format", "summary", "reading_direction", "cover_page", "tags", "collected", "language",
}


def locked_fields(comic: Comic) -> set[str]:
    return set(json.loads(comic.locked_fields_json or "[]"))


def lock(comic: Comic, *fields: str) -> None:
    current = locked_fields(comic) | set(fields)
    comic.locked_fields_json = json.dumps(sorted(current))
    settle(comic, *fields)


def unsure_fields(comic: Comic) -> set[str]:
    """A book's names ("title", "creators") that only a guess of its file name gave (``book_readings``): a source that
    knows more may replace them, also when they are not empty. Never a locked one."""
    marked = getattr(comic, "unsure_fields_json", None)
    return set(json.loads(marked)) - locked_fields(comic) if marked else set()


def mark_unsure(comic: Comic, fields: set[str]) -> None:
    """These names, and no others, are guesses."""
    comic.unsure_fields_json = json.dumps(sorted(fields)) if fields else None


def settle(comic: Comic, *fields: str) -> None:
    """The user or a better source wrote or confirmed these: no guess any more."""
    marked = getattr(comic, "unsure_fields_json", None)
    if marked and set(json.loads(marked)) & set(fields):
        mark_unsure(comic, set(json.loads(marked)) - set(fields))


def note_rename(comic: Comic, old_name: str, new_name: str) -> None:
    """The app gave the file a new name (template, "(2)" suffix): remember the name it arrived
    with, once, so the rename is never for good (see organizer.restore_original_name)."""
    if new_name != old_name and not comic.original_name:
        comic.original_name = old_name


def set_if_unlocked(comic: Comic, field: str, value, *, only_if_empty: bool = False) -> None:
    if field in locked_fields(comic):
        return
    if only_if_empty and getattr(comic, field) not in (None, "", []):
        return
    if value is None or value == "":
        return
    setattr(comic, field, value)
    if field == "number":
        comic.number_value = number_value(str(value))


def settle_collected(comic: Comic, library: Library | None) -> None:
    """After a change of format or library: a collected edition of a comic waits for the job that reads which issues
    it holds; a single issue does not. Manga volumes hold chapters and artbooks hold nothing to look up: they never
    wait and never count as failed. A list that was found or typed by hand stays."""
    status = comic.collected_status
    if library is not None and library.kind in (KIND_MANGA, KIND_ARTBOOK):
        comic.collected_status = "na" if status in ("pending", "failed") else status
    elif comic.format in COLLECTED_FORMATS:
        comic.collected_status = "pending" if status == "na" else status
    elif status == "pending":
        comic.collected_status = "na"


def hold_writes(db: Session) -> None:
    """Takes the database's write lock without writing: nobody else adds a row between a look made after it and the
    insert that follows. Two saves (requests, the lanes of the jobs) that bring the same new name at one moment: the
    second waits here and finds the row of the first."""
    db.connection().exec_driver_sql("DELETE FROM tags WHERE 0")


def _publisher(db: Session, name: str) -> Publisher | None:
    pub = db.scalar(select(Publisher).where(Publisher.name == name))
    if pub is None:
        # fold case/punctuation variants ("DC Comics" vs "DC comics")
        key = series_key(name)
        pub = next((p for p in db.scalars(select(Publisher)) if series_key(p.name) == key), None)
    return pub


def get_or_create_publisher(db: Session, name: str | None) -> Publisher | None:
    if not name:
        return None
    pub = _publisher(db, name)
    if pub is None:
        hold_writes(db)
        pub = _publisher(db, name)
    if pub is None:
        pub = Publisher(name=name)
        db.add(pub)
        db.flush()
    return pub


def fill_series_publisher(db: Session, comic: Comic, series: Series | None = None) -> None:
    """A series without a publisher takes the one its comic has. Called wherever a comic's publisher is written after it
    joined its series (AI, ISBN catalogues, a file's name), else the series stays out of the publisher filter; a
    publisher the series has is never replaced."""
    series = series or comic.series
    if series is not None and series.publisher_id is None and comic.publisher_name:
        pub = get_or_create_publisher(db, comic.publisher_name)
        series.publisher_id = pub.id if pub else None


_CV_ID_SUFFIX = re.compile(r"\[(\d+)\]$")


def split_cv_id(name: str) -> tuple[str, int | None]:
    """"Wolverine [1440]" (ComicVine id written into ComicInfo.xml by other tools) -> ("Wolverine", 1440)."""
    name = name.strip()
    m = _CV_ID_SUFFIX.search(name)
    base = name[:m.start()].strip() if m else ""
    return (base, int(m.group(1))) if base else (name, None)


def get_or_create_tag(db: Session, kind: str, name: str, cv_id: int | None = None, *, raw: bool = False) -> Tag:
    """The tag of this kind and name, made when missing. 0.69: a story arc's quoted series prefix goes
    (``tags.clean_tag_name``) unless ``raw`` (an undo puts back the name exactly as it was), and unless the clean name
    is another ComicVine arc already (both ids known, different): then the prefix is what keeps the two apart."""
    from .tags import clean_tag_name

    name, embedded = split_cv_id(name)
    cv_id = cv_id or embedded
    name = name[:255]
    if not raw and (clean := clean_tag_name(kind, name)[:255]) != name:
        other = db.scalar(select(Tag).where(Tag.kind == kind, Tag.name == clean))
        if other is None or not (other.cv_id and cv_id and other.cv_id != cv_id):
            name = clean
    named = select(Tag).where(Tag.kind == kind, Tag.name == name)
    tag = db.scalar(named)
    if tag is None:
        hold_writes(db)
        tag = db.scalar(named)
    if tag is None:
        tag = Tag(kind=kind, name=name, cv_id=cv_id)
        db.add(tag)
        db.flush()
    elif cv_id and not tag.cv_id:
        tag.cv_id = cv_id
    return tag


def set_tags(db: Session, comic: Comic, tags: dict[str, list[str]], *, replace: bool = False,
             ids: dict[str, dict[str, int]] | None = None, manual: bool = False,
             applied: list | None = None, curated: bool = False, auto_keys: set[str] | None = None,
             recorded: bool = False) -> None:
    """Adds tags from a source (ComicInfo.xml, sidecar, ComicVine). Tags an admin deleted from the library
    (`ignored_tags`) are skipped unless `manual` (the user's own edit). A name merged into another tag comes in as
    the kept tag on every path, the user's own edit too (0.38; ``applied`` collects {"from", "to"} for the UI).

    1.3: tags are universes (services/universe_tags.py). From an automatic source a tag (kind "tag", e.g. a
    ComicInfo.xml <Tags> entry) comes in only as the universes it names ("amazing-spider-man" -> "Spider-Man") or as a
    name the library already uses as a tag written by hand (not a slug, not all lower case); anything else is left
    out (the file keeps it). ``curated``: the app's own record of the tags (a sidecar), taken as it is. The other
    kinds (characters, teams, ...) are details and come in as before.

    Who added a tag (``comic_tags.source``, services/tag_links.py): ``manual`` stamps every tag of the list as the
    user's (also one an automatic source added before); from an automatic source a new tag is automatic and counts
    towards the limit; ``curated``: a new tag is automatic when its ``tag_key`` is in ``auto_keys``, else the user's,
    and with ``recorded`` (the sidecar says who added each tag) a listed tag the item carries already as automatic
    (e.g. from ComicInfo.xml, read first) becomes the user's when the record says so. A tag the item carries already
    otherwise keeps its source on the automatic and curated paths."""
    from . import tag_links
    from .tag_merge import aliases_by_kind
    from .tags import clean_tag_name, ignored_keys, is_ignored, tag_key

    if "tags" in locked_fields(comic):
        return
    ignored = set() if manual or not any(tags.values()) else ignored_keys(db)
    # 0.37: names merged into another tag (services/tag_merge.py) come in as that tag; 0.38: also by hand
    tables = aliases_by_kind(db, [kind for kind, names in tags.items() if names]) if any(tags.values()) else {}
    existing = {} if replace else {(t.kind, t.name): t for t in comic.tags}
    before = set(existing)
    listed: list[Tag] = []  # the tags (kind "tag") the list names, also ones the item carries already
    have = {(t.kind, tag_key(t.name)) for t in existing.values()}
    from .genre_names import spelling as genre_spelling
    from .tag_filter import junk_reason
    from .universe_tags import find as universe_find

    auto: list[str] = []  # 1.3: the universes the automatic tags name, in their order (added within the limit below)
    genres_mine = not manual and "genres" in locked_fields(comic)  # 1.3: the user edited the genres
    for kind, names in tags.items():
        if kind == "genre" and genres_mine:
            continue
        merged = tables.get(kind) or {}
        for name in names:
            if kind == "tag" and is_ignored(name, ignored):
                continue  # 1.3: the ignored list (a tag deleted on the Tags page) is about tags, never details
            if not manual and name and junk_reason(split_cv_id(name)[0], kind):
                continue  # 0.53: a tool's marker, an issue/scan slug, a collected edition (services/tag_filter.py)
            cv_id = (ids or {}).get(kind, {}).get(name)
            clean = clean_tag_name(kind, name) if name else name
            if clean != name:  # 0.69: a story arc's quoted series prefix ('"Avengers" Fear Itself'), see tags.py
                ckey = tag_key(clean)
                if any(t.kind == kind and tag_key(clean_tag_name(kind, t.name)) == ckey
                       and not (t.cv_id and cv_id and t.cv_id != cv_id) for t in existing.values()):
                    continue  # the comic carries this arc already (also as the user put it back by an undo)
            alias = merged.get(tag_key(name)) if merged and name else None
            if merged and clean != name and (alias is None or tag_key(alias) == tag_key(clean)):
                alias = merged.get(tag_key(clean))  # the prefix goes anyway: only the clean name's own merge counts
            if not manual and not curated and kind == "tag" and name and not alias:
                # 1.3: an automatic tag is a universe (services/universe_tags.py) or a tag the user writes
                universes = universe_find(split_cv_id(name)[0])
                if not universes and own_tag(db, split_cv_id(name)[0]):
                    universes = [split_cv_id(name)[0]]
                auto += [u for u in universes if not is_ignored(u, ignored)]
                continue
            if alias:
                if applied is not None and tag_key(alias) != tag_key(name) \
                        and not any(a["from"] == name for a in applied):
                    applied.append({"from": name, "to": alias})
                if (kind, tag_key(alias)) in have:
                    if manual and kind == "tag":
                        listed += [t for t in existing.values() if t.kind == "tag" and tag_key(t.name) == tag_key(alias)]
                    continue  # the comic carries the merged tag already (a character of that name is no tag)
                name, cv_id = alias, None
            if kind == "genre" and not manual and not curated and name and (kind, name) not in existing:
                plain = split_cv_id(name)[0]
                if (written := genre_spelling(db, plain)) != plain:
                    name = written  # "fantasy" where the library writes "Fantasy"
            if name and name.strip() and (kind, split_cv_id(name)[0]) not in existing:
                tag = get_or_create_tag(db, kind, name, cv_id)
                existing[(kind, tag.name)] = tag
                have.add((kind, tag_key(tag.name)))
                if kind == "tag":
                    listed.append(tag)
            elif name and name.strip() and kind == "tag":
                listed.append(existing[(kind, split_cv_id(name)[0])])
    if auto:
        _add_universes(db, comic, auto, existing, tables["tag"], before=before)
    comic.tags = list(existing.values())
    new = [t for k, t in existing.items() if k not in before and t.kind == "tag"]
    if manual:
        tag_links.mark(db, comic, listed, tag_links.MANUAL)  # the user's list: theirs, whoever added a tag first
    elif curated:
        keys = auto_keys or set()
        tag_links.mark(db, comic, [t for t in new if tag_key(t.name) in keys], tag_links.AUTO)
        mine = [t for t in (listed if recorded else new) if tag_key(t.name) not in keys]
        tag_links.mark(db, comic, mine, tag_links.MANUAL)  # never the other way: a record upgrades only
    else:
        tag_links.mark(db, comic, new, tag_links.AUTO)


def _add_universes(db: Session, comic: Comic, auto: list[str], existing: dict, merged: dict[str, str], *,
                   before: set) -> None:
    """The universes an automatic source names, added to ``existing`` (``set_tags``) most relevant first and only
    within ``universe_tags.MAX_AUTO_TAGS`` automatic tags (the user's own do not count: ``tag_links``; ``before``: the
    keys of ``existing`` the item carried before this source, the others are new and automatic). While the item's own
    default tags are still to come (a new item: ``apply_default_tags`` runs when it is filed), their places are kept
    for them: the series' universe ranks first."""
    from .tag_links import AUTO, sources_of
    from .tags import tag_key
    from .universe_tags import MAX_AUTO_TAGS, rank

    reserved: list[str] = []
    if not comic.tags_defaulted and not ({"tags", "default_tags"} & locked_fields(comic)):
        reserved = _default_names_of(db, comic, table=merged)
    have = {tag_key(t.name) for t in existing.values() if t.kind == "tag"}
    found = sources_of(db, comic.id)
    space = MAX_AUTO_TAGS - sum(1 for k, t in existing.items() if t.kind == "tag"
                                and (k not in before or found.get(t.id) == AUTO))
    wanted = {tag_key(n) for n in auto}
    for name in rank([reserved, auto], series=reserved, title=comic.title):
        if space <= 0:
            break
        k = tag_key(name)
        if k in have:
            continue
        space -= 1  # a reserved name keeps its place for apply_default_tags
        if k not in wanted:
            continue
        target = merged.get(k) if merged else None
        tag = get_or_create_tag(db, "tag", target or name)
        existing[("tag", tag.name)] = tag
        have.add(tag_key(tag.name))


def merge_tags_with_cv_ids(db: Session) -> int:
    """Merges "Wolverine [1440]" into "Wolverine" (same kind): the comics move to the clean tag, which keeps
    the ComicVine id. Returns the number of tags merged away."""
    merged = 0
    for tag in list(db.scalars(select(Tag).where(Tag.name.like("%]")))):
        name, cv_id = split_cv_id(tag.name)
        if cv_id is None:
            continue
        clean = db.scalar(select(Tag).where(Tag.kind == tag.kind, Tag.name == name))
        if clean is None:
            tag.name, tag.cv_id = name, tag.cv_id or cv_id
            continue
        clean.cv_id = clean.cv_id or cv_id
        from .tag_links import mark as mark_source
        from .tag_links import sources_of

        # materialized first: the loop changes the same join table the query reads
        for comic in list(db.scalars(select(Comic).join(Comic.tags).where(Tag.id == tag.id))):
            if clean not in comic.tags:
                source = sources_of(db, comic.id).get(tag.id)  # the link keeps who added it (tag_links)
                comic.tags.append(clean)
                if source:
                    mark_source(db, comic, [clean], source)
            comic.tags.remove(tag)
        db.flush()
        db.delete(tag)
        merged += 1
    db.flush()
    return merged


def own_tags_query():
    """1.3: the tags the library uses as the user writes tags: kind "tag", on a comic outside the Books libraries
    (a book's subjects, "Fantasy" or "Historia" from the book AI, are no universe), names only (filter them with
    ``own_tag_name``)."""
    books = select(Library.id).where(Library.kind == KIND_BOOK)
    return (select(Tag.name).join(comic_tags, comic_tags.c.tag_id == Tag.id)
            .join(Comic, Comic.id == comic_tags.c.comic_id)
            .where(Tag.kind == "tag", Comic.library_id.not_in(books)))


def own_tag_name(name: str | None) -> bool:
    """A name as the user writes tags: not a slug, not all lower case (a script without capitals counts)."""
    from .tag_filter import is_slug

    name = (name or "").strip()
    return any(map(str.isalpha, name)) and not is_slug(name) and not name.islower()


def own_tag(db: Session, name: str) -> bool:
    """1.3: ``name`` is one of the library's own tags (``own_tags_query``, ``own_tag_name``): automatic sources may
    bring it like a universe of the shared list."""
    if not own_tag_name(name):
        return False
    return db.scalar(own_tags_query().where(func.lower(Tag.name) == name.strip().lower()).limit(1)) is not None


def is_book_item(comic: Comic) -> bool:
    """A book for the default tags: an e-book format or anything in a Books library; an artbook is not (its format is
    "book" since 0.28, but its series name still names heroes)."""
    library = comic.library
    if library is not None and library.kind == KIND_ARTBOOK:
        return False
    return comic.format == "book" or (library is not None and library.kind == KIND_BOOK)


def default_names(series_name: str | None, *, book: bool, series_universe: str | None = None,
                  table: dict[str, str] | None = None) -> list[str]:
    """1.3: the default tags of an item (pure; ``apply_default_tags`` and the universe cleanup): a comic, a manga, a
    magazine or an artbook gets the universes its series name names ("The Amazing Spider-Man" -> "Spider-Man",
    "Spider-Man/Deadpool" -> both) and, through ``table`` (the user's merges, ``tag_merge.aliases``), the tag a name
    of the series was merged into ("zapster" -> "Zap Hero"); a book gets its series' universe ("Wiedźmin", as the
    user set it) and a cycle named like a universe as a whole ("Saga o Wiedźminie"), never a word of a book title."""
    from .universe_tags import canonical, find

    if not book:
        out = find(series_name)
        if table:
            from .filename_parser import default_tags
            from .tag_merge import alias_of

            out += [t for t in (alias_of(table, slug) for slug in default_tags(series_name)) if t]
        return list(dict.fromkeys(out))
    out = []
    if (series_universe or "").strip():
        out.append(canonical(series_universe) or " ".join(series_universe.split()))
    cycle = canonical(series_name)
    if cycle:
        out.append(cycle)
    return list(dict.fromkeys(out))


def apply_default_tags(db: Session, comic: Comic) -> bool:
    """Adds the default tags of the comic's series (``default_names``; 1.3, until then a slug of every series name
    part), most relevant first (``universe_tags.rank``) and only while the item has room
    (``universe_tags.MAX_AUTO_TAGS``). 1.3: only while the item's automatic tags are not decided yet
    (``Comic.tags_defaulted``: a new file, a Dump item until it is filed; ``assign_series`` marks it): an item of an
    older version gets universes only from the "Tidy tags" run, and a scan never adds back what its Undo took away.
    Skipped once the user has edited the comic's own tags (lock "default_tags"), so a removed default tag stays
    removed; a name deleted on the Tags page is not added back; a merged name gives the kept tag."""
    if comic.tags_defaulted:
        return False
    locks = locked_fields(comic)
    if "tags" in locks or "default_tags" in locks:
        return False
    names = _default_names_of(db, comic)
    return _add_automatic(db, comic, names, series=names) if names else False


def _default_names_of(db: Session, comic: Comic, table: dict[str, str] | None = None) -> list[str]:
    from .tag_merge import aliases

    book = is_book_item(comic)
    # the column, not ``comic.series``: loading the relationship here would keep a stale series while assign_series
    # is moving the comic to another one
    universe = db.scalar(select(Series.universe).where(Series.id == comic.series_id)) \
        if book and comic.series_id else None
    return default_names(comic.series_name, book=book, series_universe=universe,
                         table=aliases(db) if table is None else table)


def _add_automatic(db: Session, comic: Comic, names: list[str], *, series=()) -> bool:
    """Adds automatic tags to a comic: the most relevant first (``universe_tags.rank`` with ``series`` as its own
    series' universes), never an ignored one, never past ``universe_tags.MAX_AUTO_TAGS`` automatic tags (the user's
    own tags do not count, services/tag_links.py)."""
    from .tag_filter import fold
    from .tag_links import AUTO, auto_count
    from .tag_merge import add_tag, aliases
    from .tags import ignored_keys, is_ignored
    from .universe_tags import rank, room

    have = {fold(t.name) for t in comic.tags if t.kind == "tag"}
    missing = [n for n in rank([names], series=series, title=comic.title) if fold(n) not in have]
    if missing:
        ignored = ignored_keys(db)  # deleted on the Tags page: not added back from the series name
        missing = [n for n in missing if not is_ignored(n, ignored)]
    if not missing:
        return False
    space = room(auto_count(db, comic))  # the user's own tags do not count
    if not space:
        return False
    table = aliases(db)
    added = 0
    for name in missing:
        if added >= space:
            break
        if add_tag(db, comic, "tag", name, table=table, same_kind=True, source=AUTO) is not None:
            added += 1
    return added > 0


def tag_series_universe(db: Session, series: Series) -> list[Comic]:
    """1.3: a book series got its universe (the user's choice, a Dump accept): its books get the universe's tag now,
    not only at the next scan, where they have room for an automatic tag (``universe_tags.MAX_AUTO_TAGS``) and the
    user did not edit their tags. Returns the books changed (the caller writes their sidecars)."""
    from .universe_tags import canonical

    if not (series.universe or "").strip():
        return []
    name = canonical(series.universe) or " ".join(series.universe.split())
    changed = []
    for comic in db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.missing.is_(False))):
        locks = locked_fields(comic)
        if "tags" in locks or "default_tags" in locks or not is_book_item(comic):
            continue
        if _add_automatic(db, comic, [name], series=[name]):
            changed.append(comic)
    return changed


def one_book_volume(comic: Comic, issue_count: int | None) -> bool:
    """0.42: the comic's ComicVine series holds one book only (Epic Collections, omnibuses: count_of_issues <= 1)
    and the comic is a collected edition (or a numbered volume other than #1): that ComicVine series is the book,
    not the comic's series. Its number ("#1"), start year and issue count say nothing about the run."""
    if issue_count is None or issue_count > 1:
        return False
    if comic.format in COLLECTED_FORMATS:
        return True
    return comic.format in VOLUME_FORMATS and comic.number_value not in (None, 1)


def cached_one_book(db: Session, comic: Comic) -> bool:
    if not comic.cv_volume_id:
        return False
    from .comicvine import cached_volume_issue_count

    return one_book_volume(comic, cached_volume_issue_count(db, comic.cv_volume_id))


def file_name_number(comic: Comic) -> str | None:
    """The number the comic's own file name gives (its name as it arrived when the app renamed it)."""
    from .filename_parser import parse_filename

    return parse_filename(comic.original_name or comic.file_name or "").number


def keeps_own_volume_number(comic: Comic, meta: CvMetadata) -> str | None:
    """0.42: a collected edition / volume matched to a ComicVine issue whose number is not the book's own: the
    only issue of a one-book ComicVine series ("Moon Knight Epic Collection 05" -> #1 of "Moon Knight Epic
    Collection: The Trial of Marc Spector"), or any #1 when the file name says another volume. Returns the file
    name's number to keep, else None (ComicVine's number may be used)."""
    if comic.format not in VOLUME_FORMATS or meta.status != "matched" or not meta.number:
        return None
    own = file_name_number(comic)
    mine, theirs = (number_value(own) if own else None), number_value(str(meta.number))
    if mine is None or theirs is None or mine == theirs:
        return None
    count = meta.volume_issue_count
    return own if (count is not None and count <= 1) or theirs == 1 else None


_ANNUAL = re.compile(r"\bannuals?\b", re.IGNORECASE)


def is_annual(series_name: str | None) -> bool:
    """1.3: a series of annuals ("Example Hero Annual"): "annual" as a whole word of the series name."""
    return bool(series_name and _ANNUAL.search(series_name))


def annual_issue(comic, library: Library | None = None) -> bool:
    """A single issue of an annual series in a comic or manga library (``annual_year`` without the year)."""
    if library is not None and library.kind not in (KIND_COMIC, KIND_MANGA):
        return False
    return comic.format not in VOLUME_FORMATS and comic.format != FMT_BOOK \
        and is_annual(getattr(comic, "series_name", None))


def annual_year(comic, library: Library | None = None) -> int | None:
    """1.3: the year of an annual, which is its run (each year of annuals is a series of its own, like a relaunch:
    "Example Hero Annual (1995)", "(1996)"): a single issue of an annual series in a comic or manga library, by its
    own year, else by a number that is a year ("Annual 1995"). None: no annual, or no year known."""
    if not annual_issue(comic, library):
        return None
    year = comic.year
    n = comic.number_value
    if n is not None and float(n).is_integer() and 1930 <= n <= 2100 and (not year or abs(year - n) <= EARLY_SLACK):
        return int(n)  # numbered by its year: the number is the year it came out
    return year or None


def run_start_year(db: Session, comic: Comic) -> int | None:
    """The year a comic's series (run) started: an annual's own year (``annual_year``: every year of annuals is a run
    of its own), ComicVine's start year when the comic is matched (not when that ComicVine series is one book,
    `one_book_volume`), the series volume when it is a year ("Deadpool (2026)"), else the comic's own year."""
    if (year := annual_year(comic, getattr(comic, "library", None))) is not None:
        return year
    if comic.cv_volume_id and not cached_one_book(db, comic):
        from .comicvine import cached_volume_start_year

        if (start := cached_volume_start_year(db, comic.cv_volume_id)):
            return start
    if comic.volume and comic.volume >= 1930:
        return comic.volume
    return comic.year


def other_language(a: Comic, b: Comic) -> bool:
    """Two copies of one volume in different languages (both known): not duplicates, not replacements."""
    return bool(a.language and b.language and a.language != b.language)


EARLY_SLACK = 1  # 0.44: years a file may be dated before its run's start (cover date vs on-sale date)


def volume_title(title: str | None) -> str:
    """A collected edition's title for telling books apart: "v01 - Saints & Sinners" -> "saintssinners"."""
    text = re.sub(r"^\s*(?:v(?:ol)?\.?\s*\d+[^\w]*)", "", (title or "").casefold())
    return re.sub(r"[\W_]+", "", text)


def _other_book(a: tuple, b: tuple) -> bool:
    """Two editions with one volume number are two books (two runs) when their years differ and their titles are
    both known and differ ("v01 - First Light" 2002, "v01 - Saints & Sinners" 2009). Without titles they are
    two copies of one book (a 2019 and a 2021 scan of "Saga v01")."""
    return a[1] != b[1] and bool(a[2]) and bool(b[2]) and a[2] != b[2]


def volume_runs(fixed: list[tuple], new: list[tuple], *, force: bool = False) -> dict[int, object]:
    """0.44: the runs of the numbered collected editions of one series key and language.
    ``fixed``: (run label, volume number, year, title) of editions already in library runs; ``new``: (id, number,
    year, title) of the files to place. Returns id -> run label: a ``fixed`` label, or ``y<year>`` for a new run
    that starts with that file (``y<year>-2`` when two new runs start in one year). {} when no new file is
    another book with the number of another edition (``_other_book``, unless ``force``): then nothing splits
    (a "Classic" line's v01 of 2012 + v02 of 2015 stays one series). All editions are replayed in year order (the
    library's ones stay in their runs): another book with a number already placed starts another run; a later
    volume joins the run whose nearest lower volume precedes it in year and has no such number yet; a lower
    volume joins a run of the same year that lacks it. So the result does not depend on the order the files
    came in. 0.45: a new run that fits a library run (no shared number, dates in order) joins it
    (``_join_library_runs``)."""
    new = [(cid, n, y, volume_title(t)) for cid, n, y, t in new]
    fixed = [(label, n, y, volume_title(t)) for label, n, y, t in fixed]
    if not force:
        everyone = [(n, y, t) for _, n, y, t in new + fixed]
        if not any(_other_book((n, y, t), other) for _, n, y, t in new for other in everyone if other[0] == n):
            # 0.50 (the rule only flags, the AI decides): a volume out of order (``out_of_order``) never splits
            # here; it makes the frame ask the AI run check (services/run_check.py, reason "order")
            return {}
    events = [(y, 0, n, str(label), label, t) for label, n, y, t in fixed] + \
             [(y, 1, n, str(cid), cid, t) for cid, n, y, t in new]
    runs: dict = {}
    out: dict[int, object] = {}
    for y, is_new, n, _, ref, t in sorted(events, key=lambda e: e[:4]):
        label = volume_run(runs, n, y, t) if is_new else ref
        runs.setdefault(label, []).append((n, y, t))
        if is_new:
            out[ref] = label
    _join_library_runs(runs, out, {label for label, *_ in fixed})
    return out


ORDER_SLACK = 3  # 0.45: years a volume's date may be out of its number's order in one run (mislabels, reprints)


def out_of_order(me: tuple, others) -> bool:
    """0.50 (e.g. "v01 - Book One (2023)" + "v02 - Book Two (2015)" of one series): a
    lower volume dated more than ORDER_SLACK years after a higher one MAY be another run. It only
    flags (the run check's reason "order", services/run_check.py); the AI decides. ``me`` = (number, year),
    ``others`` = (number, year, ...) of the editions it would share a run with. A v01 of 2012 +
    v02 of 2015 stays in order."""
    n, y = me[0], me[1]
    if n is None or not y:
        return False
    return any(o[0] is not None and o[1] and (
        (o[0] > n and y > o[1] + ORDER_SLACK) or (o[0] < n and o[1] > y + ORDER_SLACK)) for o in others)


def _fits_run(a: list, b: list) -> bool:
    """Two groups of editions can be one run: no volume number in both, and no volume dated more than
    ORDER_SLACK years after a higher volume of the other."""
    if {v[0] for v in a} & {v[0] for v in b}:
        return False
    return all(lo[1] <= hi[1] + ORDER_SLACK for x, z in ((a, b), (b, a)) for lo in x for hi in z if lo[0] < hi[0])


def _gap(a: list, b: list) -> int:
    """Years between two groups of editions (0 when they overlap in time)."""
    return max(0, max(min(v[1] for v in a), min(v[1] for v in b)) - min(max(v[1] for v in a), max(v[1] for v in b)))


def _join_library_runs(runs: dict, out: dict, library: set) -> None:
    """0.45: the replay meets a library run only at its first volume's year, so a volume dated
    before it opened a new run. A new run (``y<year>``) whose numbers the library run lacks and whose dates fit
    its order (``_fits_run``) is that run: only a repeated number starts another one. The closest in years first
    (the 2009 v01/v02 join the 2009 run of v03, never the 2002 ones)."""
    while True:
        pairs = [(_gap(runs[new], runs[old]), str(new), str(old), new, old)
                 for new in runs if new not in library and str(new).startswith("y")
                 for old in runs if old in library and _fits_run(runs[new], runs[old])]
        if not pairs:
            return
        *_, new, old = min(pairs)
        runs[old] += runs.pop(new)
        for cid, label in out.items():
            if label == new:
                out[cid] = old


def volume_run(runs: dict, n: float, y: int, title: str = ""):
    """The run (a key of ``runs``: label -> [(number, year, title)] placed so far) volume ``n`` of year ``y``
    belongs to, or a new label ``y<year>`` (see ``volume_runs``)."""
    me = (n, y, title)
    same = [label for label, vols in runs.items()
            if any(v[0] == n and (v[1] == y or (title and v[2] == title)) for v in vols)]
    if same:  # the same book again (another copy): stays with it, duplicates and "best version" compare them
        exact = [label for label in same if any(v[:2] == (n, y) for v in runs[label])]
        return sorted(exact or same, key=str)[0]
    free = {label: vols for label, vols in runs.items() if vols and all(v[0] != n for v in vols)}
    before = [(max((v[1], v[0]) for v in vols if v[0] < n and v[1] <= y), str(label), label)
              for label, vols in free.items() if any(v[0] < n and v[1] <= y for v in vols)]
    if before:
        return max(before)[2]
    # the volume a run of the same year begins with ("v01 (2009)" next to its "v02 (2009)" in the library)
    after = [(str(label), label) for label, vols in free.items()
             if all(v[0] > n for v in vols) and min(v[1] for v in vols) == y]
    if after:
        return min(after)[1]
    label, k = f"y{y}", 2
    while label in runs:
        label, k = f"y{y}-{k}", k + 1
    return label


def volume_class(fmt: str | None) -> str | None:
    """0.45 (0.29 "omnibuses join their TPBs"): the numbering a collected edition belongs to. TPBs,
    omnibuses, story arcs and manga volumes are numbered apart ("Omnibus Vol. 1" is no second "Vol. 1" of the
    TPBs): runs, repeated numbers and "taken" volumes compare within one class only, while the editions of every
    class of one run still share its series. None: not a collected edition."""
    return fmt if fmt in VOLUME_FORMATS else None


def _collected_volumes(db: Session, series: Series, comic) -> list[tuple[float, int, str | None]]:
    """(number, year, title) of the numbered collected editions in ``series`` of the comic's class
    (``volume_class``; not this comic, not specials, not another language's copy; fan-made ones are numbered apart)."""
    fmt = volume_class(comic.format)
    rows = db.scalars(select(Comic).where(
        Comic.series_id == series.id, Comic.format.in_([fmt] if fmt else VOLUME_FORMATS), Comic.id != comic.id,
        Comic.number_value.is_not(None), Comic.year.is_not(None), Comic.special.is_(False)))
    return [(c.number_value, c.year, c.title) for c in rows
            if not other_language(c, comic) and fan_made(c) == fan_made(comic)]


def _issue_rows() -> tuple:
    """0.46: the one test of "a series holding single issues" (`holds_issues`, `series_with_issues`): a
    comic of a format outside VOLUME_FORMATS (a special counts), not missing (a trashed one is missing too), not
    a book's other file. `_collected_only`, `_own_volume_run`, `organizer.own_series`, `run_join` and
    `run_split` all ask this."""
    return Comic.format.not_in(VOLUME_FORMATS), Comic.missing.is_(False), Comic.book_id.is_(None)


def holds_issues(db: Session, series: Series) -> bool:
    return db.scalar(select(Comic.id).where(Comic.series_id == series.id, *_issue_rows()).limit(1)) is not None


def series_with_issues(db: Session, series_ids) -> set[int]:
    ids = list(series_ids)
    if not ids:
        return set()
    return set(db.scalars(select(Comic.series_id).where(Comic.series_id.in_(ids), *_issue_rows()).distinct()))


def _collected_only(db: Session, series: Series) -> bool:
    """The series holds collected editions only (no single issue)."""
    return not holds_issues(db, series)


def _issues_only(db: Session, series: Series) -> bool:
    """The series holds single issues and no collected edition. Specials alone (an extra filed from a
    Dump folder's "Attachments" before its volumes) are no single issues here: the volumes of the name join them."""
    return db.scalar(select(Comic.id).where(Comic.series_id == series.id, Comic.special.is_(False),
                                            *_issue_rows()).limit(1)) is not None \
        and db.scalar(select(Comic.id).where(Comic.series_id == series.id,
                                             Comic.format.in_(VOLUME_FORMATS)).limit(1)) is None


def _own_volume_run(db: Session, series: Series) -> bool:
    """0.44: a run of collected editions made a series of its own (the run rule, an AI split, "Split by runs":
    year locked, no single issues): single issues do not join it on their year alone."""
    return bool(series.year_locked) and not holds_issues(db, series)


def issue_fits(db: Session, series: Series, comic, *, among: set[int] | None = None) -> bool:
    """0.44 (old runs are kept apart from new ones by the year): may a single issue that knows
    only its own year join this run? Not when the file is dated more than EARLY_SLACK years before the run
    started (a 1992 annual never joins "Star Wardens (2019)"); not a #1 dated more than EARLY_SLACK years after the
    run started (a run's #1 is in its first year: a 2019 #1 never joins "Star Wardens (1991)"); not when the run
    holds this number (same format, not a special) only from years more than EARLY_SLACK away (#8 of 2014 next
    to #8 of 1992). ``among``: only these of its comics count (``merged_names``: a merged series' own)."""
    if not comic.year or not series.year:
        return True
    if series.year - comic.year > EARLY_SLACK:
        return False
    if comic.number_value == 1 and comic.year - series.year > EARLY_SLACK:
        return False
    if comic.number_value is None:
        return True
    held = [c for c in db.scalars(select(Comic).where(
        Comic.series_id == series.id, Comic.id != comic.id, Comic.format == comic.format,
        Comic.number_value == comic.number_value, Comic.special.is_(False)))
            if not other_language(c, comic) and (among is None or c.id in among)]
    # the same number dated EARLY_SLACK years apart is one issue twice (cover vs on-sale date), not another run
    return not held or any(not c.year or abs(c.year - comic.year) <= EARLY_SLACK for c in held)


def _collected_of_run(db: Session, series: Series, start: int | None, comic) -> bool:
    """0.52 (e.g. a TPB #4 of 2018 made a series with year 2018; an issue #50 of 2019
    with ComicInfo Volume 2016 must not become "key@2016" then): a series holding only collected editions took its start year
    from the first TPB's release year, later than the run it collects. A single issue whose run start is known joins
    it when the series' year lies between that start and the issue's own year + EARLY_SLACK: the TPB collects that
    run. Trusted run starts (``start``): the issue's ComicVine volume start year, or its series volume as a year
    (ComicInfo/sidecar <Volume>, a "v2016" in the file name); never the issue's own year. Narrow on purpose: not a
    series anybody year-locked (the run rule's own series, the user's start year), not one the user renamed, not
    one linked to another ComicVine volume, and never a series holding single issues (two issue runs never join
    this way)."""
    if start is None or comic.year is None or series.year is None or series.year_locked:
        return False
    if series.cv_volume_id and series.cv_volume_id != comic.cv_volume_id:
        return False
    if series_rules.name_by(series) == series_rules.OWNER:
        return False
    return start <= series.year <= comic.year + EARLY_SLACK and _collected_only(db, series)


def _another_work(db: Session, series: Series, comic) -> bool:
    """Two manga of one title: the file and the series are matched to two ComicVine volumes, and the series holds this
    number already from a volume that is not the file's."""
    if comic.number_value is None or not comic.cv_volume_id or not series.cv_volume_id \
            or comic.cv_volume_id == series.cv_volume_id:
        return False
    held = db.scalars(select(Comic).where(
        Comic.series_id == series.id, Comic.format == comic.format, Comic.id != comic.id, Comic.special.is_(False),
        Comic.number_value == comic.number_value, Comic.cv_volume_id.is_not(None),
        Comic.cv_volume_id != comic.cv_volume_id))
    return any(not other_language(c, comic) for c in held)


def _another_cycle(db: Session, series: Series, comic) -> bool:
    from .book_identity import another_cycle

    books = db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.id != comic.id, Comic.trashed.is_(False),
                                           Comic.book_id.is_(None), Comic.format == FMT_BOOK))
    return another_cycle(comic, list(books))


def _pick_run(db: Session, comic: Comic, library: Library, key: str) -> Series | None:
    """Series with one name can be different runs: "Deadpool" (1997) and "Deadpool" (2026).
    Their keys are "deadpool" and "deadpool@2026". Pick the run this comic belongs to, or None (new run)."""
    from .organizer import _library_runs

    # 0.45: the same query, answered from the loads of a Dump grouping pass when one is active (one query per
    # pass instead of one per Dump file; ``organizer.grouping_pass``)
    if library.kind == "magazine":  # one series per magazine title, never runs (services/magazines.py)
        from .magazines import series_of

        return series_of(db, library, key)
    runs = _library_runs(db, library.id, key)
    if (year := annual_year(comic, library)) is not None:
        # 1.3: an annual's run is its year, before any ComicVine volume (one volume often lists every year's annual)
        return next((s for s in runs if s.year == year), None)
    if library.kind == KIND_BOOK and comic.format == FMT_BOOK:
        # the volumes of one book cycle are one series whatever their years: an e-book's year is often its
        # edition's, and the volumes of a cycle came out years apart anyway; the series starts with the earliest
        if "series_name" not in locked_fields(comic):  # a name the user typed is the series they mean
            runs = [s for s in runs if not _another_cycle(db, s, comic)]
        return min(runs, key=lambda s: (s.year or 9999, s.id)) if runs else None
    if library.kind == KIND_MANGA and len(runs) == 1 and not _another_work(db, runs[0], comic):
        # a manga has one numbering whatever its years: chapters that came out after the last volume, a volume
        # printed again years later (another version in the same series)
        return runs[0]
    # 0.44: a known start year is a boundary for every format: never a run that started more than
    # EARLY_SLACK years after this file (the user's start year, a ComicVine-linked run); the comic's own
    # ComicVine volume still names its run
    # 0.45: not between collected editions: a run of TPBs is one sequence whatever its years (a "v01 (2008)" joins
    # the TPB run that starts in 2011 when its number fits; only a repeated number starts another run)
    volume = comic.format in VOLUME_FORMATS
    runs = [s for s in runs if not (comic.year and s.year and (s.year_locked or s.cv_volume_id)
                                    and s.year - comic.year > EARLY_SLACK
                                    and not (comic.cv_volume_id and s.cv_volume_id == comic.cv_volume_id)
                                    and not (volume and _collected_only(db, s)))]
    if not runs:
        return None
    if comic.format in VOLUME_FORMATS:
        # TPBs, omnibuses and manga volumes of one name are one series even when their volumes started in different years
        # (a "Classic" line's v01 of 2012 and v02 of 2015): only single issues split into runs
        def taken(s: Series) -> list[Comic]:
            """Other collected editions in `s` with this comic's volume number ("Vol. 2" already there). The same
            volume in another language does not count: a series holds its volumes in every language the user has
            (Saga Vol. 1 in English and in Polish), so that one never starts a new series."""
            if comic.number_value is None:
                # an unnumbered edition (a graphic novel, a one-volume TPB) is "taken" by another unnumbered one of
                # the same format and title: a graphic novel of 1991 and its 2017 edition become two series;
                # unnumbered books with other titles (or an omnibus next to TPBs) stay together
                title = (comic.title or "").strip().casefold()
                return [c for c in db.scalars(select(Comic).where(
                    Comic.series_id == s.id, Comic.format == comic.format, Comic.id != comic.id,
                    Comic.number_value.is_(None), Comic.special.is_(False)))
                    if (c.title or "").strip().casefold() == title and not other_language(c, comic)
                    and fan_made(c) == fan_made(comic)]
            # 0.45: of this class only (an omnibus "Vol. 1" next to the TPBs' v01 is no repeat)
            return [c for c in db.scalars(select(Comic).where(
                Comic.series_id == s.id, Comic.format == comic.format, Comic.id != comic.id,
                Comic.number_value == comic.number_value, Comic.special.is_(False)))
                # a special's number is no volume of the run (0.29), a fan-made book's none of the published line
                if not other_language(c, comic) and fan_made(c) == fan_made(comic)]

        # the run linked to this ComicVine series wins, unless this volume number is already there from another
        # year (two TPB lines matched to one ComicVine series by mistake: a Vol. 2 of 2007 and one of 2014)
        same = [s for s in runs if comic.cv_volume_id and s.cv_volume_id == comic.cv_volume_id
                and not any(c.year and comic.year and c.year != comic.year for c in taken(s))]
        if same:
            return same[0]
        # 1.3: what the edition itself says it reprints (its collected ranges, its ComicInfo volume year) decides
        # before the volume-order and writer rules below
        if (hit := _reprinted_run(db, comic, runs)) is not None:
            return hit
        if comic.number_value is not None and comic.year:
            # 0.44: a volume number that repeats with another year starts another run, a later
            # volume joins the run whose nearest lower volume precedes it in year (``volume_runs``)
            vols = {s.id: _collected_volumes(db, s, comic) for s in runs}
            me = (comic.number_value, comic.year, volume_title(comic.title))
            repeated = any(n == me[0] and _other_book((n, y, volume_title(t)), me)
                           for v in vols.values() for n, y, t in v)
            if repeated or sum(1 for v in vols.values() if v) > 1:
                fixed = [(sid, n, y, t) for sid, v in vols.items() for n, y, t in v]
                picked = volume_runs(fixed, [(comic.id, comic.number_value, comic.year, comic.title)],
                                     force=True)[comic.id]
                if isinstance(picked, int):
                    return next(s for s in runs if s.id == picked)
                if repeated:
                    return None  # a new run: the series that holds only single issues is not it
        free = [s for s in runs if not taken(s)]
        if comic.number_value is None or not comic.year:
            # 0.45: an unnumbered or undated edition has nothing to place it in a run of issues by: never
            # a series of single issues only (omnibuses without a year must not join the issues of one run)
            free = [s for s in free if not _issues_only(db, s)]
        # The writer picks between runs of one name ("Doctor Strange" by Donny Cates or an older one): a run
        # sharing a writer wins. It never splits on its own: Classic / Epic Collection volumes change writers
        # (a "Classic" line's v02 by one writer, v03 by three others).
        mine = comic_writers(comic)
        if mine and len(free) > 1:
            shared = [s for s in free if series_writers(db, s, exclude=comic.id) & mine]
            if shared:
                return min(shared, key=lambda s: s.year or 9999)
        # Same year (or no year): most likely the same book twice (stay with it, so duplicate detection shows it)
        dupes = [s for s in runs if any(not c.year or not comic.year or c.year == comic.year for c in taken(s))]
        if not free:
            # This volume number exists in every run of the name. Another year: another series or a wrong match,
            # so it becomes its own series, shown with its year, instead of hiding inside the old one.
            return dupes[0] if dupes else None
        with_collected = [s for s in free if db.scalar(select(Comic.id).where(
            Comic.series_id == s.id, Comic.format.in_(VOLUME_FORMATS), Comic.id != comic.id).limit(1))]
        if not with_collected and dupes:
            # 0.45: a copy of a book a run of collected editions holds goes there, never to the series of
            # single issues ("Omnibus Vol. 2 (2024)" next to the run's undated "Omnibus v02")
            return dupes[0]
        # 1.3: a collected edition joins the run it reprints (its issues and its other editions), never simply the
        # run that started first
        return _begun_by(with_collected or free, comic)
    if comic.cv_volume_id:
        same = [s for s in runs if s.cv_volume_id == comic.cv_volume_id]
        if same:
            return same[0]
        # a run not linked to ComicVine yet, from the same start year (or of unknown year), is this one
        start = run_start_year(db, comic)
        free = [s for s in runs if not s.cv_volume_id and (s.year is None or start is None or s.year == start
                                                            or _only_comic(db, s, comic)
                                                            or _collected_of_run(db, s, start, comic))]
        return free[0] if free else None
    if comic.volume and comic.volume >= 1930:
        same = [s for s in runs if s.year == comic.volume] \
            or [s for s in runs if _collected_of_run(db, s, comic.volume, comic)]  # 0.52: the TPB series of the run
        return same[0] if same else None
    if not comic.year:
        return runs[0] if len(runs) == 1 else min(runs, key=lambda s: s.year or 0)
    fits = [s for s in runs if issue_fits(db, s, comic) and not _own_volume_run(db, s)]  # 0.44: a boundary
    if not fits:
        return None
    if len(fits) == 1:
        return fits[0]
    # the latest run that had begun by then (EARLY_SLACK: a cover date may run a year ahead of the start)
    started = [s for s in fits if (s.year or 0) <= comic.year + EARLY_SLACK]
    return max(started, key=lambda s: s.year or 0) if started else min(fits, key=lambda s: s.year or 9999)


REPRINT_SPAN = 10  # 1.3: years between issues and the collected edition that reprints them, for number evidence


def _own_ranges(db: Session, comic, library_id: int, asked: dict | None = None) -> list[dict]:
    """The collected ranges of an edition that are its own title's (``asked``: ``_reprinted_run``)."""
    from .coverage import _belongs, other_titles

    try:
        ranges = [r for r in json.loads(getattr(comic, "collected_json", None) or "[]") if isinstance(r, dict)]
    except ValueError:
        ranges = []
    name = getattr(comic, "series_name", None) or ""
    others = _once(asked, ("titles", library_id, name), lambda: other_titles(db, library_id, name)) if ranges else ()
    return [r for r in ranges if r.get("start") is not None and _belongs(r.get("title"), name, others=others)]


def reprinted_years(db: Session, comic, library_id: int, own: list[dict] | None = None) -> set[int]:
    """The start years of the runs its collected ranges name ("Example Hero (1995) #1-6")."""
    return {r["year"] for r in (_own_ranges(db, comic, library_id) if own is None else own)
            if isinstance(r.get("year"), int) and r["year"] >= 1930}


def _once(asked: dict | None, what: tuple, read):
    """``read()``, asked once per pass (``asked`` is the pass's; None: every time)."""
    if asked is None:
        return read()
    if what not in asked:
        asked[what] = read()
    return asked[what]


def _reprinted_run(db: Session, comic, runs: list[Series], asked: dict | None = None) -> Series | None:
    """1.3: the run a collected edition reprints, by the evidence it carries, in this order: the years of its
    collected ranges ("Example Hero (1995) #1-6": the run that started then, ``EARLY_SLACK``), the issue numbers it
    collects that a run of single issues holds (the most of them; a run begun after the edition, and issues more than
    ``REPRINT_SPAN`` years older than it, do not count), the start year its ComicInfo ``<Volume>`` names.
    None: no evidence (often while the collected list is still to be read; "Split by runs" / the series clean-up
    proposals fix a guess later). ``asked``: a dict a pass over many editions gives, what it has read of the runs so
    far; only while nothing is written."""
    from .coverage import _range_numbers

    if getattr(comic, "id", None) is not None:
        runs = [s for s in runs if not _only_comic(db, s, comic, asked)]  # a series made of this file alone is no evidence
    if not runs:
        return None
    own = _own_ranges(db, comic, runs[0].library_id, asked)
    if years := reprinted_years(db, comic, runs[0].library_id, own):
        near = [(min(abs(s.year - y) for y in years), s) for s in runs if s.year]
        near = [(d, s) for d, s in near if d <= EARLY_SLACK]
        # the list names the run's year: that run or none (another run's equal numbers are no evidence then)
        return min(near, key=lambda pair: (pair[0], pair[1].year, pair[1].id))[1] if near else None
    numbers = {n for r in own for n in _range_numbers(r)}
    edition_year = None if fan_made(comic) else getattr(comic, "year", None)  # when it was printed
    if numbers:
        held = {}
        for s in runs:
            if edition_year and s.year and s.year > edition_year + EARLY_SLACK:
                continue  # a run that began after the edition was printed is not what it reprints
            rows = _once(asked, ("issues", s.id), lambda s=s: db.execute(
                select(Comic.id, Comic.number_value, Comic.year).where(
                    Comic.series_id == s.id, Comic.special.is_(False), Comic.number_value.is_not(None),
                    *_issue_rows())).all())
            # equal numbers of a run decades older are a coincidence of numbering, not the reprinted issues
            mine = {n for cid, n, y in rows if cid != getattr(comic, "id", None)
                    and not (edition_year and y and y < edition_year - REPRINT_SPAN)}
            if overlap := len(mine & numbers):
                held[s.id] = (overlap, s)
        if held:
            return max(held.values(), key=lambda pair: (pair[0], pair[1].year or 0))[1]
    volume = getattr(comic, "volume", None)
    if volume and volume >= 1930:
        same = [s for s in runs if s.year and abs(s.year - volume) <= EARLY_SLACK]
        if same:
            return min(same, key=lambda s: (abs(s.year - volume), s.id))
    return None


def _begun_by(runs: list[Series], comic) -> Series:
    """1.3: without evidence of the run it reprints, a collected edition goes to the latest run that had begun by
    its own year (an edition is printed after the issues it collects), else the earliest one."""
    year = getattr(comic, "year", None)
    begun = [s for s in runs if s.year and year and s.year <= year + EARLY_SLACK]
    if begun:
        return max(begun, key=lambda s: (s.year, -s.id))
    return min(runs, key=lambda s: (s.year or 9999, s.id))


def _creators(text: str | None) -> dict:
    try:
        creators = json.loads(text or "{}")
    except ValueError:
        return {}
    return creators if isinstance(creators, dict) else {}


def comic_writers(comic: Comic) -> set[str]:
    return {n.strip().lower() for n in _creators(comic.creators_json).get("writer") or [] if n and n.strip()}


WRITER_ROLES = ("writer", "author")
ARTIST_ROLES = ("artist", "penciller")


def main_authors(creator_texts, limit: int = 2) -> tuple[list[str], list[str]]:
    """0.45: a series' main author(s) from its comics' ``creators_json``: the ``limit`` most frequent
    writers (a book's "author"), else artists when no comic names a writer; and every one of them, most frequent
    first (for a tooltip). Names compare like ``comic_writers`` (case and spaces), shown as first written."""
    for roles in (WRITER_ROLES, ARTIST_ROLES):
        counts: dict[str, int] = {}
        shown: dict[str, str] = {}
        for text in creator_texts:
            creators = _creators(text)
            names = {n.strip(): None for role in roles for n in creators.get(role) or [] if isinstance(n, str) and n.strip()}
            for name in names:
                key = " ".join(name.lower().split())
                counts[key] = counts.get(key, 0) + 1
                shown.setdefault(key, name)
        if counts:
            order = sorted(counts, key=lambda k: (-counts[k], shown[k].casefold()))
            every = [shown[k] for k in order]
            return every[:limit], every
    return [], []


def series_writers(db: Session, series: Series, exclude: int | None = None) -> set[str]:
    out: set[str] = set()
    for c in db.scalars(select(Comic).where(Comic.series_id == series.id, Comic.id != (exclude or 0))):
        out |= comic_writers(c)
    return out


def _only_comic(db: Session, series: Series, comic: Comic, asked: dict | None = None) -> bool:
    """The series holds nothing but this comic (its year came from the comic itself)."""
    ids = _once(asked, ("ids", series.id), lambda: set(db.scalars(
        select(Comic.id).where(Comic.series_id == series.id).limit(2))))  # two say as much as all of them
    return not ids or ids == {comic.id}


def _named_series(db: Session, library: Library, name: str, current: Series | None) -> Series | None:
    """A series of the library shown under exactly this name (a series the user renamed keeps its old key, so the
    key alone does not find it). The comic's own series wins among several."""
    folded = name.strip().casefold()
    hits = [s for s in db.scalars(select(Series).where(Series.library_id == library.id))
            if (s.name or "").strip().casefold() == folded]
    if current is not None and current in hits:
        return current
    return min(hits, key=lambda s: (s.year or 9999, s.id)) if hits else None


def _stays(db: Session, comic: Comic, current: Series, key: str) -> bool:
    """0.45: an automatic path (rescan, ComicVine/AI match, trash restore, variants)
    keeps a comic in its current run of this name (0.46: the scan's ``jobs._split_runs`` sweep is gone). The run
    rule (``_pick_run``) decides only on a Dump accept (``target``) and the user's actions (series name edit, start
    year, split, join, merge): re-running it on every rescan would move 1991 issues out of a mixed series (the
    same number of 2019 makes ``issue_fits`` reject their own series) and make TPB runs oscillate. Only the comic's ComicVine volume moves it: another run of the name is linked to that volume, or (a
    single issue) its series is linked to another volume.

    1.3: an annual in a year series of annuals (``annual_year``) always stays: one ComicVine volume often lists every
    year's annual, so several year series share it, and a match (its volume, its cover date) never moves an annual
    out of its year; only the user's actions do."""
    if current.key != key and not current.key.startswith(key + "@"):
        return False  # another name: the series of that name decides
    if current.year is not None and annual_issue(comic, comic.library):
        return True
    vol = comic.cv_volume_id
    if not vol or current.cv_volume_id == vol:
        return True
    if comic.format not in VOLUME_FORMATS and current.cv_volume_id:
        return False  # an issue of another ComicVine volume than its run's: ``_pick_run`` finds its run
    from .organizer import _library_runs

    return not any(s.cv_volume_id == vol and s.id != current.id for s in _library_runs(db, current.library_id, key))


def _folders(comic: Comic, library: Library) -> tuple[str, ...]:
    """The folders a library file sits in, below the library's own folder (none for the Dump: its folders are no
    library spelling)."""
    if library.is_dump or not comic.path:
        return ()
    try:
        return Path(comic.path).relative_to(library.path).parts[:-1]
    except ValueError:
        return ()


def assign_series(db: Session, comic: Comic, library: Library, manual: bool = False, *,
                  one_book: bool | None = None, target: tuple[str, int] | None = None, back: bool = False) -> dict:
    """``_assign_series``, then the default tags of a new item (``apply_default_tags``: after the series, so a book
    gets its series' universe): a Dump item gets them for its name in the Dump, a file entering a library for the series
    it was filed into; from then on its automatic tags are decided (``Comic.tags_defaulted``). Returns the year and the
    publisher a series there before got from the comic, {column: [before, after]} (``series_row.take_back``)."""
    given = _assign_series(db, comic, library, manual, one_book=one_book, target=target, back=back)
    if not comic.tags_defaulted:
        apply_default_tags(db, comic)
        if not library.is_dump:
            comic.tags_defaulted = True
    return given or {}


def _assign_series(db: Session, comic: Comic, library: Library, manual: bool = False, *,
                   one_book: bool | None = None, target: tuple[str, int] | None = None, back: bool = False) -> dict | None:
    """Puts the comic into the series (run) its series name resolves to, creating one when none fits.

    A series the user pinned (renamed it: `Series.name_locked`) keeps its comics against automatic paths
    (ComicVine, rescans, file names, AI, the Dump). `manual=True` is the user's own edit of the comic's series
    name: it leaves a pinned series for the series the new name resolves to (the run of that key, else a series
    shown under exactly that name, else a new one) and stays when that is the current series.
    ``one_book``: the comic's ComicVine series is a one-book series (`one_book_volume`; None = read the cache):
    the series is then not linked to it.
    ``back``: a trash restore put the comic back into the series it left (``trash._home_series``): it stays there
    while that series is of its name, even when its ComicVine volume would move it (the restore undoes the trash,
    it does not file the comic anew)."""
    from .publishers import book_like, canonical

    if comic.publisher_name:
        # a book's publisher not locked is also cleaned ("HELION S.A., ul. ..." -> "Helion")
        mine = "publisher_name" in locked_fields(comic)  # the user's own name: only their merges change it
        book = not mine and book_like(db, comic)
        if (name := canonical(db, comic.publisher_name, book=book, listed=not mine,
                              folders=_folders(comic, library))) != comic.publisher_name:
            comic.publisher_name = name  # a merged publisher ("Marvel Comics" -> "Marvel"), whoever named it
    if library.kind == "magazine":
        target = None  # magazines have no runs; a Dump frame's run label means nothing there
    if library.is_dump:
        comic.series_id = None
        return
    settle_book_meta(db, comic, library)
    if comic.book_id:  # another format or an attachment of a book: listed with that book (book_files.py)
        comic.series_id = None
        return
    name = (comic.series_name or "").strip() or Path(comic.file_name).stem
    key = series_key(name)
    current = db.get(Series, comic.series_id) if comic.series_id else None
    if current is not None and current.library_id != library.id:
        current = None
    from . import run_match

    if not manual and target is None and run_match.stays_in_run(comic, current, name):
        # filed into its run under its line name ("Example Hero by Ann Writer" in "Example Hero (2011)"): no
        # scan, match or sidecar takes it out again; the series name is the run's
        if comic.series_name != current.name:
            comic.series_name = current.name
        return
    if current is not None and not manual and target is None and (
            series_rules.holds(current) or comic.special or series_rules.comic_held(comic)):
        # 0.46 (``series_rules``): a series somebody decided (the user's name or start year, a merge pin,
        # the run rule's own series) keeps its comics against automatic paths (ComicVine, rescans, file names,
        # AI); so does a special (0.29) and a comic whose series name the user typed
        return
    from . import merged_names

    start: int | None = None
    merged = None  # a merge of a series of this name takes the file along (never over the name the user types)
    if target is not None and not manual:
        # 0.44: the run the Dump frame showed (the run rule): a library series, or the run of this name that
        # starts in that year, else a new one starting then
        from .organizer import run_target_series

        series = run_target_series(db, library.id, key, target, issues=comic.format not in VOLUME_FORMATS,
                                   comic=comic)
        if series is None and target[0] in ("year", "owner_year", "own_year", "owner_own_year"):
            start = target[1]
        elif series is None:
            series = _pick_run(db, comic, library, key)
        if series is not None and target[0] == "series":
            merged = merged_names.home(db, library, comic, key)
            if merged is not None and merged.target.id != series.id:
                merged = None
    elif not manual and current is not None and (
            (back and (current.key == key or current.key.startswith(key + "@"))) or _stays(db, comic, current, key)):
        series = current
    else:
        merged = None if manual else merged_names.home(db, library, comic, key)
        series = merged.target if merged is not None else _pick_run(db, comic, library, key)
    if merged is not None:
        merged_names.take(db, merged, comic)
    if series is None and start is None and comic.special and not manual:
        # a special never starts a run of its own (its year or number say nothing about the run): the oldest run
        runs = list(db.scalars(select(Series).where(Series.library_id == library.id,
                                                    or_(Series.key == key, Series.key.like(key + "@%")))))
        # 0.44: never a run that started more than EARLY_SLACK years after the special (a 1992 annual is not
        # one of "Star Wardens (2019)")
        runs = [s for s in runs if not (comic.year and s.year and s.year - comic.year > EARLY_SLACK)]
        series = min(runs, key=lambda s: (s.year or 9999, s.id)) if runs else None
    if series is None and manual:
        # typed the shown name of a series whose key differs (a renamed one, maybe the comic's own pinned series)
        series = _named_series(db, library, name, current)
    had = {f: getattr(series, f) for f in ("year", "publisher_id")} if series is not None else {}
    if series is None:
        start = start or run_start_year(db, comic)
        keys = select(Series.key).where(Series.library_id == library.id,
                                        or_(Series.key == key, Series.key.like(key + "@%")))
        taken = set(db.scalars(keys))
        hold_writes(db)
        if set(db.scalars(keys)) != taken:  # another save made a series of this name meanwhile: decide with it
            return _assign_series(db, comic, library, manual, one_book=one_book, target=target, back=back)
        new_key = key if key not in taken else f"{key}@{start or 'x'}"
        if target is not None and target[0] in ("own_year", "owner_own_year") and not manual:
            from .organizer import own_excluded, own_series

            new_key = own_series(db, library.id, key, target[1], exclude=own_excluded(target),
                                 comic=comic)[1]  # never the plain key
        n = 2
        while new_key in taken:  # same name and start year, different ComicVine volume
            new_key, n = f"{key}@{start or 'x'}-{n}", n + 1
        series = Series(library_id=library.id, key=new_key, name=name, year=start)
        db.add(series)
        db.flush()
    if target is not None and target[0] in ("owner_year", "own_year", "owner_own_year") and not manual \
            and not (target[0] == "own_year" and holds_issues(db, series)):
        # the user's start year: nothing moves it later; "own_year" is the run rule's own series (0.45), never
        # over the user's lock (``series_rules.lock_year``); 1.3: a run of issues the editions joined keeps its year
        series_rules.lock_year(series, target[1], series_rules.RULE if target[0] == "own_year" else series_rules.OWNER)
    fill_series_publisher(db, comic, series)
    if comic.year and series_rules.year_free(series) \
            and (series.year is None or (comic.year < series.year and not series.cv_volume_id)):
        series.year = comic.year  # the run's year = its first volume (ComicVine's start year once linked)
    if comic.cv_volume_id and not series.cv_volume_id \
            and not (one_book if one_book is not None else cached_one_book(db, comic)) \
            and not series_rules.merged(db, series):
        series.cv_volume_id = comic.cv_volume_id
        from .comicvine import cached_volume_start_year

        if series_rules.year_free(series) and annual_year(comic, library) is None:  # 0.44: never over a locked
            # start year; 1.3: an annual's series keeps its own year (the volume's start is the first annual's)
            series.year = cached_volume_start_year(db, comic.cv_volume_id) or series.year
    if series.cv_volume_id and series_rules.wants_description(series):
        from .comicvine import cached_series_summary

        series.description = cached_series_summary(db, series.cv_volume_id) or None  # e.g. leaving the Dump
    comic.series_id = series.id
    return {name: [value, getattr(series, name)] for name, value in had.items() if getattr(series, name) != value}


def cleanup_empty_series(db: Session) -> None:
    """Removes series without comics. 0.29: a series that still has variant covers is kept; when its comics went to
    another series (a rename, another library), the variant covers follow them there first (services/variants.py,
    database only: the files follow on the next tidy-up or move of that series). 0.90: the user's notes of a removed
    series go where its comics went, else they are orphaned (``own_files.rehome_empty_series``, database only)."""
    from ..models import VariantCover
    from .variants import rehome

    from . import dump_cache

    rehome(db)
    used = select(Comic.series_id).where(Comic.series_id.is_not(None)).distinct()
    kept = select(VariantCover.series_id).distinct()
    empty = db.execute(select(Series.id, Series.key).where(Series.id.not_in(used), Series.id.not_in(kept))).all()
    if empty:  # 0.42: by id, naming their keys, so the Dump list regroups only those series' files
        from .own_files import rehome_empty_series

        rehome_empty_series(db, [r[0] for r in empty])  # 0.90: their notes follow their comics (or are orphaned)
        db.execute(delete(Series).where(Series.id.in_([r[0] for r in empty]))
                   .execution_options(**dump_cache.described(keys=[r[1] for r in empty])))


BOOK_AI_WAIT = "ai_wait"  # 0.29: a book filled from its file name, waiting for the AI (retried until it answers)


def book_source(db: Session) -> str:
    """How books are filled (setting ``book_source``, 0.46: was ``metadata_source`` "book"): "filename_ai"
    (default: the file name, then the AI) or "filename" (the file name and the book's own metadata only)."""
    value = settings_store.get_setting(db, "book_source")
    return value if value in settings_store.BOOK_SOURCES else "filename_ai"


def settle_book_meta(db: Session, comic: Comic, library: Library) -> None:
    """Nothing in a Books library goes to ComicVine (0.28), so a file landing there (scan, accept, move, restore)
    never waits for it ("pending"/"error"). 0.29 (books by name and AI): a book (its main file) waits for
    the AI instead ("ai_wait", filled by the ai_fill job, tried again while no AI answers) unless the setting says
    file name only; its other formats share the book's result, attachments are never asked: "skipped".
    Idempotent."""
    if library.kind != KIND_BOOK or library.is_dump or comic.meta_status not in ("pending", "error"):
        return
    main = not comic.book_id and comic.file_role != "attachment" and comic.format != "attachment"
    comic.meta_status = BOOK_AI_WAIT if main and book_source(db) == "filename_ai" else "skipped"


def settle_books_meta(db: Session) -> int:
    """Startup pass (every start, idempotent): every file in a Books library still waiting for ComicVine
    ("pending"/"error": every format of a book and its attachments) gets its Books status (``settle_book_meta``).
    Returns how many changed."""
    lib_ids = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))
    rows = list(db.scalars(select(Comic).where(Comic.library_id.in_(lib_ids),
                                               Comic.meta_status.in_(("pending", "error")))))
    for comic in rows:
        settle_book_meta(db, comic, comic.library)
    if rows:
        db.flush()
        log.info("Books: %d files were still waiting for ComicVine metadata; settled", len(rows))
    return len(rows)


def default_direction(library: Library, comic: Comic) -> str:
    """The direction of a comic nobody chose one for: a manga library's is right to left, unless the file itself
    says it reads left to right (services/reading_direction.py)."""
    return "rtl" if library.kind == KIND_MANGA and comic.file_direction != "ltr" else "ltr"


def existing_folder(parent: Path, *names: str) -> Path | None:
    """A folder under `parent` called like one of `names`, whatever the case ("books", "Books", "BOOKS").
    When several exist, the first of `names` wins (callers give the default name first), so the answer does not
    depend on the order the filesystem lists them in; case variants of one name are taken in sorted order."""
    wanted = {n.lower() for n in names}
    found: dict[str, Path] = {}
    try:
        for entry in sorted(parent.iterdir(), key=lambda e: e.name):
            key = entry.name.lower()
            if key in wanted and key not in found and entry.is_dir():
                found[key] = entry
    except OSError:
        pass
    return next((found[n.lower()] for n in names if n.lower() in found), None)


DUMP_HINTS = {  # the Dump's kind folders made at startup, and the names that already count as each (any case)
    "Manga": ("manga",), "Artbooks": ("artbooks", "artbook"), "Books": ("books", "book"),
    "Audiobooks": ("audiobooks", "audiobook", "audiobooki"),  # = audiobooks.DUMP_FOLDERS
    "Videos": ("videos", "video", "filmy", "wideo"),  # = videos.DUMP_FOLDERS
    "Magazines": ("magazines", "magazine", "magazyny", "czasopisma", "gazety"),  # = magazines.DUMP_FOLDERS
}


# the Dump folders of the optional kinds: made only while a library of the kind exists (or the wizard creates one)
OPTIONAL_DUMP_HINTS = {  # name: (library kind, names that already count as it)
    "Podcasts": ("podcast", ("podcasts", "podcast", "podcasty")),  # = podcasts.DUMP_FOLDERS
}


def missing_dump_hints(dump_path: Path, kinds: Iterable[str] = ()) -> list[Path]:
    """The Dump's kind folders to make: none for a kind whose folder exists under any of its names ("Audiobooki" is
    the Audiobooks folder: no empty "Audiobooks" beside it). An optional kind's folder only when ``kinds`` (the
    library kinds of the install) has it."""
    kinds = set(kinds)
    out = [dump_path / name for name, aliases in DUMP_HINTS.items() if not existing_folder(dump_path, *aliases)]
    return out + [dump_path / name for name, (kind, aliases) in OPTIONAL_DUMP_HINTS.items()
                  if kind in kinds and not existing_folder(dump_path, *aliases)]


def add_books_library(db: Session, path: Path) -> bool:
    """Installs made before e-books existed get a "Books" library next to Comics/Manga/Artbooks (one-time pass).
    A folder the user made already (books, Books, ebooks, e-books) is used as it is instead of a new one.
    Nothing is added when a book library exists already or the folder belongs to another library."""
    if db.scalar(select(Library.id).where(Library.kind == KIND_BOOK).limit(1)) is not None:
        return False
    path = existing_folder(path.parent, path.name, "books", "ebooks", "e-books") or path
    if db.scalar(select(Library.id).where(Library.path == str(path)).limit(1)) is not None:
        return False
    last = db.scalar(select(func.max(Library.sort_order)).where(Library.is_dump.is_(False))) or 0
    db.add(Library(name="Books", path=str(path), kind=KIND_BOOK, sort_order=last + 1))
    db.flush()
    return True


def add_audiobooks_library(db: Session, path: Path) -> bool:
    """Installs made before audiobooks get an "Audiobooks" library (one-time pass, like Books).
    A folder the user made already (audiobooks, Audiobooki, audio books) is used as it is; nothing is added when an
    audiobook library exists or the folder belongs to another library. The folder itself is made at startup with
    the other library folders (``main.bootstrap``)."""
    from ..models import KIND_AUDIOBOOK

    if db.scalar(select(Library.id).where(Library.kind == KIND_AUDIOBOOK).limit(1)) is not None:
        return False
    path = existing_folder(path.parent, path.name, "audiobooks", "audiobooki", "audio books") or path
    if db.scalar(select(Library.id).where(Library.path == str(path)).limit(1)) is not None:
        return False
    last = db.scalar(select(func.max(Library.sort_order)).where(Library.is_dump.is_(False))) or 0
    db.add(Library(name="Audiobooks", path=str(path), kind=KIND_AUDIOBOOK, sort_order=last + 1))
    db.flush()
    return True


def add_videos_library(db: Session, path: Path) -> bool:
    """Installs made before training videos get a "Videos" library (one-time pass, like
    Audiobooks). A folder the user made already (videos, Filmy, ...) is used as it is; nothing is added when a video
    library exists or the folder belongs to another library."""
    from ..models import KIND_VIDEO

    if db.scalar(select(Library.id).where(Library.kind == KIND_VIDEO).limit(1)) is not None:
        return False
    path = existing_folder(path.parent, path.name, "videos", "video", "filmy", "wideo") or path
    if db.scalar(select(Library.id).where(Library.path == str(path)).limit(1)) is not None:
        return False
    last = db.scalar(select(func.max(Library.sort_order)).where(Library.is_dump.is_(False))) or 0
    db.add(Library(name="Videos", path=str(path), kind=KIND_VIDEO, sort_order=last + 1))
    db.flush()
    return True


def disabled_library_ids():
    """Subquery: libraries switched off in the admin panel (hidden everywhere, not scanned or watched)."""
    return select(Library.id).where(Library.enabled.is_(False))


def hidden_library_ids():
    """Subquery: libraries whose comics stay out of lists, shelves and OPDS — the Dump and the switched-off ones."""
    return select(Library.id).where(or_(Library.is_dump.is_(True), Library.enabled.is_(False)))


def looks_like_manga(db: Session, comic: Comic, library: Library | None = None) -> bool:
    """Manga signals for a comic in Dump: the Dump/Manga folder, what its ComicInfo.xml says ("Manga: Yes", right-to-left
    pages), a "manga" tag, a publisher of manga only, a name that says it (``kind_evidence.manga_name``: "(Manga)",
    Japanese, Korean). A direction the app itself gave the file (``read_as_manga``) is the result of an earlier
    proposal, no signal."""
    from . import kind_evidence

    dump = library or comic.library
    try:
        rel = Path(comic.path).relative_to(dump.path).parts
        if len(rel) > 1 and rel[0].lower() == "manga":
            return True
    except ValueError:
        pass
    known = kind_evidence.stored(comic)
    if comic.reading_direction == "rtl" and (READ_AS_MANGA not in known or "reading_direction" in locked_fields(comic)):
        return True
    if known.get(COMICINFO_MANGA) or any(t.name.lower() == "manga" for t in comic.tags):
        return True
    return kind_evidence.manga_name(comic) or kind_evidence.manga_publisher(db, comic.publisher_name)


# keys of ``Comic.kind_votes_json``: the format a Dump file had before the app read it as a manga ("": the same one),
# and "Manga: Yes" in its ComicInfo.xml
READ_AS_MANGA = "read_as_manga"
COMICINFO_MANGA = "comicinfo_manga"


def read_as_manga(comic: Comic, *, volume: bool = False) -> None:
    """The app takes the comic for a manga: it reads right to left and (``volume``) a TPB is a tankobon volume. Never
    over the user's choice. What it was before is kept, so ``forget_manga`` can take it back."""
    from . import kind_evidence

    locked = locked_fields(comic)
    if comic.reading_direction == "rtl" or comic.file_direction == "ltr" or "reading_direction" in locked:
        return
    comic.reading_direction = "rtl"
    before = ""
    if volume and comic.format == FMT_TPB and "format" not in locked:
        before, comic.format = comic.format, FMT_MANGA
    if comic.library is not None and comic.library.is_dump:
        kind_evidence.store(comic, **{READ_AS_MANGA: before})


def forget_manga(db: Session, comic: Comic) -> None:
    """Before a Dump file is proposed again: what ``read_as_manga`` set for an earlier proposal is taken back when
    nothing about the file says manga any more (the AI's answer, the ComicVine link or the name it followed changed)."""
    from . import kind_evidence

    before = kind_evidence.stored(comic).get(READ_AS_MANGA)
    locked = locked_fields(comic)
    if before is None or "reading_direction" in locked or looks_like_manga(db, comic):
        return
    comic.reading_direction = "ltr"
    if before and comic.format == FMT_MANGA and "format" not in locked:
        comic.format = before
    kind_evidence.store(comic, **{READ_AS_MANGA: None})


def detect_dump_manga(db: Session, comic: Comic, library: Library) -> bool:
    """A manga waiting in Dump reads right to left already, as it will in the Manga library. Only turns
    left to right into right to left, never over a direction the user chose or the file states. True when it
    changed."""
    if not library.is_dump or comic.reading_direction == "rtl" or comic.file_direction == "ltr" \
            or "reading_direction" in locked_fields(comic):
        return False
    if not looks_like_manga(db, comic, library):
        return False
    read_as_manga(comic, volume=True)  # a tankobon volume, not a TPB
    return True


def manga_like(comic: Comic, library: Library) -> bool:
    return library.kind == KIND_MANGA or comic.reading_direction == "rtl"


def _manga_rows():
    manga = select(Library.id).where(Library.kind == KIND_MANGA)
    return or_(Comic.reading_direction == "rtl", Comic.library_id.in_(manga))


def fill_authors_from_cached_volumes(db: Session) -> int:
    """One-time pass (database and ComicVine cache only, no API calls): manga matched to a ComicVine volume
    before the app read the volume's people get its authors, so the series shows who made it."""
    from ..models import CvCache
    from .comicvine import cached_volume_payload, volume_authors, volume_cache_key

    comics = list(db.scalars(select(Comic).where(
        Comic.cv_volume_id.is_not(None), _manga_rows(),
        or_(Comic.creators_json.is_(None), Comic.creators_json.in_(("", "{}"))))))
    keys = {volume_cache_key(v): v for v in {c.cv_volume_id for c in comics}}
    authors = {
        keys[row.key]: volume_authors(cached_volume_payload(row) or {})
        for row in db.scalars(select(CvCache).where(CvCache.key.in_(keys)))
    }
    filled = 0
    for comic in comics:
        if authors.get(comic.cv_volume_id) and "creators" not in locked_fields(comic):
            comic.creators_json = json.dumps({"author": authors[comic.cv_volume_id]}, ensure_ascii=False)
            filled += 1
    if filled:
        log.info("%d comics got their authors from cached ComicVine volumes", filled)
    return filled


def drop_volume_authors_outside_manga(db: Session) -> int:
    """One-time pass: an earlier build took a ComicVine volume's busiest "people" as the author of every comic;
    for a Western run those are often letterers or editors. Only manga keep them (names typed by hand stay).
    The sidecars of the changed comics are rewritten, or a rescan would bring the names back."""
    books = select(Library.id).where(Library.kind == KIND_BOOK)  # e-books have real authors from their files
    comics = list(db.scalars(select(Comic).where(
        Comic.creators_json.like('%"author"%'), ~_manga_rows(), Comic.format != "book", Comic.library_id.not_in(books),
        func.instr(func.coalesce(Comic.locked_fields_json, ""), '"creators"') == 0)))
    for comic in comics:
        creators = json.loads(comic.creators_json or "{}")
        creators.pop("author", None)
        comic.creators_json = json.dumps(creators, ensure_ascii=False)
    db.flush()
    for comic in comics:
        save_sidecar(db, comic)
    if comics:
        log.info("%d comics: volume people dropped as authors (not manga)", len(comics))
    return len(comics)


def clear_placeholder_numbers(db: Session) -> int:
    """One-time pass (database only): numbers like "[nn]" and ComicVine ids as <Volume> taken from a release
    group's ComicInfo.xml before the app knew them. Hand-edited values stay; Dump proposals are cleaned too."""
    from ..models import OrganizeItem

    fixed = 0
    # SQL picks the few candidates (a placeholder has a bracket or n/x/#/?); real_number decides
    suspects = or_(*(Comic.number.like(f"%{ch}%") for ch in "[({<nx#?"), Comic.volume > 2100)
    for comic in db.scalars(select(Comic).where(suspects)):
        locked = locked_fields(comic)
        changed = False
        if comic.number and real_number(comic.number) is None and "number" not in locked:
            comic.number, comic.number_value, comic.number_kind = None, None, "none"
            changed = True
        if comic.volume is not None and real_volume(comic.volume) is None and "volume" not in locked:
            comic.volume = None
            changed = True
        fixed += changed
    for item in db.scalars(select(OrganizeItem).where(OrganizeItem.number.is_not(None))):
        if real_number(item.number) is None:
            item.number = None
    if fixed:
        log.info("%d comics: placeholder number or volume (e.g. \"[nn]\") cleared", fixed)
    return fixed


def fix_dump_manga_direction(db: Session) -> int:
    """Startup pass (database only) for manga that reached Dump before it detected them."""
    fixed = 0
    for library in db.scalars(select(Library).where(Library.is_dump.is_(True))):
        query = select(Comic).where(Comic.library_id == library.id, Comic.reading_direction != "rtl")
        fixed += sum(detect_dump_manga(db, comic, library) for comic in db.scalars(query))
    if fixed:
        log.info("%d manga in Dump set to right-to-left", fixed)
    return fixed


def apply_cv(db: Session, comic: Comic, meta: CvMetadata, library: Library, *, overwrite: bool = True) -> None:
    """Applies a ComicVine match. ``overwrite=False`` (automatic matches without the ``cv_overwrite``
    consent) keeps every value the files provided and only fills blanks; links, description,
    creators and tags are always added. Locked (hand-edited) fields are never touched."""
    comic.cv_issue_id = meta.cv_issue_id
    comic.cv_volume_id = meta.cv_volume_id
    comic.cv_url = meta.cv_url
    comic.meta_status = meta.status
    comic.meta_source = "comicvine"
    fill = not overwrite
    own_number = keeps_own_volume_number(comic, meta)
    one_book = one_book_volume(comic, meta.volume_issue_count) or own_number is not None
    if meta.series:
        # ComicVine keeps omnibuses in volumes of their own ("X Omnibus"): the series is "X", next to its TPBs.
        # A one-book ComicVine series is named after the book ("X Epic Collection: <title>"): only fills a blank.
        set_if_unlocked(comic, "series_name", clean_cv_series(meta.series), only_if_empty=fill or one_book)
    if own_number is not None:
        # 0.42: the book's own volume number stays (and comes back after an older version took ComicVine's #1)
        if "number" not in locked_fields(comic) and (
                not comic.number or number_value(comic.number) == number_value(str(meta.number))):
            set_if_unlocked(comic, "number", own_number)
    elif meta.status == "matched":
        set_if_unlocked(comic, "number", meta.number, only_if_empty=fill)
    if meta.status == "matched":
        if not repeats_number(meta.title, meta.number or comic.number, clean_cv_series(meta.series)):
            set_if_unlocked(comic, "title", meta.title, only_if_empty=fill)  # "Volume 4" is no title
        set_if_unlocked(comic, "year", meta.year, only_if_empty=fill)
        set_if_unlocked(comic, "month", meta.month, only_if_empty=fill)
    else:
        set_if_unlocked(comic, "year", meta.volume_start_year, only_if_empty=True)
    set_if_unlocked(comic, "publisher_name", meta.publisher, only_if_empty=fill)
    if comic.summary and comic.summary in meta.series_texts and "summary" not in locked_fields(comic):
        comic.summary = None  # the series text copied by older versions: not this comic's description
    set_if_unlocked(comic, "summary", meta.summary, only_if_empty=fill)
    from .authors import one_each

    if meta.creators and "creators" not in locked_fields(comic):
        creators = json.loads(comic.creators_json or "{}")
        for role, names in meta.creators.items():
            creators[role] = one_each((creators.get(role) or []) + names)
        comic.creators_json = json.dumps(creators, ensure_ascii=False)
    if meta.volume_authors and manga_like(comic, library) and "creators" not in locked_fields(comic):
        # ComicVine lists a volume's people without roles; for a manga the busiest ones are the author
        creators = json.loads(comic.creators_json or "{}")
        creators["author"] = one_each((creators.get("author") or []) + meta.volume_authors)
        comic.creators_json = json.dumps(creators, ensure_ascii=False)
    set_tags(db, comic, meta.tags, ids=meta.tag_ids)
    if (
        meta.volume_issue_count == 1
        and comic.format == "issue"
        and "format" not in locked_fields(comic)
    ):
        comic.format = "one_shot"
    if comic.format in COLLECTED_FORMATS and comic.collected_status in ("pending", "failed", "na"):
        ranges, sentence = parse_collected(meta.description or "")
        if ranges:
            comic.collected_status = "found"
            comic.collected_json = json.dumps(ranges_to_json(ranges), ensure_ascii=False)
            comic.collected_raw = sentence
            comic.collected_source = "comicvine"
    detect_dump_manga(db, comic, library)  # the match may name a manga publisher
    assign_series(db, comic, library, one_book=one_book)
    if comic.series_id and not one_book:  # a one-book ComicVine series says nothing about the comic's series
        series = db.get(Series, comic.series_id)
        if series is not None and meta.cv_volume_id and not series.cv_volume_id and not series.creative_json \
                and series_rules.name_by(series) == series_rules.OWNER and not series_rules.merged(db, series) \
                and not comic.special and not annual_issue(comic, library):
            series.cv_volume_id = meta.cv_volume_id  # a renamed series gets its first link too (its name and year stay)
        # a series a user named or merged into takes nothing from a volume it is not linked to
        if series is not None and (series.cv_volume_id == meta.cv_volume_id if series.cv_volume_id
                                   else not series_rules.users(series)):
            if meta.volume_issue_count:
                series.cv_issue_count = meta.volume_issue_count  # "complete run" / "series ended" shelf
            if meta.volume_start_year and series_rules.year_free(series) and not (
                    series.year is not None and annual_issue(comic, library)):  # never over a locked or a user's year
                # the run's year, e.g. Deadpool (1997); 1.3: a year series of annuals keeps its year (the volume's
                # start is the first annual's)
                series.year = meta.volume_start_year
            if meta.volume_summary and series_rules.wants_description(series):
                series.description = meta.volume_summary  # "about the series" (an edited or cleared text is kept)


def save_sidecar(db: Session, comic: Comic) -> None:
    if not settings_store.get_setting(db, "write_sidecars"):
        return
    library = comic.library
    sidecar.write(comic, library.kind if not library.is_dump else "dump")


# --- "front line": universe, main characters, main writer ---------------------------------------------------

UNIVERSES = {"marvel": "Marvel Universe", "marvelcomics": "Marvel Universe", "dc": "DC Universe",
             "dccomics": "DC Universe"}  # keys as series_key() writes them
_WORD = re.compile(r"[a-z0-9]{4,}")


def default_universe(series_name: str, publisher: str | None, kind: str) -> str | None:
    """Marvel and DC share one universe each; a manga (and anything else) is its own world."""
    universe = UNIVERSES.get(series_key(publisher or ""))
    if universe:
        return universe
    return series_name if kind == KIND_MANGA else None


def _name_score(character: str, series_name: str) -> int:
    """2 = the series is named after the character ("Batman - ..."), 1 = they share a word ("Sakamoto")."""
    name, title = series_key(character), series_key(series_name)
    if name and title.startswith(name):
        return 2
    return 1 if set(_WORD.findall(character.lower())) & set(_WORD.findall(series_name.lower())) else 0


def main_characters(db: Session, series_name: str, counts: dict[str, int], limit: int = 3) -> list[str]:
    """The heroes to show first: named in the series title, then most frequent in the series, then the best
    known across the library (ComicVine lists every character who appears, in no particular order)."""
    if not counts:
        return []
    known = dict(db.execute(
        select(Tag.name, func.count(comic_tags.c.comic_id)).join(comic_tags, comic_tags.c.tag_id == Tag.id)
        .where(Tag.kind == "character", Tag.name.in_(list(counts))).group_by(Tag.name)).all())
    ranked = sorted(counts, key=lambda n: (-_name_score(n, series_name), -counts[n], -known.get(n, 0), n.lower()))
    return ranked[:limit]


def main_creators(comics: list[Comic], limit: int = 2) -> list[str]:
    counts: Counter = Counter()
    for c in comics:
        creators = json.loads(c.creators_json or "{}")
        counts.update(dict.fromkeys(creators.get("writer") or creators.get("author") or [], 1))
    return [n for n, _ in counts.most_common(limit)]


def front_line(db: Session, series: Series | None, comics: list[Comic], *, series_name: str,
               publisher: str | None, kind: str) -> dict:
    """The few tags worth seeing first (series and comic pages); the rest stay one click away."""
    characters: Counter = Counter()
    for c in comics:
        characters.update(dict.fromkeys((t.name for t in c.tags if t.kind == "character"), 1))
    custom = (series.universe or "").strip() if series else ""
    return {
        "universe": custom or default_universe(series_name, publisher, kind),
        "universe_custom": bool(custom),
        # 0.79: a book series' universe is a link to the universe's books (services/book_universes.py)
        "universe_books": bool(custom) and kind == KIND_BOOK,
        "heroes": main_characters(db, series_name, characters),
        "creators": main_creators(comics),
    }


NO_COMICVINE = "ComicVine does not catalogue books: their metadata comes from the file"


def comicvine_applies(comic: Comic) -> bool:
    """Whether ComicVine may be asked about this comic (0.28: never for books): not for anything in a Books
    library, an e-book or a book's attachment anywhere, or a Dump file the Dump reads as a book. Artbooks (format
    "book" since 0.28) stay as they were: no automatic lookups (NO_COMICVINE_KINDS in the jobs' queries), a match
    by hand allowed (ComicVine lists some art books)."""
    from ..models import FMT_ATTACHMENT, FMT_BOOK, KIND_ARTBOOK, KIND_BOOK

    library = comic.library
    if comic.format == FMT_ATTACHMENT:
        return False
    from .magazines import is_magazine

    if is_magazine(comic):  # a Magazines library or Dump/Magazines: never ComicVine
        return False
    if library is not None and not library.is_dump:
        if library.kind == KIND_BOOK:
            return False
        if library.kind == KIND_ARTBOOK:
            return True
    if comic.format == FMT_BOOK:
        return False
    if library is None or not library.is_dump:
        return True
    from .scanner import content_kind

    return content_kind(library, Path(comic.path)) != KIND_BOOK
