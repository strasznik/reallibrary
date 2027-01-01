import json
import logging
import math
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session, load_only, selectinload

from ..db import get_db
from ..models import (
    COLLECTED_FORMATS,
    KIND_BOOK,
    KIND_COMIC,
    KIND_MAGAZINE,
    KIND_MANGA,
    Comic,
    Library,
    Publisher,
    ReadProgress,
    Series,
    Tag,
    TagSuggestion,
    User,
    comic_tags,
    list_load,
    utcnow,
    series_page_load,
)
from ..security import current_user, require_admin
from ..services.comicvine import ComicVine, ComicVineError
from ..services.coverage import edition_label, issue_notes, series_coverage
from ..services.db_statistics import of_libraries
from ..services.filename_parser import natural_key, normalize_number, number_value
from ..services.library import disabled_library_ids, front_line, hidden_library_ids
from ..settings_store import get_setting, provider_chain, set_setting
from ..services import book_pages, book_places, browse_filter, browse_sort, item_search, run_info
from ..services import magazine_order, magazines, series_cover, series_plugins, title_groups, variants
from ..services.missing import missing_numbers
from .common import (
    MAX_ID, comic_summary, cover_url, DbId, dir_exists, file_version, IdList, next_to_read, open_library, PathId, numbering,
    progress_map, series_order, Year,
)

router = APIRouter(prefix="/api", tags=["library"])
log = logging.getLogger(__name__)


def _visible(q: Select) -> Select:
    # other formats and attachments of a book (book_files.py) are listed with the book, never on their own
    return q.where(Comic.missing.is_(False), Comic.book_id.is_(None),
                   Comic.library_id.not_in(disabled_library_ids()))


def library_counts(db: Session) -> dict[str, dict[int, int]]:
    """Items per library as the sidebar shows them, for every library (switched off ones too): ``comics`` (no
    missing files; a book's other formats and attachments count with the book), and the audiobooks, video courses
    podcasts and articles, which are rows of their own (neither missing nor trashed). Admin -> Libraries uses the
    same."""
    from ..models import Article, Audiobook, Podcast, VideoCourse, WatchVideo

    counts = {"comics": dict(db.execute(
        select(Comic.library_id, func.count(Comic.id)).where(Comic.missing.is_(False), Comic.book_id.is_(None))
        .group_by(Comic.library_id)).all())}
    for key, model in (("audiobook", Audiobook), ("video", VideoCourse), ("podcast", Podcast), ("article", Article),
                       ("watch_later", WatchVideo)):
        counts[key] = dict(db.execute(
            select(model.library_id, func.count(model.id)).where(model.missing.is_(False), model.trashed.is_(False))
            .group_by(model.library_id)).all())
    return counts


def library_count(counts: dict[str, dict[int, int]], lib: Library) -> int:
    """The number the sidebar shows next to ``lib`` (``library_counts``)."""
    own = counts.get(lib.kind) if lib.kind in ("audiobook", "video", "podcast", "article", "watch_later") else None
    return counts["comics"].get(lib.id, 0) + (own.get(lib.id, 0) if own is not None else 0)



def _library_caps(library) -> dict:
    from ..services.library_caps import capabilities

    return capabilities(library)

@router.get("/libraries")
def list_libraries(db: Session = Depends(get_db), user: User = Depends(current_user)):
    from ..services.library_caps import capabilities

    all_counts = library_counts(db)
    series_counts = dict(db.execute(select(Series.library_id, func.count(Series.id)).group_by(Series.library_id)).all())
    audio_counts, video_counts, podcast_counts = all_counts["audiobook"], all_counts["video"], all_counts["podcast"]
    q = select(Library).where(Library.enabled.is_(True)).order_by(Library.is_dump, Library.sort_order, Library.id)
    libs = db.scalars(q if user.is_admin else q.where(Library.is_dump.is_(False)))
    return [
        {
            "id": lib.id, "name": lib.name, "kind": lib.kind, "is_dump": lib.is_dump,
            "path": lib.path if user.is_admin else None,
            "comic_count": library_count(all_counts, lib),
            "series_count": series_counts.get(lib.id, 0),
            **({"audiobook_count": audio_counts.get(lib.id, 0)} if lib.is_dump or lib.kind == "audiobook" else {}),
            **({"video_count": video_counts.get(lib.id, 0)} if lib.is_dump or lib.kind == "video" else {}),
            **({"podcast_count": podcast_counts.get(lib.id, 0)} if lib.is_dump or lib.kind == "podcast" else {}),
            "exists": dir_exists(lib.path),
            # what may change its files (services/library_caps.py): an in-place library hides those actions
            "mode": lib.mode or "managed",
            "capabilities": capabilities(lib),
        }
        for lib in libs
    ]


@router.get("/libraries/{library_id}/publishers")
def list_publishers(library_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not user.is_admin and not open_library(db.get(Library, library_id)):
        raise HTTPException(404, "Library not found")
    rows = db.execute(
        select(Series.publisher_id, func.count(func.distinct(Series.id)), func.count(Comic.id), func.max(Comic.id))
        .join(Comic, Comic.series_id == Series.id)
        .where(Series.library_id == library_id, Comic.missing.is_(False))
        .group_by(Series.publisher_id)
    ).all()
    names = {p.id: p.name for p in db.scalars(select(Publisher))}
    out = []
    for pub_id, series_count, comic_count, sample_id in rows:
        sample = db.get(Comic, sample_id)
        out.append({
            "id": pub_id or 0,
            "name": names.get(pub_id, "Unknown publisher") if pub_id else "Unknown publisher",
            "series_count": series_count,
            "comic_count": comic_count,
            "cover_url": cover_url(sample) if sample else None,
        })
    return sorted(out, key=lambda p: (p["id"] == 0, p["name"].lower()))


def _main_creators(c: Comic) -> list[str]:
    creators = json.loads(c.creators_json or "{}")
    return creators.get("writer") or creators.get("author") or []


def _series_comics(db: Session, series_ids: list[int], *extra, tag: str | None = None,
                   language: str | None = None) -> dict[int, list[Comic]]:
    """The listed comics of these series (``_visible``), by series: summary columns only (``list_load``). ``tag``,
    ``language``: only the comics these filters show."""
    by_series: dict[int, list[Comic]] = defaultdict(list)
    for chunk in range(0, len(series_ids), 900):
        ids = series_ids[chunk: chunk + 900]
        rows = _visible(select(Comic).options(*list_load(*extra)).where(Comic.series_id.in_(ids)))
        for c in db.scalars(browse_filter.narrowed(rows, tag, language)):
            by_series[c.series_id].append(c)
    return by_series


# what a series card reads of a comic (``_series_payload``, ``series_order``,
# ``next_to_read``, ``cover_url``, ``new_since_finished``). ``GET /series`` loads these columns as plain rows instead
# of ORM objects: the ORM load of every comic of a library was most of the answer in a large library
CARD_COLS = (Comic.id, Comic.series_id, Comic.library_id, Comic.number, Comic.number_value, Comic.number_last,
             Comic.volume, Comic.year, Comic.month, Comic.format, Comic.cover_page, Comic.file_mtime, Comic.added_at,
             Comic.language, Comic.file_name, Comic.creators_json, Comic.cv_volume_id, Comic.cover_source,
             Comic.special, Comic.locked_fields_json)  # a locked volume year is part of an issue's numbering (common.run_of)
# what the map of a series' numbers reads besides (``coverage.series_coverage`` of the Home shelf "finish")
COVERAGE_COLS = (Comic.title, Comic.collected_status, Comic.collected_json)


class _CardComic:
    """A comic as the series card reads it (``CARD_COLS`` plus its library, shared per library; ``COVERAGE_COLS`` where
    asked for)."""

    __slots__ = tuple(c.key for c in (*CARD_COLS, *COVERAGE_COLS)) + ("library",)

    def __init__(self, row, library) -> None:
        for name, value in zip(self.__slots__, row):
            setattr(self, name, value)
        self.library = library


def _series_card_comics(db: Session, series_ids: list[int], tag: str | None = None, language: str | None = None,
                        extra: tuple = ()) -> dict[int, list[_CardComic]]:
    """``_series_comics`` for the series cards: the same comics, ``CARD_COLS`` (and ``extra``: ``COVERAGE_COLS``) only, as
    plain rows."""
    by_series: dict[int, list[_CardComic]] = defaultdict(list)
    libraries: dict[int, Library | None] = {}
    for chunk in range(0, len(series_ids), 900):
        ids = series_ids[chunk: chunk + 900]
        rows = _visible(select(*CARD_COLS, *extra).where(Comic.series_id.in_(ids)))
        for row in db.execute(browse_filter.narrowed(rows, tag, language)):
            lib_id = row.library_id
            if lib_id not in libraries:
                libraries[lib_id] = db.get(Library, lib_id)
            by_series[row.series_id].append(_CardComic(row, libraries[lib_id]))
    return by_series


def _series_payload(db: Session, user: User, series_list: list[Series],
                    comics_by_series: dict[int, list[Comic]] | None = None) -> list[dict]:
    """Series cards. ``comics_by_series``: the series' listed comics when the caller loaded them already (the
    Home shelves: one load, not two)."""
    if not series_list:
        return []
    if comics_by_series is None:
        comics_by_series = _series_comics(db, [s.id for s in series_list])
    all_ids = [c.id for cs in comics_by_series.values() for c in cs]
    progress = book_places.of_books(db, user.id, all_ids)
    from ..models import Publisher

    # 0.45: the publishers' names in one query, not one lazy load per series card
    wanted = {s.publisher_id for s in series_list if s.publisher_id}
    publishers = dict(db.execute(select(Publisher.id, Publisher.name).where(Publisher.id.in_(wanted))).all()) \
        if wanted else {}
    from ..services.series_brief import same_labels

    clash = same_labels(db, series_list)  # 0.46: two series shown as one "Name (year)": the card adds " · #id"
    noted = _noted(db, user, "series", [s.id for s in series_list])  # 0.90: the user's notes (database only)
    from ..services import series_years

    libs_kind = dict(db.execute(select(Library.id, Library.kind)).all())
    out = []
    for s in series_list:
        comics = series_order(comics_by_series.get(s.id, []))
        if not comics:
            continue
        nxt = next_to_read(comics, progress)
        read = sum(1 for c in comics if progress.get(c.id) and progress[c.id].completed)
        last_read = max((progress[c.id].updated_at for c in comics if c.id in progress), default=None)
        formats = sorted({c.format for c in comics})
        writers = Counter(w for c in comics for w in _main_creators(c))
        languages = sorted({c.language for c in comics if c.language})
        new_count = new_since_finished(comics, progress)
        out.append({
            "id": s.id,
            "name": s.name,
            "library_id": s.library_id,
            "publisher": publishers.get(s.publisher_id) if s.publisher_id else None,
            "publisher_id": s.publisher_id or 0,
            "year": s.year,
            # 1.3: "1995–2001" / "2019–ongoing" (services/series_years.py, the card rows only)
            **series_years.span(s.year, [c.year for c in comics], libs_kind.get(s.library_id)),
            "same_label": s.id in clash,
            "count": len(comics),
            # specials among them: a magazine's card says "12 issues, 3 specials"
            "special_count": sum(1 for c in comics if c.special),
            "read_count": read,
            "in_progress": any(progress.get(c.id) and not progress[c.id].completed and progress[c.id].page > 0
                               for c in comics),
            "formats": formats,
            "languages": languages,
            # who writes it: tells apart series of one name ("Doctor Strange" by Donny Cates or by Mark Waid)
            "writers": [n for n, _ in writers.most_common(2)],
            # the newest release in the series (year, month); the sorts use the series' start year since 0.54
            "latest_release": max(((c.year or 0) * 100 + (c.month or 0) for c in comics), default=0),
            # 0.76: the cover the user chose for the series (services/series_cover.py), else the first item's
            "cover_url": cover_url(series_cover.cover_item(s, comics)),
            "next_comic_id": nxt.id if nxt else None,
            "last_added": max(c.added_at for c in comics).isoformat() + "Z",
            "last_read": last_read.isoformat() + "Z" if last_read else None,
            # the user had read the whole series, then new volumes came: the "NEW" badge on the series card
            "new_count": new_count,
            "has_notes": s.id in noted,
        })
    return out


def _noted(db: Session, user: User, kind: str, ids: list[int]) -> set[int]:
    """0.90: the ids with the user's notes or own files (admins only: the notes are theirs; database only)."""
    if not user.is_admin or not ids:
        return set()
    from ..services import own_files

    return own_files.noted_ids(db, kind, ids)


def new_since_finished(comics: list[Comic], progress: dict) -> int:
    """Comics added after the user finished the series (every comic there was then is read) and not opened since.
    0 for a series never finished: never started, or still being read (nothing to tell apart as new)."""
    def finished_at(c: Comic):
        p = progress.get(c.id)
        return (p.completed_at or p.updated_at) if p is not None and p.completed else None

    done = [t for c in comics if (t := finished_at(c)) is not None]
    if not done:
        return 0
    last = max(done)
    earlier = [c for c in comics if c.added_at is not None and c.added_at <= last]
    if any(finished_at(c) is None for c in earlier):
        return 0  # something from before was left unread: a series still being read
    return sum(1 for c in comics if c.added_at is not None and c.added_at > last and c.id not in progress)


def _author_clause(columns, author_id: int):
    """0.56: rows of books linked to this author (``book_authors``)."""
    from ..models import BookAuthor

    return columns.where(Comic.id.in_(select(BookAuthor.comic_id).where(BookAuthor.author_id == author_id)))


def _shelf_ids(db: Session, user: User, shelf: str) -> list[int]:
    """0.56: the book ids on the user's shelf (services/shelves.py); an unknown shelf: 404."""
    from ..services.shelves import ids_on

    ids = ids_on(db, user.id, shelf.strip())
    if ids is None:
        raise HTTPException(404, "Shelf not found")
    return sorted(ids)


# a comma-separated list of library kinds ("comic,manga"): Home's search results show comics and manga apart
KindList = Annotated[str | None, Query(pattern=r"^[a-z_]{1,16}(,[a-z_]{1,16}){0,15}$")]


def _kind_ids(kind: str):
    """The ids of the libraries of these kinds (a subquery; the database only)."""
    return select(Library.id).where(Library.kind.in_(kind.split(",")))


def _book_type_clause(columns, book_type: str):
    """0.53: rows of books (their own rows) of ``book_type``, or without a type for "none"."""
    from ..services.book_types import books_query

    ids = books_query().with_only_columns(Comic.id)
    q = columns.where(Comic.id.in_(ids))
    return q.where(Comic.book_type.is_(None)) if book_type == "none" else q.where(Comic.book_type == book_type)


@router.get("/series")
def list_series(
    library_id: int | None = None,
    publisher_id: int | None = None,
    q: str | None = None,
    sort: str = "name",
    status: str | None = None,
    book_type: str | None = None,  # 0.53: series holding a book of that type ("none": a book without one)
    author_id: int | None = None,  # 0.56: series holding a book of that author (services/book_authors.py)
    shelf: str | None = None,  # 0.56: series holding a book on the user's shelf (a status or an own shelf's id)
    format: str | None = None,  # 0.58: series holding a comic of that format ("omnibus", "story_arc", ...)
    universe: str | None = None,  # 0.79: series of that universe (books; services/book_universes.py)
    kind: KindList = None,  # series of libraries of these kinds ("comic,manga")
    tag: str | None = None,  # series holding a comic of that tag; the card is about those comics only (counts, cover)
    language: str | None = None,  # the same for a language ("unknown": without one)
    title: str | None = None,  # the series of one character or title (``GET /titles``, services/title_groups.py)
    similar: bool = False,  # nothing matches ``q``: the series that resemble it, each with ``"similar": true``
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    items = _list_series(db, user, library_id=library_id, publisher_id=publisher_id, q=q, sort=sort, status=status,
                         book_type=book_type, author_id=author_id, shelf=shelf, format=format, universe=universe,
                         kind=kind, similar=similar, tag=tag, language=language)
    return title_groups.members(db, items, title) if title else items


@router.get("/titles")
def list_titles(
    library_id: int | None = None,
    publisher_id: int | None = None,
    q: str | None = None,
    sort: str = "name",
    status: str | None = None,
    format: str | None = None,
    kind: KindList = None,
    tag: str | None = None,
    language: str | None = None,
    similar: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """The library by character and title: the series of ``GET /series`` with the same filters, grouped."""
    items = _list_series(db, user, library_id=library_id, publisher_id=publisher_id, q=q, sort=sort, status=status,
                         format=format, kind=kind, similar=similar, tag=tag, language=language)
    return title_groups.cards(db, items, sort, browse_sort.ignores_articles(db))


def _list_series(db: Session, user: User, *, library_id: int | None = None, publisher_id: int | None = None,
                 q: str | None = None, sort: str = "name", status: str | None = None, book_type: str | None = None,
                 author_id: int | None = None, shelf: str | None = None, format: str | None = None,
                 light: bool = True, universe: str | None = None, kind: str | None = None,
                 similar: bool = False, tag: str | None = None, language: str | None = None) -> list[dict]:
    """``GET /series``. ``light``: the series and their comics with the card's columns only; False: whole
    ORM rows, as before (kept for the test that compares the two). ``tag``, ``language``: the cards are about the
    comics these filters show, as in the covers layout; ``count_all`` is what the series holds without them."""
    query = select(Series)
    if light:
        query = query.options(load_only(Series.id, Series.name, Series.library_id, Series.publisher_id, Series.year,
                                        Series.cover_comic_id))
    if not user.is_admin:
        query = query.where(Series.library_id.not_in(hidden_library_ids()))
    narrow = bool((tag and tag.strip()) or language)
    if format:
        of_format = select(Comic.series_id).where(
            Comic.format.in_(format.split(",")), Comic.trashed.is_(False), Comic.series_id.is_not(None))
        query = query.where(Series.id.in_(browse_filter.narrowed(of_format, tag, language)))
    if narrow:
        query = query.where(Series.id.in_(browse_filter.narrowed(
            _visible(select(Comic.series_id).where(Comic.series_id.is_not(None))), tag, language)))
    if shelf:
        query = query.where(Series.id.in_(select(Comic.series_id).where(Comic.id.in_(_shelf_ids(db, user, shelf)))))
    if book_type:
        query = query.where(Series.id.in_(_book_type_clause(select(Comic.series_id), book_type)))
    if author_id:
        query = query.where(Series.id.in_(_author_clause(select(Comic.series_id), author_id)))
    if universe and universe.strip():
        query = query.where(Series.universe == universe.strip())
    if library_id:
        query = query.where(Series.library_id == library_id)
    if kind:
        query = query.where(Series.library_id.in_(_kind_ids(kind)))
    if publisher_id is not None:
        query = query.where(Series.publisher_id.is_(None) if publisher_id == 0 else Series.publisher_id == publisher_id)
    found = item_search.find(db, q, _searched(library_id), similar=similar) if q and q.strip() else None
    if found is not None:
        query = query.where(item_search.id_in(Series.id, found.series))
    series_list = list(db.scalars(query))
    comics = (_series_card_comics if light else _series_comics)(db, [s.id for s in series_list], tag=tag, language=language)
    items = _series_payload(db, user, series_list, comics)
    if narrow:
        whole = dict(db.execute(_visible(select(Comic.series_id, func.count(Comic.id))).group_by(Comic.series_id)).all())
        for item in items:
            item["count_all"] = whole.get(item["id"], item["count"])
    if status and format:
        items = _status_of_format(db, user, items, format.split(","), status, tag, language)
    elif status == "unread":
        items = [s for s in items if s["read_count"] == 0]
    elif status == "reading":
        items = [s for s in items if 0 < s["read_count"] < s["count"] or s["in_progress"]]
    elif status == "read":
        items = [s for s in items if s["read_count"] == s["count"]]
    if found is not None and found.similar:
        for item in items:
            item["similar"] = True
    # 0.54: by the year the series began, then by name; relevance and the release orders: services/browse_sort.py
    return browse_sort.sort_series(items, sort, found.series if found is not None else None,
                                   browse_sort.ignores_articles(db))


def _searched(library_id: int | None) -> set[int] | None:
    """The libraries a search looks in: the one asked for, else every one the user sees. A list limited in another way
    (kind, format, status, ...) shows what of these hits it has: "similar" items only when nothing matches anywhere."""
    return {library_id} if library_id else None


def _status_of_format(db: Session, user: User, items: list[dict], formats: list[str], status: str,
                      tag: str | None = None, language: str | None = None) -> list[dict]:
    """0.60: with a format chosen, the reading status counts the comics of that format only ("unread
    omnibuses": series whose omnibuses are all unread, whatever its issues are)."""
    ids = [s["id"] for s in items]
    if not ids:
        return items
    rows = db.execute(browse_filter.narrowed(select(Comic.id, Comic.series_id).where(
        Comic.series_id.in_(ids), Comic.format.in_(formats), Comic.trashed.is_(False)), tag, language)).all()
    progress = book_places.of_books(db, user.id, [cid for cid, _ in rows])
    per: dict[int, list] = defaultdict(list)
    for cid, sid in rows:
        per[sid].append(progress.get(cid))
    out = []
    for s in items:
        marks = per.get(s["id"], [])
        if not marks:
            continue
        done = sum(1 for p in marks if p and p.completed)
        started = any(p and not p.completed and (p.page or 0) > 0 for p in marks)
        if ((status == "unread" and done == 0)
                or (status == "reading" and (0 < done < len(marks) or started))
                or (status == "read" and done == len(marks))):
            out.append(s)
    return out


def _mixed_runs(db: Session, s: Series) -> bool:
    from ..services import run_split

    return run_split.plan(db, s)["mixed"]


def _brief(s: Series, comics: list[Comic]) -> dict:
    from ..services import series_brief

    return series_brief.from_comics(s, [c for c in comics if c.book_id is None])


def _year_hint(s: Series, comics: list[Comic]) -> dict | None:
    from ..services import series_rules

    hint = series_rules.year_hint(s.year, [(c.number_value, c.year) for c in comics if c.book_id is None])
    return hint | {"hidden": series_rules.year_hint_hidden(s)} if hint else None


def _same_label(db: Session, s: Series) -> set[int]:
    from ..services.series_brief import same_labels

    return same_labels(db, [s])


def _join_runs(db: Session, s: Series) -> dict | None:
    from ..services import run_join

    return run_join.plan(db, s)


def _series_for(db: Session, series_id: int, user: User) -> Series:
    """The series, 404 without one; one of the Dump or of a switched-off library is the administrators'."""
    s = db.get(Series, series_id)
    if s is None or (not user.is_admin and not open_library(s.library)):
        raise HTTPException(404, "Series not found")
    return s


@router.get("/series/{series_id}")
def get_series(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = _series_for(db, series_id, user)
    every = series_order(list(db.scalars(_visible(select(Comic).options(*series_page_load())
                                                  .where(Comic.series_id == s.id)))))
    # 0.29: specials are listed apart and stay out of the numbering (gaps, coverage, "next")
    comics = [c for c in every if not c.special]
    from ..services import quality

    # 0.43: several comics of one number: the best version (stored data only)
    best = quality.mark_versions(comics, magazine_order.version_key(comics)) if s.library.kind == KIND_MAGAZINE \
        else quality.mark_versions(comics)
    specials = [c for c in every if c.special]
    run_of = numbering(comics)  # the numbering an issue belongs to: the missing placeholders land in the right one
    progress = book_places.of_books(db, user.id, [c.id for c in every])
    nxt = next_to_read(comics, progress)
    summary = next((c.summary for c in comics if c.summary), None)
    from ..services import book_universes, creative_runs
    from ..services.coverage import other_titles

    others = other_titles(db, s.library_id, s.name)
    if (creative_volumes := creative_runs.volumes_of(s)):
        from ..services.coverage import creative_coverage

        # one series, several volumes ("2011 #1", "2014 #1"): each numbering is covered on its own
        coverage = creative_coverage(s.name, comics, creative_volumes, others=others)
    else:
        coverage = series_coverage(s.name, comics, magazine=s.library.kind == KIND_MAGAZINE, others=others)
    edition_labels = {c.id: edition_label(c) for c in comics if c.format in COLLECTED_FORMATS}
    notes = issue_notes(coverage, edition_labels)
    coverage.pop("also_in", None)  # the notes above carry it ("also_in" of each comic)
    tag_counts: dict[str, Counter] = defaultdict(Counter)
    if every:
        rows = db.execute(
            select(Tag.kind, Tag.name).join(comic_tags, comic_tags.c.tag_id == Tag.id)
            .where(comic_tags.c.comic_id.in_([c.id for c in every]))
        )
        for kind, name in rows:
            tag_counts[kind][name] += 1
    creator_counts: dict[str, Counter] = defaultdict(Counter)
    for c in every:
        for role, names in json.loads(c.creators_json or "{}").items():
            creator_counts[role].update(dict.fromkeys(names, 1))
    files = _book_formats(db, every) if s.library.kind == KIND_BOOK else {}
    if s.library.kind == KIND_BOOK:  # 0.56: a book cycle's order, missing volumes and the next unread one
        from ..services import book_cycles

        cycle = book_cycles.view(s, comics, progress)
        nxt = next((c for c in comics if c.id == cycle["next_id"]), None)
    else:
        cycle = None
    picked = series_cover.chosen(s, every)  # 0.76: the user's series cover while it is still an item here
    noted = _noted(db, user, "comic", [c.id for c in every])  # 0.90: the user's notes (database only)
    return {
        "has_notes": bool(_noted(db, user, "series", [s.id])),
        "id": s.id,
        "name": s.name,
        "library_id": s.library_id,
        "library_kind": s.library.kind,
        # 0.76: the header cover (the chosen item's, else the first comic's) and the chosen item (None: automatic)
        "cover_url": cover_url(picked or (comics or every)[0]) if every else None,
        "cover_comic_id": picked.id if picked else None,
        "publisher": s.publisher.name if s.publisher else None,
        "publisher_id": s.publisher_id or 0,
        "year": s.year,
        **_series_span(s, comics),
        "year_locked": bool(s.year_locked),
        "year_locked_by": s.year_locked_by if s.year_locked else None,
        "same_label": bool(_same_label(db, s)),  # 0.46: another series of the library shows this "Name (year)"
        "name_locked": bool(s.name_locked),
        "name_locked_by": s.name_locked_by if s.name_locked else None,
        # 0.46: the start year looks out of date for its comics; never changed by itself
        "year_hint": _year_hint(s, comics),
        # 0.66: a run of collected editions: when the issues it collects came out (an AI split; information only)
        "run_info": run_info.loads(s.run_info_json),
        "cv_volume_id": s.cv_volume_id,
        # 0.44: the collected editions mix several runs ("Split by runs" is offered; services/run_split.py)
        "mixed_runs": _mixed_runs(db, s),
        # a magazine that is a special of another one by its name ("Example Weekly Extra"): offered, never done alone
        "parent_magazine": magazines.parent_magazine(db, s) if user.is_admin else None,
        # 0.45: the reverse: one run split into several series of this name ("Join runs"; services/run_join.py)
        "join_runs": _join_runs(db, s),
        # 0.45: "Name (start year) · #id · N comics", main authors, marks (from the comics loaded above)
        "brief": _brief(s, every),
        "description": s.description or summary,
        "description_from_comic": not s.description and bool(summary),  # fallback: the first comic's text
        "next_comic_id": nxt.id if nxt else None,
        "cycle": cycle,  # 0.56: Books only (services/book_cycles.view)
        # main writer/author per item: the series page lists volume, title and author on each card
        # run: the numbering a single issue belongs to, so the missing placeholders land in the right run
        # 0.71: file_ext/file_size for the series page's table view (compare copies of a volume)
        "comics": [comic_summary(c, progress.get(c.id)) | progress.counted(c) | {"also_in": notes.get(c.id, []), "authors": _main_creators(c)[:2],
                                                         "run": str(run_of(c)), "has_notes": c.id in noted}
                   | _file_facts(c) | files.get(c.id, {}) | best.get(c.id, {}) for c in comics],
        "specials": [comic_summary(c, progress.get(c.id)) | progress.counted(c) | {"also_in": [], "authors": _main_creators(c)[:2],
                                                           "run": str(run_of(c)), "has_notes": c.id in noted}
                     | _file_facts(c) for c in specials],
        # 0.29: variant covers of the series (and of its issues); comic and manga libraries only
        "variants": [variants.variant_dict(v, {c.id: c for c in every}) for v in variants.of_series(db, s.id)],
        "extras": variants.allowed(s),
        "capabilities": _library_caps(s.library),  # an in-place library takes variant covers only (data folder)
        # grey placeholders between the covers: gaps in the numbering (+ ComicVine's count), database only
        "missing": missing_numbers(s, comics, others),
        "series_plugins": series_plugins.buttons(s.library.kind) if user.is_admin and open_library(s.library) else [],
        "coverage": coverage,
        # 0.46: the last "Recalculate coverage" run (admins only: the button is theirs)
        "coverage_recalc": _last_recalc(db, s) if user.is_admin else None,
        # 0.50: the AI's answer whether this series is one run (admins: the proposal and "Split" are theirs)
        "run_check": _run_check(db, s) if user.is_admin else None,
        "edition_labels": {str(k): v for k, v in edition_labels.items()},
        # across all comics of the series, most frequent first (one query, no file access)
        "tags": {k: [n for n, _ in cnt.most_common(40)] for k, cnt in tag_counts.items()},
        "creators": {r: [n for n, _ in cnt.most_common(12)] for r, cnt in creator_counts.items()},
        "previews": _series_previews(db, comics, edition_labels),
        "new_volumes": _new_volumes(db, s, comics),
        "front_line": front_line(db, s, comics, series_name=s.name, publisher=s.publisher.name if s.publisher else None,
                                 kind=s.library.kind),
        # 0.79: the book AI's universe proposal while the series has none (admins: accepting it is theirs)
        # the characters or titles it is shown under (services/title_groups.py), and the user's own choice
        "titles": [{"key": k, "name": n} for k, n in title_groups.of_series(db, s)]
        if s.library.kind == KIND_COMIC else [],
        "title_group": s.title_group,
        "universe_ai": book_universes.proposed_name(db, s.universe_ai)
        if user.is_admin and s.universe_ai and not s.universe else None,
    }


def _file_facts(c: Comic) -> dict:
    """0.71: the file's type and size for the series page's table view (stored data only, no disk access)."""
    return {"file_ext": c.file_ext, "file_size": c.file_size}


def _book_formats(db: Session, books: list[Comic]) -> dict[int, dict]:
    """0.29: what a book card shows (Books library): every format the book has, the book's own first, with the file
    each downloads ({"type": "EPUB", "comic_id", "size", "pages"}; 0.71: pages for the table view), and how many
    attachments go with it. One query."""
    from ..models import ROLE_ATTACHMENT, ROLE_FORMAT

    ids = [c.id for c in books]
    children: dict[int, list[Comic]] = defaultdict(list)
    if ids:
        for f in db.scalars(select(Comic).where(Comic.book_id.in_(ids), Comic.missing.is_(False),
                                                Comic.trashed.is_(False))):
            children[f.book_id].append(f)

    def item(c: Comic) -> dict:
        return {"type": c.file_ext.lstrip(".").upper(), "comic_id": c.id, "size": c.file_size,
                "file_version": file_version(c), "pages": c.page_count,
                **book_pages.facts(c)}  # an e-book: its estimated pages, "pages" are an EPUB's chapters

    return {c.id: {
        "book_formats": [item(c)] + [item(f) for f in sorted(children[c.id], key=lambda f: f.file_ext)
                                     if f.file_role == ROLE_FORMAT],
        "attachments": sum(1 for f in children[c.id] if f.file_role == ROLE_ATTACHMENT),
    } for c in books if c.format != "attachment"}


def _new_volumes(db: Session, s: Series, comics: list[Comic]) -> list[dict]:
    """Volumes ComicVine lists after the user's last one, from the weekly check (database only)."""
    from ..services import releases

    if s.library.kind != KIND_MANGA or not get_setting(db, "track_new_volumes"):
        return []
    return releases.new_volumes(s, comics, upcoming=True)


def new_volumes_shelf(db: Session, user: User, limit: int = 20) -> list[dict]:
    """Manga series with a released volume the user does not have yet (newest release first). Database only."""
    from ..services import releases

    if not get_setting(db, "track_new_volumes"):
        return []
    manga = select(Library.id).where(Library.kind == KIND_MANGA, Library.is_dump.is_(False), Library.enabled.is_(True))
    tracked = list(db.scalars(select(Series).where(Series.library_id.in_(manga), Series.releases_json.is_not(None))))
    if not tracked:
        return []
    by_series = _series_comics(db, [s.id for s in tracked])
    found = {s.id: vols for s in tracked if (vols := releases.new_volumes(s, by_series.get(s.id, [])))}
    if not found:
        return []
    out = [item | {"new_volumes": found[item["id"]]}
           for item in _series_payload(db, user, [s for s in tracked if s.id in found], by_series)]
    out.sort(key=lambda i: max(v.get("date") or "" for v in i["new_volumes"]), reverse=True)
    return out[:limit]


def _series_previews(db: Session, comics: list[Comic], edition_labels: dict[int, str]) -> list[dict]:
    """"Allow spoilers": one preview from each of up to three comics spread across the series (first, middle,
    last in reading order), so a change of artist shows. DB only."""
    from ..services import previews

    if not previews.enabled(db):
        return []
    built = [c for c in comics if previews.has_previews(c)]
    picks = [built[i] for i in dict.fromkeys((0, len(built) // 2, len(built) - 1))] if built else []
    out = []
    for c in picks:
        pages_ = previews.stored(c)
        n = len(pages_) // 2  # the middle one of the comic's previews
        label = edition_labels.get(c.id) or (f"#{c.number}" if c.number else (c.title or c.file_name))
        out.append({"comic_id": c.id, "page": pages_[n], "label": label,
                    "url": f"/api/comics/{c.id}/preview/{n}?v={int(c.file_mtime)}"})
    return out


@router.get("/comics")
def list_comics(
    library_id: int | None = None,
    series_id: int | None = None,
    publisher_id: int | None = None,
    q: str | None = None,
    format: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    # 1.3: only tags of this kind ("tag": the tag page lists universes; its "Show details too" asks for every kind)
    tag_kind: Annotated[str | None, Query(pattern="^[a-z]{1,16}$")] = None,
    language: str | None = None,
    sort: str = "series",
    offset: Annotated[int, Query(ge=0, le=MAX_ID)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 60,
    # 0.37: filters the AI search fills (also usable by hand): part of the series name, a person, a year range
    series: str | None = None,
    writer: str | None = None,
    artist: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    book_type: str | None = None,  # 0.53: books of that type ("none": without one)
    author_id: int | None = None,  # 0.56: books of that author
    shelf: str | None = None,  # 0.56: books on the user's shelf: a status (want/reading/read/dropped) or a shelf id
    universe: str | None = None,  # 0.79: books of the series of that universe, every cycle and author
    kind: KindList = None,  # items of libraries of these kinds ("comic,manga")
    # the answer also counts the matching items per library ("libraries": Home's "Open in" buttons)
    per_library: bool = False,
    similar: bool = False,  # nothing matches ``q``: the items that resemble it, the answer says ``"similar": true``
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    query = _visible(select(Comic).options(*list_load()))
    if kind:
        query = query.where(Comic.library_id.in_(_kind_ids(kind)))
    if universe and universe.strip():
        query = query.where(Comic.series_id.in_(select(Series.id).where(Series.universe == universe.strip())))
    if shelf:
        query = query.where(Comic.id.in_(_shelf_ids(db, user, shelf)))
    if book_type:
        query = query.where(Comic.id.in_(_book_type_clause(select(Comic.id), book_type)))
    if author_id:
        query = query.where(Comic.id.in_(_author_clause(select(Comic.id), author_id)))
    if series and series.strip():
        query = query.where(Comic.series_name.icontains(series.strip(), autoescape=True))
    for person, roles in ((writer, "writer"), (artist, "artist")):
        if person and person.strip():
            from ..services.authors import ARTIST_ROLES, WRITER_ROLES, comic_ids_by_person

            ids = comic_ids_by_person(db, person.strip(), WRITER_ROLES if roles == "writer" else ARTIST_ROLES)
            query = query.where(Comic.id.in_(ids))
    if year_from is not None:
        query = query.where(Comic.year >= year_from)
    if year_to is not None:
        query = query.where(Comic.year <= year_to)
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    if library_id and user.is_admin:
        query = query.where(Comic.library_id == library_id)
    elif library_id:  # 0.46: the Dump is the admin's (another user gets an empty list, as for no library)
        query = query.where(Comic.library_id == library_id, Comic.library_id.not_in(dump_ids))
    else:
        query = query.where(Comic.library_id.not_in(dump_ids))
    if series_id:
        query = query.where(Comic.series_id == series_id)
    if publisher_id is not None:
        sub = select(Series.id).where(Series.publisher_id.is_(None) if publisher_id == 0 else Series.publisher_id == publisher_id)
        query = query.where(Comic.series_id.in_(sub))
    found = item_search.find(db, q, _searched(library_id), similar=similar) if q and q.strip() else None
    if found is not None:
        query = query.where(item_search.id_in(Comic.id, found.items))
    if format:
        query = query.where(Comic.format.in_(format.split(",")))
    query = browse_filter.narrowed(query, tag, language, tag_kind)
    query = book_places.with_status(query, user.id, status)  # a book of several files counts once

    total = db.scalar(select(func.count()).select_from(query.subquery()))
    by_library = None
    if per_library:
        matching = query.subquery()
        by_library = [{"library_id": lib, "count": n} for lib, n in db.execute(
            select(matching.c.library_id, func.count()).group_by(matching.c.library_id)
            .order_by(func.count().desc(), matching.c.library_id))]
    best_first = sort == "relevance" and found is not None  # the search's own order
    if sort == "read_desc":
        query = query.outerjoin(ReadProgress, and_(ReadProgress.comic_id == Comic.id, ReadProgress.user_id == user.id)) \
            .order_by(book_places.last_read(user.id).desc().nulls_last(), Comic.id)
    elif sort == "pages_desc":  # an e-book by its estimated pages, not its chapters
        query = query.order_by(book_pages.sort_expr().desc(), Comic.id)
    elif not best_first:  # services/browse_sort.py: run start, release year, added, title, series and number
        query = query.order_by(*browse_sort.comic_order(sort, browse_sort.ignores_articles(db)))
    comics = item_search.best_first(db, query, Comic.id, found.items, offset, limit) if best_first \
        else list(db.scalars(query.offset(offset).limit(limit)))
    progress = book_places.of_books(db, user.id, [c.id for c in comics])
    noted = _noted(db, user, "comic", [c.id for c in comics])  # 0.90: the user's notes (database only)
    out = {"total": total, "items": [comic_summary(c, progress.get(c.id)) | progress.counted(c)
                                     | {"has_notes": c.id in noted}
                                     for c in comics]}
    if by_library is not None:
        out["libraries"] = by_library
    if found is not None and found.similar and total:
        out["similar"] = True
    return out


@router.get("/home")
def home(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The Home shelves, kept between requests until something they read changes (``services/home_cache.py``)."""
    from ..services import home_cache

    return home_cache.get(db, user, lambda session: build_home(session, user))


def build_home(db: Session, user: User) -> dict:
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    base = _visible(select(Comic).options(*list_load())).where(Comic.library_id.not_in(dump_ids))

    # a book of several files once, at the newest place made in any of them; ``/read/<book>`` opens that file
    reading = book_places.shelf(db, base, user.id, completed=False, limit=20)
    continue_items = [comic_summary(c, p) | book_places.counted_in(file) for c, p, file in reading]

    # "Next up": series with recent activity whose next comic is not started yet
    recent_series = book_places.recent_series(db, user.id, 40)
    reading_ids = {c.id for c, _p, _file in reading}
    next_up = []
    # 0.36: the comics of those series and the user's progress in two queries (was two per series)
    by_series = _series_comics(db, recent_series)
    progress = book_places.of_books(db, user.id, [c.id for cs in by_series.values() for c in cs])
    for series_id in recent_series:
        comics = series_order(by_series.get(series_id, []))
        nxt = next_to_read(comics, progress)
        if nxt and nxt.id not in reading_ids and not (progress.get(nxt.id) and progress[nxt.id].page > 0):
            next_up.append(comic_summary(nxt, progress.get(nxt.id)) | progress.counted(nxt))
        if len(next_up) >= 20:
            break

    recent = list(db.scalars(base.order_by(Comic.added_at.desc()).limit(24)))
    recent_progress = book_places.of_books(db, user.id, [c.id for c in recent])
    finished = book_places.shelf(db, base, user.id, completed=True, limit=12)
    return {
        "continue": continue_items,
        "next_up": next_up,
        "finish": finish_shelf(db, user),
        "new_volumes": new_volumes_shelf(db, user),
        "because_you_read": because_you_read(db, user),
        "recently_added": [comic_summary(c, recent_progress.get(c.id)) | recent_progress.counted(c) for c in recent],
        "recently_read": [comic_summary(c, p) | book_places.counted_in(file) for c, p, file in finished],
    }


def finish_shelf(db: Session, user: User, limit: int = 20) -> list[dict]:
    """Series worth finishing: complete runs with something unread, runs with exactly one
    gap, and runs that ComicVine says have ended but still have gaps. Database only. The items are read as plain rows, some
    series at a time: every item of a large library at once took hundreds of MB."""
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    series_list = db.execute(select(Series.id, Series.library_id, Series.name, Series.key, Series.cv_issue_count,
                                    Series.creative_json).where(Series.library_id.not_in(dump_ids)).order_by(Series.id)).all()
    if not series_list:
        return []
    kinds = dict(db.execute(select(Library.id, Library.kind)).all())
    titles: dict[int, set[str]] = defaultdict(set)  # library -> the titles of its series (``coverage._belongs``)
    for s in series_list:
        titles[s.library_id].add(s.key.split("@", 1)[0])
    # series with more than one file of any sort, from the index alone (of the table: a user's rules are in ``series_list``)
    column = Comic.__table__.c.series_id
    several = set(db.scalars(select(column).group_by(column).having(func.count() > 1)))
    # (a creative run has a numbering per volume: not on this shelf)
    series_list = [s for s in series_list if s.id in several and not s.creative_json]
    finished = set(db.scalars(select(ReadProgress.comic_id).where(ReadProgress.user_id == user.id,
                                                                  ReadProgress.completed.is_(True))))
    order = {"complete": 0, "one_gap": 1, "ended": 2}
    picked: dict[int, tuple[int, str, str, list[str]]] = {}  # series -> its place on the shelf, status, missing numbers
    for n, s in enumerate(series_list):
        if n % 300 == 0:
            by_series = _series_card_comics(db, [x.id for x in series_list[n: n + 300]], extra=COVERAGE_COLS)
        listed = by_series.get(s.id, [])
        # 0.48: specials stay out of the numbering here too (an Annual #2 fills no gap of issue #2)
        comics = [c for c in listed if not c.special]
        if len(comics) < 2:
            continue
        kind = kinds.get(s.library_id)
        cover = series_coverage(s.name, comics, overlaps=False, magazine=kind == KIND_MAGAZINE,
                                others=titles[s.library_id])
        numbers = cover["numbers"]
        if len(numbers) < 2:
            continue
        missing = [n["n"] for n in numbers if n["status"] == "missing"]  # (a long gap is one entry)
        try:
            first, last = int(cover["min"]), int(cover["max"])
        except (TypeError, ValueError):  # a magazine whose numbers start again every year; nothing from #1 on
            continue
        # ComicVine counts the volumes of a manga, this map its chapters: nothing to compare
        total = s.cv_issue_count if kind != KIND_MANGA else None
        if not missing:
            if total and first == 1 and last >= total:
                status = "complete"
            else:
                continue  # no gaps, but ComicVine does not say the run is over (or is unknown)
            if all(c.id in finished for c in listed):
                continue  # a complete run that is already read is not "to finish"
        elif cover["stats"]["missing"] == 1 and len(numbers) >= 3:
            status = "one_gap"
        elif total and last >= total:
            status = "ended"
        else:
            continue
        picked[s.id] = (order[status], s.name.lower(), status, missing)
    shown = sorted(picked, key=lambda i: picked[i][:2])[:limit]
    rows = {s.id: s for s in db.scalars(select(Series).where(Series.id.in_(shown)))}
    cards = {card["id"]: card for card in _series_payload(db, user, [rows[i] for i in shown])}
    return [cards[i] | {"status": picked[i][2], "missing": picked[i][3]} for i in shown]


def because_you_read(db: Session, user: User, limit: int = 12) -> dict:
    """Unread comics that share a writer or ComicVine tags with the comic finished most recently."""
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    row = db.execute(
        _visible(select(Comic).options(*list_load())).add_columns(ReadProgress)  # its tags: one query below
        .join(ReadProgress, and_(ReadProgress.comic_id == Comic.id, ReadProgress.user_id == user.id))
        .where(ReadProgress.completed.is_(True), Comic.library_id.not_in(dump_ids))
        .order_by(ReadProgress.completed_at.desc().nulls_last(), ReadProgress.updated_at.desc())
        .limit(1)
    ).first()
    if row is None:
        return {"comic": None, "items": []}
    seed = row[0]
    writers = (json.loads(seed.creators_json or "{}").get("writer") or [])[:3]
    tag_ids = [t.id for t in seed.tags if t.kind in ("character", "team", "arc", "concept")]
    scores: dict[int, float] = defaultdict(float)
    if tag_ids:
        for cid, n in db.execute(
            select(comic_tags.c.comic_id, func.count()).where(comic_tags.c.tag_id.in_(tag_ids)).group_by(comic_tags.c.comic_id)
        ):
            scores[cid] += n
    for writer in writers:
        for cid in db.scalars(select(Comic.id).where(Comic.creators_json.contains(f'"{writer}"'))):
            scores[cid] += 3  # the same writer counts more than a shared character
    scores.pop(seed.id, None)
    if not scores:
        return {"comic": comic_summary(seed), "items": []}
    top = sorted(scores, key=lambda cid: -scores[cid])[:300]
    finished = set(db.scalars(select(ReadProgress.comic_id).where(ReadProgress.user_id == user.id,
                                                                  ReadProgress.completed.is_(True))))
    candidates = [c for c in db.scalars(_visible(select(Comic).options(*list_load()))
                                        .where(Comic.id.in_(top), Comic.library_id.not_in(dump_ids)))
                  if c.id not in finished and c.series_id != seed.series_id]
    candidates.sort(key=lambda c: (-scores[c.id], c.added_at))
    per_series: Counter = Counter()
    items: list[Comic] = []
    for c in candidates:
        key = c.series_id or -c.id
        if per_series[key] >= 2:
            continue  # a shelf should not be one series
        per_series[key] += 1
        items.append(c)
        if len(items) >= limit:
            break
    progress = progress_map(db, user.id, [c.id for c in items])
    return {"comic": comic_summary(seed), "items": [comic_summary(c, progress.get(c.id)) for c in items]}


# --- authors: other works of a person in the library (0.35) -------------------------------------------

@router.get("/authors")
def search_authors(q: str = Query(..., min_length=2, max_length=100), limit: int = Query(12, ge=1, le=50),
                   db: Session = Depends(get_db), user: User = Depends(current_user)):
    """People in the libraries whose name holds every word typed (any order, case and diacritics folded)."""
    from ..services import authors

    return authors.search(db, q, limit)


@router.get("/authors/works")
def author_works(name: str = Query("", max_length=200), author_id: int | None = None, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    """Everything in the libraries (not the Dump) one person made, in any role, grouped by library and series.
    The name matches across spellings and word order (``authors.author_key``); database only. 0.56: when the name
    (or ``author_id``) is a book author (services/book_authors.py), every spelling of that author counts and the
    answer carries ``entity`` (name, spellings, bio, merges)."""
    from ..services import authors, book_authors
    from ..models import Author

    entity = db.get(Author, author_id) if author_id else book_authors.of_name(db, name)
    if entity is not None and not user.is_admin and not book_authors.has_open_book(db, entity):
        entity = None
    if entity is None and not name.strip():
        raise HTTPException(404, book_authors.NOT_FOUND)
    names = [name] if name.strip() else []
    if entity is not None:
        names += [a["spelling"] for a in book_authors.view(db, entity)["aliases"]]
    merged: dict[int, tuple] = {}
    for n in dict.fromkeys(names):
        for c, roles in authors.matching_comics(db, n):
            have = merged.get(c.id)
            merged[c.id] = (c, sorted(set(roles) | set(have[1] if have else []), key=authors.role_rank))
    pairs = list(merged.values())
    name = entity.name if entity is not None else name
    comics = [c for c, _ in pairs]
    progress = progress_map(db, user.id, [c.id for c in comics])
    groups = authors.group_by_series(pairs)
    series = authors.series_by_id(db, {c.series_id for c in comics if c.series_id is not None})
    totals = authors.series_totals(db, list(series))
    role_counts: Counter = Counter()
    for _, roles in pairs:
        role_counts.update(roles)
    per_library: dict[int, list[dict]] = defaultdict(list)
    for (library_id, sid), members in groups.items():
        ordered = series_order([c for c, _ in members])
        roles = sorted({r for _, rs in members for r in rs}, key=authors.role_rank)
        s = series.get(sid) if sid is not None and sid > 0 else None
        years = [c.year for c in ordered if c.year]
        first = ordered[0]
        per_library[library_id].append({
            "series_id": s.id if s else None,
            "name": s.name if s else (first.title or first.series_name or first.file_name),
            "year": min(years) if years else (s.year if s else None),
            "years": [min(years), max(years)] if years else None,
            "count": len(ordered),
            "series_count": totals.get(s.id, len(ordered)) if s else 1,
            "read_count": sum(1 for c in ordered if progress.get(c.id) and progress[c.id].completed),
            "roles": roles,
            "cover_url": cover_url(first),
            # one item: the card opens it (a book, a single issue); more: the series page
            "comic": comic_summary(first, progress.get(first.id)) if len(ordered) == 1 else None,
        })
    libraries = []
    for lib in authors.libraries_in_order(db, set(per_library)):
        items = sorted(per_library[lib.id], key=lambda g: (g["year"] is None, g["year"] or 0, g["name"].casefold()))
        libraries.append({"id": lib.id, "name": lib.name, "kind": lib.kind,
                          "count": sum(g["count"] for g in items), "groups": items})
    return {
        "name": entity.name if entity is not None else authors.display_name(name, comics),
        "entity": book_authors.view(db, entity) if entity is not None else None,
        "key": authors.author_key(name),
        "total": len(comics),
        "roles": [{"role": r, "count": n} for r, n in sorted(role_counts.items(), key=lambda x: authors.role_rank(x[0]))],
        "libraries": libraries,
    }


# --- reading lists: story arcs -----------------------------------------------------------------

def arc_order(comics: list[Comic]) -> list[Comic]:
    """Reading order inside an arc: cover date, then series, then number."""
    return sorted(comics, key=lambda c: (
        c.year or 9999, c.month or 99, (c.series.name if c.series else c.series_name).lower(),
        c.number_value if c.number_value is not None else math.inf, natural_key(c.file_name),
    ))


def _arc_groups(db: Session, tag_id: int | None = None) -> dict[int, tuple[Tag, list[Comic]]]:
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    q = (
        select(Tag, Comic)
        .join(comic_tags, comic_tags.c.tag_id == Tag.id)
        .join(Comic, Comic.id == comic_tags.c.comic_id)
        .where(Tag.kind == "arc", Comic.missing.is_(False), Comic.library_id.not_in(dump_ids))
        .options(*list_load(), selectinload(Comic.series))
    )
    if tag_id is not None:
        q = q.where(Tag.id == tag_id)
    groups: dict[int, tuple[Tag, list[Comic]]] = {}
    for tag, comic in db.execute(q):
        groups.setdefault(tag.id, (tag, []))[1].append(comic)
    return groups


@router.get("/arcs")
def list_arcs(db: Session = Depends(get_db), user: User = Depends(current_user)):
    groups = _arc_groups(db)
    progress = progress_map(db, user.id, [c.id for _tag, comics in groups.values() for c in comics])
    out = []
    for tag, comics in groups.values():
        ordered = arc_order(comics)
        out.append({
            "id": tag.id, "name": tag.name, "cv_id": tag.cv_id, "count": len(ordered),
            "read_count": sum(1 for c in ordered if progress.get(c.id) and progress[c.id].completed),
            "cover_url": cover_url(ordered[0]),
            "series": sorted({(c.series.name if c.series else c.series_name) for c in ordered}, key=str.lower),
        })
    return sorted(out, key=lambda a: a["name"].lower())


@router.get("/arcs/{tag_id}")
def get_arc(tag_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    tag = db.get(Tag, tag_id)
    if tag is None or tag.kind != "arc":
        raise HTTPException(404, "Story arc not found")
    groups = _arc_groups(db, tag_id)
    if tag_id not in groups and not user.is_admin:  # only in the Dump or in a switched-off library
        raise HTTPException(404, "Story arc not found")
    comics = arc_order(groups[tag_id][1]) if tag_id in groups else []
    progress = progress_map(db, user.id, [c.id for c in comics])
    nxt = next_to_read(comics, progress)
    return {
        "id": tag.id, "name": tag.name, "cv_id": tag.cv_id, "count": len(comics),
        "read_count": sum(1 for c in comics if progress.get(c.id) and progress[c.id].completed),
        "next_comic_id": nxt.id if nxt else None,
        "comics": [comic_summary(c, progress.get(c.id)) for c in comics],
    }


@router.get("/arcs/{tag_id}/missing")
def arc_missing(tag_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The whole arc according to ComicVine, with what you own ticked (on demand, cached 7 days)."""
    tag = db.get(Tag, tag_id)
    if tag is None or tag.kind != "arc" or (not user.is_admin and not _arc_groups(db, tag_id)):
        raise HTTPException(404, "Story arc not found")
    empty = {"total": 0, "owned": 0, "issues": []}
    if not tag.cv_id:
        return {"status": "unmatched"} | empty
    try:  # 0.46: an automatic client: with "Use ComicVine automatically" off only cached answers
        cv = ComicVine(get_setting(db, "comicvine_api_key"))
    except ComicVineError as exc:
        return {"status": "error", "message": str(exc)} | empty

    def fetch():
        arc = cv.story_arc(tag.cv_id)
        ids = [i["id"] for i in arc.get("issues") or [] if i.get("id")]
        return cv.issues_by_ids(ids)

    try:
        issues = fetch()
    except ComicVineError as exc:
        return {"status": "error", "message": str(exc)} | empty
    ids = [i["id"] for i in issues if i.get("id")]
    have = select(Comic.cv_issue_id).where(Comic.cv_issue_id.in_(ids), Comic.missing.is_(False))
    owned = set(db.scalars(have if user.is_admin else have.where(Comic.library_id.not_in(hidden_library_ids()))))
    items = [{
        "id": i.get("id"), "number": i.get("issue_number"), "name": i.get("name"),
        "series": (i.get("volume") or {}).get("name"), "date": i.get("cover_date") or i.get("store_date"),
        "url": i.get("site_detail_url"), "owned": i.get("id") in owned,
    } for i in issues]
    items.sort(key=lambda i: (i["date"] or "9999", (i["series"] or "").lower(),
                              number_value(normalize_number(str(i["number"] or ""))) or 0))
    return {"status": "ok", "total": len(items), "owned": len(owned), "issues": items}


class SeriesEdit(BaseModel):
    name: str | None = None
    publisher: str | None = None  # null clears the series publisher
    description: str | None = None  # "" clears it for good: nothing automatic writes one again
    universe: str | None = None  # "" = guess it from the publisher again
    year: Year | None = None  # 0.46: the user's start year ("Set start year to ..."): an ``owner`` year lock
    title_group: str | None = None  # the character or title it is shown under ("" = worked out again)


@router.post("/series/{series_id}/ai-suggest")
def series_ai_suggest(series_id: PathId, provider: str | None = None, db: Session = Depends(get_db),
                            user: User = Depends(require_admin)):
    """The AI's universe and publisher for the series editor. Nothing is saved: the editor shows them."""
    from ..services.ai import AIError, suggest_series, with_fallback

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    comics = series_order(list(db.scalars(_visible(select(Comic).where(Comic.series_id == s.id)))))
    front = front_line(db, s, comics, series_name=s.name, publisher=s.publisher.name if s.publisher else None,
                       kind=s.library.kind)
    context = {"series": s.name, "year": s.year, "publisher": s.publisher.name if s.publisher else None,
               "type": s.library.kind, "files": [c.file_name for c in comics[:6]],
               "main_characters": front["heroes"], "writers": front["creators"]}
    try:
        chain = provider_chain(db, provider)
        return (with_fallback(chain, lambda s: suggest_series(s, context),
                              job="manual:series"))[0]
    except AIError as exc:
        raise HTTPException(400, str(exc)) from None


@router.patch("/series/{series_id}")
def edit_series(series_id: PathId, body: SeriesEdit, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Rename a series (pinned: scans and ComicVine keep the name) and set its publisher on every comic."""
    from .. import jobs
    from ..services.library import get_or_create_publisher, lock, save_sidecar

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    data = body.model_dump(exclude_unset=True)
    if "name" in data:
        name = (data["name"] or "").strip()
        if not name:
            raise HTTPException(400, "Series cannot be empty")
        from ..services import series_rules

        s.name = name[:255]
        series_rules.lock_name(s, series_rules.OWNER)  # pinned: scans and ComicVine keep the name
    if data.get("year") is not None:
        from ..services import series_rules

        series_rules.lock_year(s, data["year"], series_rules.OWNER)  # the user's year: nothing moves it later
    if "title_group" in data:
        s.title_group = " ".join((data["title_group"] or "").split())[:255] or None
    touched: list[Comic] = []
    if "universe" in data:
        if s.library.kind == KIND_BOOK:  # a book series: the library's (or built-in) spelling
            from ..services import book_universes

            if book_universes.set_for_series(db, s, data["universe"]):
                from ..services.library import tag_series_universe

                db.flush()
                touched.extend(tag_series_universe(db, s))  # 1.3: the books get the universe's tag now
        else:
            s.universe = (data["universe"] or "").strip()[:120] or None
    if "description" in data:
        s.description = (data["description"] or "").strip() or None
        s.description_source = "owner"  # 0.53: the bulk descriptions never write over (or into) the user's choice
        only = list(db.scalars(_visible(select(Comic).where(Comic.series_id == s.id))))
        if s.description and len(only) == 1 and not (only[0].summary or "").strip():
            only[0].summary = s.description  # a one-comic series: the comic gets the same text
            lock(only[0], "summary")
            touched.append(only[0])
    if "publisher" in data:
        pub = get_or_create_publisher(db, (data["publisher"] or "").strip() or None)
        s.publisher_id = pub.id if pub else None
        if pub:
            for c in db.scalars(select(Comic).where(Comic.series_id == s.id)):
                c.publisher_name = pub.name
                lock(c, "publisher_name")
                touched.append(c)
    db.flush()
    for c in touched:
        save_sidecar(db, c)
    db.commit()
    jobs.queue_comicinfo([c.id for c in touched])
    return get_series(series_id, db, user)


class SeriesCoverIn(BaseModel):
    comic_id: DbId | None = None  # null: back to the automatic cover (the first item in series order)


@router.put("/series/{series_id}/cover")
def set_series_cover(series_id: PathId, body: SeriesCoverIn, db: Session = Depends(get_db),
                     user: User = Depends(require_admin)):
    """0.76: "Set as series cover" (an item of this series: a comic, or a book's own row) or "Reset to
    automatic" (``comic_id`` null). Admins only, like every series edit. Database only; the series cards, the series
    page, OPDS and Home show the chosen item's current cover (its own ``?v=``, so the address changes)."""
    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    if body.comic_id is None:
        s.cover_comic_id = None
    else:
        comic = db.get(Comic, body.comic_id)
        if comic is None:
            raise HTTPException(404, "Comic not found")
        reason = series_cover.refusal(s, comic)
        if reason:
            raise HTTPException(400, reason)
        s.cover_comic_id = comic.id
    db.commit()  # a Series row: the Home cache drops its pages by itself (services/home_cache.py)
    return get_series(series_id, db, user)


# --- 0.42: merging two series into one (services/series_merge.py) -----------------------------------------

class SeriesMergeIn(BaseModel):
    target_id: DbId


@router.get("/series/{series_id}/merge-targets")
def series_merge_targets(series_id: PathId, q: str = "", self_: bool = Query(False, alias="self"),
                         db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Series this one can be merged into: the other runs of its name first, then the library's series matching
    ``q``. ``self=1`` (0.45): the series itself first, for the several-at-once merge."""
    from ..services.series_merge import candidates

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    return candidates(db, s, q, with_self=self_)


def _series_or_gone(db: Session, series_id: int) -> Series:
    """The series as the database holds it now (under DUMP_LOCK, after ``expire_all``); LookupError (404) when a
    concurrent merge or split removed it."""
    series = db.get(Series, series_id)
    if series is None:
        raise LookupError("Series not found")
    return series


def _series_write(db: Session, work):
    """``work(db)`` under DUMP_LOCK like a tag merge (a scan or an accept may assign the same comics): the database
    first, the sidecars after the commit, then the ComicInfo.xml queue (0.63: ``run_split.locked_write``, shared
    with the one-click AI split)."""
    from ..locks import DUMP_BUSY, DUMP_LOCK_WAIT
    from ..services.run_split import locked_write

    try:
        out = locked_write(db, work, DUMP_LOCK_WAIT)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(getattr(exc, "status", 400), str(exc)) from None
    if out is None:
        raise HTTPException(409, DUMP_BUSY)
    return out


@router.post("/series/{series_id}/merge")
def merge_series(series_id: PathId, body: SeriesMergeIn, db: Session = Depends(get_db),
                 user: User = Depends(require_admin)):
    """Moves every comic of this series into ``target_id`` and removes this one; the target keeps its name and
    ComicVine link and is pinned. Undo: ``POST /series-merges/{merge_id}/undo``."""
    from ..services import series_merge

    source, target = db.get(Series, series_id), db.get(Series, body.target_id)
    if source is None or target is None:
        raise HTTPException(404, "Series not found")
    out = _series_write(db, lambda session: series_merge.merge(
        session, _series_or_gone(session, series_id), _series_or_gone(session, body.target_id), by=user.username))
    _join_own_notes(db, body.target_id, user)
    return out


@router.get("/libraries/{library_id}/magazines-to-join")
def magazines_to_join(library_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The series of a Magazines library that are specials or single years of another one, with what each file becomes.
    A proposal: nothing is written. ``joined``: the recent joins, each with its undo."""
    from ..services import series_merge

    return {"items": magazines.misfiled(db, library_id), "joined": series_merge.reread_merges(db, library_id)}


@router.post("/series/{series_id}/into-magazine")
def series_into_magazine(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """A series that is a part of another magazine ("Example Weekly Extra") goes into it, its files as specials or
    issues: a merge whose undo (``/series-merges/{id}/undo``) gives the series, the numbers and the titles back. No
    file moves (Tidy up folders does that)."""
    from ..services import series_merge

    def work(session: Session) -> dict:
        source = _series_or_gone(session, series_id)
        parent = magazines.parent_magazine(session, source)
        if parent is None:
            raise ValueError("This series is not a part of another magazine in the library")
        return series_merge.merge(session, source, _series_or_gone(session, parent["id"]), by=user.username,
                                  topic=parent["topic"])

    if db.get(Series, series_id) is None:
        raise HTTPException(404, "Series not found")
    out = _series_write(db, work)
    _join_own_notes(db, out["target_id"], user)
    return out


@router.post("/series/{series_id}/own-magazine")
def series_own_magazine(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's "a magazine of its own": the join is not offered again."""
    series = db.get(Series, series_id)
    if series is None:
        raise HTTPException(404, "Series not found")
    magazines.keep_apart(db, series)
    db.commit()
    return {"ok": True}


def _join_own_notes(db: Session, series_id: int, user: User) -> None:
    """0.90: two series with notes merged: both texts in the target's note now (best effort, see ``settle_now``)."""
    from .. import audit
    from ..services import own_files

    with audit.actor(user.username):
        own_files.settle_now(db, own_files.KIND_SERIES, series_id)


# --- 1.3: "Series to put right": proposals for series made under older rules (services/series_fixes.py) ---------

SPLIT_LOG = "_series_fix_splits"  # the last annual splits applied here, for their Undo: [{"id", "series_id", "log"}]


@router.get("/series-fixes")
def series_fixes_list(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import series_fixes

    out = series_fixes.proposals(db)
    done = get_setting(db, SPLIT_LOG) or []
    out["undo"] = [{"id": d["id"], "series_id": d["series_id"], "name": d.get("name")} for d in done
                   if isinstance(d, dict)][-10:]
    return out


class SeriesFixIn(BaseModel):
    id: Annotated[str, Field(max_length=64)]


@router.post("/series-fixes/apply")
def series_fix_apply(body: SeriesFixIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """One proposal, the user's click: looked up again first (409 when the series changed), then done by the tool
    the series page uses (split by runs, the start year, join runs), each with its own undo."""
    from ..services import series_fixes, series_merge, series_rules
    from ..services.run_split import apply_groups

    kind, _, raw = body.id.partition(":")
    if kind not in series_fixes.KINDS or not raw.isdecimal():
        raise HTTPException(400, "Unknown proposal")

    def work(session: Session) -> dict:
        item = series_fixes.find(session, body.id)
        series = _series_or_gone(session, int(raw))
        if kind == series_fixes.ANNUAL_SPLIT:
            out = apply_groups(session, series, series_fixes.split_groups(session, series))
            log = out.pop("log", None)
            if log:
                done = [d for d in (get_setting(session, SPLIT_LOG) or []) if isinstance(d, dict)][-19:]
                set_setting(session, SPLIT_LOG, [*done, {"id": body.id, "series_id": series.id,
                                                                        "name": series.name, "log": log}])
            return out | {"comic_ids": out.get("comic_ids") or []}
        if kind == series_fixes.ANNUAL_YEAR:
            series_rules.lock_year(series, item["year"], series_rules.OWNER)
            return {"series_id": series.id, "year": item["year"], "comic_ids": []}
        target = series if kind == series_fixes.ANNUAL_JOIN else _series_or_gone(session, item["target"]["id"])
        sources = [x["id"] for x in item["sources"]] if kind == series_fixes.ANNUAL_JOIN else [series.id]
        return series_merge.merge_many(session, target, sources, by=user.username, kind="join")

    return _series_write(db, work)


@router.post("/series-fixes/undo/{split_id}")
def series_fix_undo(split_id: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Takes an annual split made here back (``run_split.undo_groups``); joins are undone under Recent merges."""
    from ..services.run_split import undo_groups

    done = [d for d in (get_setting(db, SPLIT_LOG) or []) if isinstance(d, dict)]
    entry = next((d for d in done if d.get("id") == split_id), None)
    if entry is None:
        raise HTTPException(404, "Not found")

    def work(session: Session) -> dict:
        out = undo_groups(session, entry["log"])
        set_setting(session, SPLIT_LOG, [d for d in done if d.get("id") != split_id])
        return out | {"comic_ids": out.get("comic_ids") or []}

    return _series_write(db, work)


class SeriesMergeManyIn(BaseModel):
    target_id: DbId
    source_ids: IdList
    # 0.46: what the user pressed: "merge" (the Merge dialog) pins the target, "join" ("Join runs") does not when
    # the sources are the runs it joins; absent: told apart as before (``series_merge.pins``)
    kind: Literal["merge", "join"] | None = None


@router.post("/series/merge")
def merge_many_series(body: SeriesMergeManyIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.45: several series into ``target_id`` at once, one merge (and one undo) per source, each in its own
    transaction. Answers {target_id, merges: [{merge_id, source_id, name, year, moved}], failed: [...], moved}."""
    from .. import jobs
    from ..locks import DUMP_BUSY, DUMP_LOCK, DUMP_LOCK_WAIT, acquire_for_owner
    from ..services import series_merge

    target = db.get(Series, body.target_id)
    if target is None:
        raise HTTPException(404, "Series not found")
    if not acquire_for_owner(DUMP_LOCK_WAIT):
        raise HTTPException(409, DUMP_BUSY)
    try:
        db.expire_all()  # 0.45: read again under the lock (``_series_write``)
        target = db.get(Series, body.target_id)
        if target is None:
            raise HTTPException(404, "Series not found")
        try:
            out = series_merge.merge_many(db, target, body.source_ids, by=user.username, kind=body.kind)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from None
    finally:
        DUMP_LOCK.release()
    jobs.queue_comicinfo(out.pop("comic_ids"))
    _join_own_notes(db, body.target_id, user)
    return out


def _last_recalc(db: Session, s: Series) -> dict | None:
    from ..services import coverage_recalc

    return coverage_recalc.last_run(s, db)  # 0.46: with "the AI step still runs"


@router.get("/series/{series_id}/coverage/recalculate")
def series_coverage_recalc_plan(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.46: what "Recalculate coverage" would read (database only): editions without a list, with one, made by hand."""
    from ..services import coverage_recalc

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    return coverage_recalc.plan(db, s)


class CoverageRecalcIn(BaseModel):
    redo: bool = False  # "Also redo existing lists" (never the user's own)
    lang: Literal["en", "pl"] = "en"


@router.post("/series/{series_id}/coverage/recalculate")
def series_coverage_recalc(series_id: PathId, body: CoverageRecalcIn | None = None, db: Session = Depends(get_db),
                           user: User = Depends(require_admin)):
    """0.46: queues ``coverage_recalc`` (main lane, tier 2) over the series' collected editions that need it; its
    AI step (``coverage_recalc_ai``) follows on the AI lane. While either runs for the series, nothing new is queued."""
    from .. import jobs
    from ..services import coverage_recalc

    body = body or CoverageRecalcIn()
    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    todo = sum(1 for c in db.scalars(coverage_recalc.editions_query(s.id)) if coverage_recalc.wanted(c, body.redo))
    if not todo:
        return {"job_id": None, "editions": 0}
    running = coverage_recalc.active_job(db, s.id)  # phase 1 or its AI step: never a second run beside it
    if running is not None:
        return {"job_id": running, "editions": todo, "running": True}
    job_id = jobs.enqueue(coverage_recalc.JOB, {"series_id": s.id, "redo": body.redo, "lang": body.lang},
                          by_owner=True)
    return {"job_id": job_id, "editions": todo}


def _run_check(db: Session, s: Series) -> dict | None:
    from ..services import run_check

    return run_check.series_view(db, s)


@router.post("/series/{series_id}/run-check")
def series_run_check(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.50: "AI Assist" on a series page: the AI with web search says whether the series is one run (a job;
    also a series the user pinned or merged). 0.63: the click is the user's decision: a split the AI
    answers is applied by itself when it comes (``run_check.auto_apply``), "Undo" takes it back."""
    from ..services import run_check

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    row = run_check.request_series(db, s, user.username, auto_apply=True)
    return run_check.series_view(db, s) | {"id": row.id}


@router.post("/series/{series_id}/run-check/{check_id}/split")
def series_run_check_split(series_id: PathId, check_id: PathId, db: Session = Depends(get_db),
                           user: User = Depends(require_admin)):
    """0.50: the user's one click on the AI's runs: every run but the one that stays gets its own series
    (``run_split.apply_groups``, the user as decider; 409 when the series changed since the AI looked)."""
    from ..services import run_check

    if db.get(Series, series_id) is None:
        raise HTTPException(404, "Series not found")

    def split(session):
        try:
            return run_check.apply_split(session, _series_or_gone(session, series_id), check_id,
                                         by=user.username)
        except LookupError:
            raise HTTPException(404, "Not found") from None

    return _series_write(db, split)


@router.post("/series/{series_id}/run-check/{check_id}/undo")
def series_run_check_undo(series_id: PathId, check_id: PathId, db: Session = Depends(get_db),
                          user: User = Depends(require_admin)):
    """0.63: "Undo" of an applied AI split, as one step: the comics back in this series, names, years and locks of
    every series it touched as they were, the series it made gone (``run_check.undo_split``)."""
    from ..services import run_check

    def undo(session):
        return run_check.undo_split(session, series_id, check_id, by=user.username)

    return _series_write(db, undo)


@router.post("/series/{series_id}/run-check/{check_id}/dismiss")
def series_run_check_dismiss(series_id: PathId, check_id: PathId, db: Session = Depends(get_db),
                             user: User = Depends(require_admin)):
    """0.50: "Keep as one series": the proposal is hidden (the next check after the comics change asks again)."""
    from ..services import run_check

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    try:
        run_check.dismiss(db, s, check_id)
    except LookupError:
        raise HTTPException(404, "Not found") from None
    db.commit()
    return {"ok": True}


@router.get("/series/{series_id}/run-split")
def series_run_split_plan(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.44: the preview of "Split by runs" (database only)."""
    from ..services import run_split

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    return run_split.plan(db, s, targets=True, by_owner=True)  # 0.46: the user may split a merged series


class RunSplitIn(BaseModel):
    # 0.46: the comic ids of each group the preview showed moving; the split happens only when the plan is still
    # that one (else 409). Left out (scripts, older pages): the plan as it is now.
    groups: Annotated[list[IdList], Field(max_length=1000)] | None = None


@router.post("/series/{series_id}/run-split")
def series_run_split(series_id: PathId, body: RunSplitIn | None = None, db: Session = Depends(get_db),
                     user: User = Depends(require_admin)):
    """0.44: moves every run of the series' collected editions but the one that stays into its own series."""
    from ..services import run_split

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    expected = body.groups if body is not None else None
    return _series_write(db, lambda session: run_split.apply(session, _series_or_gone(session, series_id), expected))


@router.post("/series-merges/{merge_id}/undo")
def undo_series_merge(merge_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import series_merge

    return _series_write(db, lambda session: series_merge.undo(session, merge_id, by=user.username))


def _series_volume_id(db: Session, s: Series) -> int | None:
    if s.cv_volume_id:
        return s.cv_volume_id
    ids = [c.cv_volume_id for c in db.scalars(select(Comic).where(Comic.series_id == s.id)) if c.cv_volume_id]
    return Counter(ids).most_common(1)[0][0] if ids else None


def _refuse_books_series(db: Session, s: Series) -> None:
    """Books never go to ComicVine (0.28)."""
    from ..services.library import NO_COMICVINE

    library = db.get(Library, s.library_id) if s.library_id else None
    if library is not None and library.kind == "book":
        raise HTTPException(400, NO_COMICVINE)


@router.post("/series/{series_id}/describe")
def describe_series(series_id: PathId, source: str = "comicvine", lang: str = "en", db: Session = Depends(get_db),
                          user: User = Depends(require_admin), provider: str | None = None):
    """A description proposal for the whole series from ComicVine or the AI. Nothing is saved."""
    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    if source != "ai":
        _refuse_books_series(db, s)
    if source == "ai":
        from ..services.ai import AIError, describe, last_web, with_fallback

        detail = get_series(series_id, db, user)
        comics = detail["comics"]
        context = {
            "series": s.name, "publisher": detail["publisher"], "library_type": detail["library_kind"],
            "years": sorted({c["year"] for c in comics if c.get("year")}),
            "items": len(comics), "formats": sorted({c["format"] for c in comics}),
            "tags": {k: v[:15] for k, v in detail["tags"].items()},
            "creators": detail["creators"],
            "issue_descriptions": [c.summary for c in db.scalars(select(Comic).where(Comic.series_id == s.id))
                                   if c.summary][:5],
        }
        try:
            chain = provider_chain(db, provider, lang)
            last_web()
            from ..services.description_language import for_series

            text, _ = with_fallback(chain, lambda st: describe(for_series(db, st, s.id), context,
                                                               "this comic or manga series as a whole"),
                                    job="manual:series_describe")
            web = last_web()
        except AIError as exc:
            raise HTTPException(400, str(exc))
        if not text:
            raise HTTPException(404, "The AI does not know this series well enough to describe it")
        return {"text": text, "source": "ai"} | ({"web": web} if web else {})
    if source != "comicvine":
        raise HTTPException(400, "Unknown source")
    from ..services.comicvine import ComicVine, ComicVineError, series_summary

    vol_id = _series_volume_id(db, s)
    if not vol_id:
        raise HTTPException(400, "This series is not linked to ComicVine yet: match one of its comics first")
    try:
        cv = ComicVine(get_setting(db, "comicvine_api_key"), manual=True)  # the "Describe" button (0.46: manual)
        text = series_summary(cv.volume(vol_id))
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    if not text:
        raise HTTPException(404, "ComicVine has no description for this series")
    return {"text": text, "source": "comicvine"}


# ComicVine calls one "describe the issues" request may make; cached issues do not count (a 30-day cache).
ISSUE_TEXT_FETCH_LIMIT = 25


@router.post("/series/{series_id}/describe-issues")
def describe_series_issues(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Description proposals for the single issues of a series whose ComicVine volume has no text of its own.
    Only issues without a description (and not written by hand) are asked; TPBs and omnibuses are left alone.
    Nothing is saved: the user ticks the proposals to keep."""
    from ..models import CvCache, utcnow
    from ..services.comicvine import ComicVine, ComicVineError, metadata_from_issue
    from ..services.library import locked_fields

    s = db.get(Series, series_id)
    if s is None:
        raise HTTPException(404, "Series not found")
    _refuse_books_series(db, s)
    skipped = {"collected": 0, "has_description": 0, "unmatched": 0}
    candidates: list[Comic] = []
    for c in db.scalars(select(Comic).where(Comic.series_id == s.id, Comic.missing.is_(False))):
        if c.format in COLLECTED_FORMATS:
            skipped["collected"] += 1
        elif (c.summary or "").strip() or "summary" in locked_fields(c):
            skipped["has_description"] += 1
        elif not c.cv_issue_id:
            skipped["unmatched"] += 1
        else:
            candidates.append(c)
    candidates.sort(key=lambda c: (c.number_value if c.number_value is not None else math.inf, natural_key(c.file_name)))
    cached = set(db.scalars(select(CvCache.key).where(  # same key and lifetime as ComicVine.issue()
        CvCache.key.in_([f"issue/4000-{c.cv_issue_id}?" for c in candidates]),
        CvCache.fetched_at > utcnow() - timedelta(days=30))))
    try:
        # the series page's "describe the issues" button: the user's own action (0.46: manual)
        cv = ComicVine(get_setting(db, "comicvine_api_key"), manual=True) if candidates else None
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))

    def fetch() -> tuple[list[tuple[Comic, str | None]], int]:
        out, fetched, remaining = [], 0, 0
        for c in candidates:
            if f"issue/4000-{c.cv_issue_id}?" not in cached:
                if fetched >= ISSUE_TEXT_FETCH_LIMIT:  # throttled 1.2 s each: the rest waits for the next call
                    remaining += 1
                    continue
                fetched += 1
            out.append((c, metadata_from_issue(cv.issue(c.cv_issue_id) or {}, None).summary))
        return out, remaining

    try:
        results, remaining = fetch() if candidates else ([], 0)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))
    proposals = [{"comic_id": c.id, "number": c.number, "title": c.title, "text": text}
                 for c, text in results if text]
    return {"proposals": proposals, "skipped": skipped, "remaining": remaining}


@router.get("/tags")
def list_tags(library_id: int | None = None, limit: Annotated[int, Query(ge=1, le=100000)] = 200,
              search: Annotated[str | None, Query(alias="q", max_length=200)] = None, offset: Annotated[int, Query(ge=0)] = 0,
              with_total: bool = False, kind: Annotated[str | None, Query(pattern="^[a-z]{1,16}$")] = None,
              db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Tags by use, most used first. 0.73: ``q`` filters on the server (case, diacritics and
    punctuation ignored, every word must appear: "zolc" finds "Żółć"), ``offset`` pages; ``with_total`` answers
    ``{"items", "total", "offset"}`` (total = all tags matching), otherwise the plain list as before. 1.3: ``kind``
    lists one kind only (the Tags page asks for "tag": tags are universes, the other kinds are details)."""
    q = (
        select(Tag.kind, Tag.name, func.count(comic_tags.c.comic_id).label("n"))
        .join(comic_tags, comic_tags.c.tag_id == Tag.id)
        .join(Comic, Comic.id == comic_tags.c.comic_id)
        .where(Comic.missing.is_(False))
    )
    if library_id:
        q = q.where(Comic.library_id == library_id)
    if kind:
        q = q.where(Tag.kind == kind)
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    q = q.where(Comic.library_id.not_in(dump_ids))
    rows = db.execute(q.group_by(Tag.id).order_by(func.count(comic_tags.c.comic_id).desc())).all()
    merged: dict[str, dict] = {}  # "Deadpool" (character) and "deadpool" (user tag) are one tag
    for kind, name, count in rows:
        entry = merged.setdefault(name.lower(), {"kind": kind, "name": name, "count": 0, "kinds": []})
        entry["count"] += count
        if kind not in entry["kinds"]:
            entry["kinds"].append(kind)  # 1.3: the Tags page renames and deletes only an entry that is a tag
    found = sorted(merged.values(), key=lambda e: -e["count"])
    from ..services.dump_search import fold  # the Dump search's folding: "Żółć: Spider-Man" -> "zolc spider man"

    if words := fold(search).split():
        found = [e for e in found if all(w in fold(e["name"]) for w in words)]
    page = found[offset:offset + limit]
    return {"items": page, "total": len(found), "offset": offset} if with_total else page


@router.get("/tags/usage")
def tag_usage(name: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """How many comics and series carry a tag (1.3: kind "tag" of that name), for the delete confirmation."""
    from ..services.tags import usage

    out = usage(db, name)
    if out is None:
        raise HTTPException(404, "Tag not found")
    return out


@router.delete("/tags")
def delete_tag(name: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Deletes a tag (1.3: kind "tag" of that name; a ComicVine character or team of the name stays) from all
    comics and remembers it, so scans, default tags and suggestions do not add it back (services/tags.py). Sidecars are rewritten like after an edit;
    archives only through the usual write_comicinfo queue."""
    from .. import jobs
    from ..locks import DUMP_BUSY, DUMP_LOCK, DUMP_LOCK_WAIT, acquire_for_owner
    from ..models import Comic as ComicRow
    from ..services.tags import delete_tag as delete
    from ..services.tags import write_sidecars

    if not acquire_for_owner(DUMP_LOCK_WAIT):  # a scan or an accept may be writing the same sidecars
        raise HTTPException(409, DUMP_BUSY)
    try:
        out = delete(db, name, sidecars_now=False)
        if out is None:
            raise HTTPException(404, "Tag not found")
        db.commit()  # 0.32: the database first (the write lock for milliseconds), the sidecars after
        write_sidecars(db, list(db.scalars(select(ComicRow).where(ComicRow.id.in_(out["comic_ids"])))))
    finally:
        DUMP_LOCK.release()
    jobs.queue_comicinfo(out.pop("comic_ids"))
    return out



class TagComicsIn(BaseModel):
    name: str
    comic_ids: IdList
    kind: Annotated[str | None, Field(pattern="^[a-z]{1,16}$")] = None  # 1.3: what the tag page lists ("tag")


@router.post("/tags/remove-from")
def remove_tag_from(body: TagComicsIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.68: the tag page's "Remove tag from selected": only these comics lose the tag (every kind of the
    name); the tag stays and is not ignored. Under DUMP_LOCK like a delete; sidecars after the commit."""
    from ..services.tags import remove_from

    return _tag_write(db, lambda db: remove_from(db, body.name, body.comic_ids, body.kind))


@router.post("/tags/add-to")
def add_tag_to(body: TagComicsIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.68: the tag page's "Add comics": the tag added by hand (merged names -> the kept tag, answered in
    ``tag_aliases`` like the editors)."""
    from ..services.tags import add_to

    applied: list = []
    out = _tag_write(db, lambda db: add_to(db, body.name, body.comic_ids, applied=applied))
    return {**out, "tag_aliases": applied}


# --- 0.37: merging near-duplicate tags (services/tag_merge.py) ------------------------------------------

class TagMergeIn(BaseModel):
    target: str
    members: list[str]
    proposal_id: DbId | None = None  # the AI proposal this merge decides (marked applied)
    # the kind of tags to merge ("tag" from the Tags page); a proposal brings its own
    kind: Annotated[str | None, Field(pattern="^[a-z]{1,16}$")] = None


def _series_span(s: Series, comics) -> dict:
    from ..services import series_years

    return series_years.span(s.year, [c.year for c in comics if not c.missing], s.library.kind)


def _tag_write(db: Session, work):
    """``work(db)`` under DUMP_LOCK like a tag delete (a scan or an accept may write the same sidecars): the
    database first, the sidecars after the commit, then the ComicInfo.xml queue."""
    from .. import jobs
    from ..locks import DUMP_BUSY, DUMP_LOCK, DUMP_LOCK_WAIT, acquire_for_owner
    from ..services.tag_merge import write_sidecars

    if not acquire_for_owner(DUMP_LOCK_WAIT):
        raise HTTPException(409, DUMP_BUSY)
    try:
        try:
            out = work(db)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(400, str(exc)) from None
        db.commit()
        write_sidecars(db, list(db.scalars(select(Comic).where(Comic.id.in_(out["comic_ids"])))))
    finally:
        DUMP_LOCK.release()
    jobs.queue_comicinfo(out.pop("comic_ids"))
    return out


@router.post("/tags/merge")
def merge_tags(body: TagMergeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Merges tags into one (the user's decision, from an AI proposal or by hand): comics keep one tag, the
    merge is logged and can be undone (``/tags/merges/{id}/undo``)."""
    from ..models import TagMergeProposal
    from ..services import tag_merge

    proposal = None
    if body.proposal_id is not None:
        proposal = db.get(TagMergeProposal, body.proposal_id)
        if proposal is None or proposal.status != "pending":
            raise HTTPException(404, "This proposal was already decided")

    def work(session: Session) -> dict:
        out = tag_merge.merge(session, body.target, body.members, by=user.username, proposal_id=body.proposal_id,
                              sidecars_now=False, of_kind=proposal.kind if proposal is not None else body.kind,
                              new_aliases=proposal is not None or body.kind is None)
        if proposal is not None:
            proposal.status, proposal.decided_at = "applied", utcnow()
        return out

    return _tag_write(db, work)


@router.get("/tags/merges")
def tag_merges(before: Annotated[int, Query(ge=0, le=MAX_ID)] = 0, db: Session = Depends(get_db),
               user: User = Depends(require_admin)):
    """The merges made, newest first, a portion at a time (``before``: the id of the last one shown): every one can be
    undone, however old."""
    from ..models import TagMerge
    from ..services.tag_merge import merges

    return {"total": db.scalar(select(func.count(TagMerge.id))) or 0, "items": merges(db, before)}


@router.post("/tags/merges/{merge_id}/undo")
def undo_tag_merge(merge_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Puts the member tags back on exactly the comics that had them (services/tag_merge.undo)."""
    from ..services import tag_merge

    return _tag_write(db, lambda session: tag_merge.undo(session, merge_id, sidecars_now=False))


@router.get("/tags/merge-proposals")
def tag_merge_proposals(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.tag_merge import proposal_listing

    return proposal_listing(db)


class TagProposalIds(BaseModel):
    ids: IdList


@router.post("/tags/merge-proposals/reject")
def reject_tag_merge_proposals(body: TagProposalIds, db: Session = Depends(get_db),
                               user: User = Depends(require_admin)):
    from ..models import TagMergeProposal

    rows = db.scalars(select(TagMergeProposal).where(TagMergeProposal.id.in_(body.ids),
                                                     TagMergeProposal.status == "pending")).all()
    for p in rows:
        p.status, p.decided_at = "rejected", utcnow()
    db.commit()
    return {"rejected": len(rows)}


class TagCleanupIn(BaseModel):
    provider: str | None = None
    lang: str = "en"


@router.post("/tags/cleanup")
def start_tag_cleanup(body: TagCleanupIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The AI looks for near-duplicate tags (job ``tag_cleanup``, AI lane); what it finds waits for review."""
    from .. import jobs
    from ..services.ai import AIError
    from ..services.tag_merge import batches

    try:
        provider_chain(db, body.provider, body.lang)
    except AIError as exc:
        raise HTTPException(400, str(exc)) from None
    calls = batches(db)
    job_id = jobs.enqueue("tag_cleanup", {"provider": body.provider, "lang": "pl" if body.lang == "pl" else "en",
                                          "by": user.username}, by_owner=True)
    return {"job_id": job_id, "tags": sum(len(names) for _, names in calls), "calls": len(calls)}


# --- 0.37: natural-language search -> the /comics filters (services/ai_search.py) ------------------------

class AiSearchIn(BaseModel):
    text: str
    provider: str | None = None
    lang: str = "en"


@router.post("/search/ai")
def ai_search(body: AiSearchIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The search sentence as filters of ``/comics`` (whitelisted, checked). ``filters`` null: the page shows the
    plain search and ``notice`` says why (no AI, AI busy or too slow, nothing found). Never an error for that."""
    from ..services import ai_search as search

    if not (body.text or "").strip():
        raise HTTPException(400, "Type what you are looking for")
    return search.parse(db, body.text, body.provider, body.lang)

@router.get("/tags/ignored")
def ignored_tags(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Tags deleted on the Tags page: automatic sources skip them."""
    from ..services.tags import list_ignored

    return list_ignored(db)


@router.delete("/tags/ignored")
def allow_tag_again(name: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services.tags import allow_again

    if not allow_again(db, name):
        raise HTTPException(404, "Tag not found")
    db.commit()
    return {"ok": True}


@router.get("/tags/in-dump")
def tags_in_dump(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """How many Dump comics already carry tags: the tag list shows library comics only, so these
    appear there once their Dump proposals are accepted."""
    dump_ids = hidden_library_ids()  # the Dump and libraries switched off
    n = db.scalar(
        select(func.count(func.distinct(comic_tags.c.comic_id)))
        .join(Comic, Comic.id == comic_tags.c.comic_id)
        .where(of_libraries(db, dump_ids), Comic.missing.is_(False))
    ) or 0
    return {"comics": n}


@router.get("/search-links")
def search_links(db: Session = Depends(get_db), user: User = Depends(current_user)):
    links = [l for l in get_setting(db, "search_links") or []
             if isinstance(l, dict) and l.get("name") and "{query}" in str(l.get("url", ""))]
    main = get_setting(db, "main_search_link") or ""
    # the main engine (Admin -> Look and reading -> Search links): missing volumes on the series page open their search there
    return [l | {"main": l["name"] == main} for l in links]


@router.post("/series/{series_id}/plugins/{plugin_id}")
def check_series_plugin(series_id: PathId, plugin_id: str, db: Session = Depends(get_db),
                        user: User = Depends(require_admin)):
    from ..services.coverage import other_titles

    plugin = series_plugins.configured().get(plugin_id)
    if not plugin:
        raise HTTPException(404, "Series plugin not found")
    s = _series_for(db, series_id, user)
    if not open_library(s.library) or s.library.kind != plugin.kind:
        raise HTTPException(404, "Series not found")
    rows = _visible(select(Comic).options(*series_page_load()).where(Comic.series_id == s.id))
    comics = [c for c in series_order(list(db.scalars(rows))) if not c.special]
    name = s.name
    targets = missing_numbers(s, comics, other_titles(db, s.library_id, name), lookup=True)
    if not targets:
        raise HTTPException(400, "No numbered comics to check")
    db.close()  # release the connection before waiting for the plugin
    try:
        return series_plugins.check(plugin, name, targets)
    except series_plugins.LookupFailed:
        raise HTTPException(502, "Series lookup failed") from None


@router.get("/series/{series_id}/releases")
def series_releases(series_id: PathId, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Compares the issues we have with ComicVine's issue list of the matched volume(s)."""
    s = _series_for(db, series_id, user)
    _refuse_books_series(db, s)  # 0.29: no ComicVine for books, the check included
    comics = list(db.scalars(_visible(select(Comic).where(Comic.series_id == s.id))))
    volume_ids = sorted({c.cv_volume_id for c in comics if c.cv_volume_id} | ({s.cv_volume_id} if s.cv_volume_id else set()))
    if not volume_ids:
        return {"status": "unmatched", "volumes": []}
    try:  # the series page's "Check releases" button (0.46: manual)
        cv = ComicVine(get_setting(db, "comicvine_api_key"), manual=True)
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))

    def fetch():
        out = []
        for vid in volume_ids[:4]:
            volume = cv.volume(vid)
            issues = cv.volume_issues(vid)
            out.append((vid, volume, issues))
        return out

    try:
        fetched = fetch()
    except ComicVineError as exc:
        raise HTTPException(400, str(exc))

    from ..services import releases

    today = date.today().isoformat()
    manga = s.library.kind == KIND_MANGA  # a manga volume (tankobon) is ComicVine's "issue"
    volumes = []
    for vid, volume, issues in fetched:
        mine = [c for c in comics if c.cv_volume_id == vid or (len(volume_ids) == 1 and not c.cv_volume_id)]
        owned = releases.owned_numbers(mine, manga=manga)
        newer, missing = releases.compare(issues, owned, today)
        if manga and len(volume_ids) == 1 and user.is_admin:
            releases.remember(s, vid, newer)  # the Home shelf and the series page show it until the next check
        last = max(issues, key=lambda i: number_value(normalize_number(str(i.get("issue_number") or ""))) or -1, default=None)
        volumes.append({
            "volume_id": vid,
            "name": volume.get("name"),
            "start_year": volume.get("start_year"),
            "url": volume.get("site_detail_url"),
            "count_of_issues": volume.get("count_of_issues") or len(issues),
            "owned_issues": len(owned),
            "collected_only": not owned and any(c.format in COLLECTED_FORMATS for c in mine),
            "last_issue": {"number": last.get("issue_number"), "date": last.get("store_date") or last.get("cover_date")} if last else None,
            "newer": newer,
            "missing": missing[:200],
        })
    db.commit()
    return {"status": "ok", "volumes": volumes}


# --- tag suggestions ------------------------------------------------------------------------

@router.get("/tags/suggestions")
def tag_suggestions(db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not user.is_admin:
        return []
    groups: dict[str, dict] = {}
    # rows, not items: the page asks again every minute, and a large library has very many suggestions
    rows = db.execute(
        select(TagSuggestion.tag_key, TagSuggestion.tag_name, TagSuggestion.tag_kind, TagSuggestion.source,
               func.coalesce(Series.name, Comic.series_name).label("series"), Comic.id, Comic.number, Comic.title,
               Comic.cover_page, Comic.file_mtime, Comic.cover_source)
        .join(Comic, Comic.id == TagSuggestion.comic_id).outerjoin(Series, Series.id == Comic.series_id)
        .where(TagSuggestion.status == "pending", Comic.missing.is_(False))
        .order_by(TagSuggestion.tag_name, TagSuggestion.id).execution_options(yield_per=1000))
    for r in rows:
        g = groups.setdefault(r.tag_key, {"key": r.tag_key, "name": r.tag_name, "kind": r.tag_kind, "comics": []})
        g["comics"].append({"id": r.id, "series_name": r.series, "number": r.number, "title": r.title,
                            "cover_url": cover_url(r), "found_in": r.source})
    return sorted(groups.values(), key=lambda g: (-len(g["comics"]), g["name"].lower()))


class SuggestionDecision(BaseModel):
    key: str
    comic_ids: IdList | None = None  # None = the whole group


class SuggestionGroupsDecision(BaseModel):
    """0.68: several groups decided at once; each keeps its own ticked comics."""

    groups: list[SuggestionDecision] = Field(min_length=1, max_length=5000)


@router.post("/tags/suggestions/accept")
def accept_suggestions(body: SuggestionDecision, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return _accept_groups(db, [body])


def _pending(body: SuggestionDecision):
    q = select(TagSuggestion).where(TagSuggestion.tag_key == body.key, TagSuggestion.status == "pending")
    if body.comic_ids is not None:
        q = q.where(TagSuggestion.comic_id.in_(body.comic_ids))
    return q


def _accept_groups(db: Session, groups: list[SuggestionDecision]) -> dict:
    from .. import jobs
    from ..services.library import save_sidecar
    from ..services.tag_merge import add_tag, aliases

    accepted: dict[int, Comic] = {}
    count, decided = 0, 0
    table, applied = aliases(db), []
    for body in groups:
        rows = list(db.scalars(_pending(body)))
        for sug in rows:
            # 0.38: merged -> kept; 1.3: an accepted suggestion is a tag (kind "tag"), also next to a character of
            # that name (an older suggestion may name a character or a team)
            add_tag(db, sug.comic, "tag", sug.tag_name, table=table, applied=applied, same_kind=True)
            sug.status = "accepted"
            accepted[sug.comic.id] = sug.comic
            count += 1
        decided += bool(rows)
    db.flush()
    db.commit()  # 0.68: the database first, the sidecars after (many groups can touch many comics)
    for comic in accepted.values():
        try:
            save_sidecar(db, comic)
        except OSError as exc:  # the database has the tag; the comic's next write makes the sidecar
            log.warning("Sidecar of %s not written: %s", comic.path, exc)
    db.commit()
    jobs.queue_comicinfo(list(accepted))
    return {"accepted": count, "groups": decided, "comics": len(accepted), "tag_aliases": applied}


@router.post("/tags/suggestions/accept-many")
def accept_suggestion_groups(body: SuggestionGroupsDecision, db: Session = Depends(get_db),
                             user: User = Depends(require_admin)):
    """0.68: "Accept selected" on the Tags page: every group with its own ticked comics, one request."""
    return _accept_groups(db, body.groups)


@router.post("/tags/suggestions/dismiss-many")
def dismiss_suggestion_groups(body: SuggestionGroupsDecision, db: Session = Depends(get_db),
                              user: User = Depends(require_admin)):
    """0.68: "Dismiss selected": the whole of each group (comic_ids None) or only the listed comics."""
    count, decided = 0, 0
    for group in body.groups:
        rows = list(db.scalars(_pending(group)))
        for sug in rows:
            sug.status = "dismissed"
        count += len(rows)
        decided += bool(rows)
    db.commit()
    return {"dismissed": count, "groups": decided}


@router.post("/tags/suggestions/dismiss")
def dismiss_suggestions(body: SuggestionDecision, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    count = 0
    for sug in db.scalars(_pending(body)):
        sug.status = "dismissed"
        count += 1
    db.commit()
    return {"dismissed": count}


# --- values to pick from in edit fields (publisher, series, universe) ---------------------------------------

def _series_runs(db: Session, library_id: int | None, *, everything: bool = True) -> list[dict]:
    """The series picker's rows: one per series (same-name runs are separate rows), with the years it ran and what
    it holds ("Example Hero (2011-2014) - 36 issues, 7 editions"), most files first. ``everything`` False: only
    libraries every user may see. Database only."""
    from sqlalchemy import case

    from ..models import COLLECTED_FORMATS
    from ..services import series_years

    edition = case((Comic.format.in_(COLLECTED_FORMATS), 1), else_=0)
    q = select(Series.id, Series.name, Series.year, Series.library_id, func.count(Comic.id), func.sum(edition),
               func.max(Comic.year)) \
        .join(Comic, (Comic.series_id == Series.id) & Comic.missing.is_(False) & Comic.trashed.is_(False), isouter=True)
    if library_id:
        q = q.where(Series.library_id == library_id)
    if not everything:
        q = q.where(Series.library_id.not_in(hidden_library_ids()))
    kinds = dict(db.execute(select(Library.id, Library.kind)).all())
    rows = []
    for sid, name, year, lib, count, editions, last in db.execute(q.group_by(Series.id)):
        if not (name or "").strip():
            continue
        editions = int(editions or 0)
        rows.append({"id": sid, "name": name, "year": year, "library_id": lib, "count": count,
                     "editions": editions, "issues": count - editions,
                     **series_years.span(year, [last], kinds.get(lib))})
    rows.sort(key=lambda r: (-r["count"], r["name"].lower(), r["year"] or 0, r["id"]))
    return rows[:4000]


@router.get("/suggest/{field}")
def suggest_values(field: str, library_id: int | None = None, db: Session = Depends(get_db),
                   user: User = Depends(current_user), kind: str | None = None):
    """Existing values for a text field, most used first: clicking the field lists them, typing filters them
    (and any new value is still allowed). Database only. ``kind=book``: the field is a book's (a Dump card shown as
    a book before its library is a Books one)."""
    from ..services.library import UNIVERSES

    everything = user.is_admin  # others: nothing of the Dump and of switched-off libraries
    if library_id and not everything and not open_library(db.get(Library, library_id)):
        raise HTTPException(404, "Library not found")
    counts: Counter = Counter()
    if field == "publisher":
        q = select(Comic.publisher_name, func.count()).where(Comic.publisher_name.is_not(None), Comic.missing.is_(False))
        names = select(Publisher.name)
        if not everything:
            q = q.where(Comic.library_id.not_in(hidden_library_ids()))
            names = names.where(Publisher.id.in_(select(Series.publisher_id).where(
                Series.library_id.not_in(hidden_library_ids()))))
        for name, n in db.execute(q.group_by(Comic.publisher_name)):
            counts[name] += n
        for name in db.scalars(names):
            counts[name] += 0
    elif field == "series":
        return _series_runs(db, library_id, everything=everything)
    elif field == "title_group":  # the characters and titles of a comic library, then the known universes
        from ..services import universe_tags

        for groups in title_groups.of_library(db, library_id).values() if library_id else ():
            for _, name in groups:
                counts[name] += 1
        for name in universe_tags.display_names():
            counts[name] += 0
    elif field == "author":  # 0.56: book authors (display names), most books first
        from ..services import book_authors

        for row in book_authors.listing(db, everything=everything):
            counts[row["name"]] += row["books"]
    elif field == "cycle":  # 0.56: book cycles of the Books library (or the one asked)
        from ..services import book_cycles

        for i, name in enumerate(reversed(book_cycles.cycle_names(db, library_id, limit=2000,
                                                                          everything=everything))):
            counts[name] = max(counts[name], i + 1)
    elif field == "universe" and (kind == KIND_BOOK or (
            library_id and getattr(db.get(Library, library_id), "kind", None) == KIND_BOOK)):
        # 0.79: a Books library: the universes of books (and Dump cards); then the built-in book
        # universes the library does not use yet, never the comic ones (Marvel, DC)
        from ..services import book_universes

        names = book_universes.suggestions(db, everything=everything)
        for i, name in enumerate(names):
            counts[name] = len(names) - i
    elif field == "universe":
        used = select(Series.universe).where(Series.universe.is_not(None))
        for name in db.scalars(used if everything else used.where(Series.library_id.not_in(hidden_library_ids()))):
            counts[name] += 1
        for name in set(UNIVERSES.values()):
            counts[name] += 0
    else:
        raise HTTPException(404, "Unknown field")
    names = [n for n in counts if n and n.strip()]
    return sorted(names, key=lambda n: (-counts[n], n.lower()))[:2000]


# --- 0.53: book types (services/book_types.py, services/book_classify.py) ----------------------------------------

@router.get("/book-types")
def get_book_types(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The user's book types in their order with the number of books each (the Books filter, the editors);
    admins also get the AI pass's state."""
    from ..services import book_classify, book_types

    out = book_types.listing(db)
    if user.is_admin:
        from ..services import dump_book_types

        out["classify"] = book_classify.status(db)
        out["dump_classify"] = dump_book_types.status(db)
    return out


class BookTypeIn(BaseModel):
    name: str


class BookTypeRename(BaseModel):
    old: str
    new: str


class BookTypeDelete(BaseModel):
    name: str
    move_to: str | None = None
    clear: bool = False


class BookTypeOrder(BaseModel):
    names: list[str]


class BookClassifyIn(BaseModel):
    again: bool = False


def _book_type_write(db: Session, work):
    """A list change: the database first, then the sidecars of the books it changed."""
    from ..services import book_types
    from ..services.tags import write_sidecars

    try:
        changed = work(db)
    except book_types.TypeInUse as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except LookupError as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    db.commit()
    write_sidecars(db, changed or [])
    return {**book_types.listing(db), "books_changed": len(changed or [])}


@router.post("/admin/book-types")
def add_book_type(body: BookTypeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import book_types

    return _book_type_write(db, lambda s: book_types.add_type(s, body.name) and [])


@router.post("/admin/book-types/rename")
def rename_book_type(body: BookTypeRename, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Renames the type on the list and on every book carrying it."""
    from ..services import book_types

    return _book_type_write(db, lambda s: book_types.rename_type(s, body.old, body.new))


@router.post("/admin/book-types/delete")
def delete_book_type(body: BookTypeDelete, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """409 with the number of books when books carry it and neither ``move_to`` nor ``clear`` is given."""
    from ..services import book_types

    return _book_type_write(db, lambda s: book_types.delete_type(s, body.name, move_to=body.move_to,
                                                                   clear=body.clear))


@router.put("/admin/book-types/order")
def order_book_types(body: BookTypeOrder, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from ..services import book_types

    return _book_type_write(db, lambda s: book_types.reorder(s, body.names) and [])


@router.post("/admin/book-types/classify")
def classify_books(body: BookClassifyIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's "Ask the AI now": job ``book_classify`` (AI lane, the user's tier)."""
    from ..services import book_classify
    from ..services.ai_fill import providers_for

    if not providers_for(db):
        raise HTTPException(400, "No AI configured or switched on (Admin → Metadata and AI)")
    return {"job_id": book_classify.queue(db, again=body.again)}


@router.post("/admin/book-types/classify-dump")
def classify_dump_books(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The user's "Check the types of Dump books": job ``dump_book_types`` (AI lane, the user's tier)
    asks the AI again for the type of every book waiting in the Dump (services/dump_book_types.py). A run already
    queued or running is answered instead of a second one."""
    from ..services import book_types, dump_book_types
    from ..services.ai_fill import providers_for

    if not providers_for(db):
        raise HTTPException(400, "No AI configured or switched on (Admin → Metadata and AI)")
    if not book_types.type_list(db):
        raise HTTPException(400, "No book types yet (Admin → Libraries → Book types)")
    return {"job_id": dump_book_types.queue(db)}


# --- 0.62: several tags deleted at once (the Tags page's selection, the AI duplicates panel) --------------------------

class TagNames(BaseModel):
    names: list[str]


@router.post("/tags/delete-many")
def delete_many_tags(body: TagNames, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """0.62: the tags ticked on the Tags page deleted at once, as one ``tag_cleanup_apply`` job: each the
    same as the single delete (1.3: kind "tag" only; gone from every comic and sidecar, remembered in the ignored
    list)."""
    from .. import jobs
    from ..services.tags import MAX_DELETE, delete_names

    names = delete_names(body.names)
    if not names:
        raise HTTPException(400, "Nothing selected")
    if len(names) > MAX_DELETE:
        raise HTTPException(400, "Too many tags at once")
    return {"job_id": jobs.enqueue("tag_cleanup_apply", {"names": names, "by": user.username}, by_owner=True),
            "items": len(names)}


# --- 1.3: "Tidy tags": tags are universes (services/universe_cleanup.py) ------------------------------------------

class UniverseCleanupIn(BaseModel):
    books_to_genre: bool = True  # 1.3: a book's themes are genres
    owner_too: bool = True  # the user's own spelling of a universe becomes the list's name
    dismiss_suggestions: bool = True
    keep: list[Annotated[str, Field(max_length=255)]] = Field(default_factory=list, max_length=5000)


@router.post("/tags/universe-cleanup/preview")
def universe_cleanup_preview(body: UniverseCleanupIn, db: Session = Depends(get_db),
                             user: User = Depends(require_admin)):
    """What "Tidy tags" would do now with these options (nothing written): counts, the changes of each kind, the last
    runs. A POST only for the size of ``keep`` (the names the user ticked to keep)."""
    from ..services import universe_cleanup

    options = universe_cleanup.Options.from_raw(body.model_dump())
    return {**universe_cleanup.preview(db, options), "runs": universe_cleanup.runs(db)}


@router.post("/tags/universe-cleanup/apply")
def universe_cleanup_apply(body: UniverseCleanupIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """The tidy-up as one job (``tag_universe_cleanup``): the plan made again when it starts, every change logged."""
    from .. import jobs

    return {"job_id": jobs.enqueue("tag_universe_cleanup", {**body.model_dump(), "by": user.username},
                                   by_owner=True)}


@router.post("/tags/universe-cleanup/runs/{run_id}/undo")
def universe_cleanup_undo(run_id: PathId, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from .. import jobs
    from ..models import TagCleanupRun

    row = db.get(TagCleanupRun, run_id)
    if row is None:
        raise HTTPException(404, "This tag cleanup is not known")
    if row.undone_at is not None:
        raise HTTPException(400, "This tag cleanup was undone already")
    return {"job_id": jobs.enqueue("tag_universe_undo", {"run_id": run_id, "by": user.username}, by_owner=True)}


