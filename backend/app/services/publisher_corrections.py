"""Corrections of stored publishers (services/corrections.py), judged from the database only. How a publisher is spelled
is not their matter: Admin -> Tools -> Publisher names does that.

``publisher``, one proposal per item, the first that holds:

* the name is none: a shop, a self-publishing service, a placeholder, a login (``publisher_list``). The publisher its
  book catalogue names takes its place, or none;
* it names two: "Company - Imprint" is the imprint, "Company - Studio" the company (``publisher_list.split``);
* the file it came as names another one ("Example 01 (Image)");
* and only as hints, never ticked: an English comic under a Polish house, a comic whose publisher is not the one
  ComicVine has for its run, or not the one nearly all other issues of the run have. A company and its own imprint are
  no contradiction.

The series' publisher follows when no item of the series is left with the old one.

``series_publisher``: a series without a publisher, or with a name that is none, gets the one of its items.

A publisher the user typed, locked or picked in Publisher names is never questioned."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..models import FMT_ATTACHMENT, KIND_BOOK, KIND_COMIC, KIND_MANGA, Comic, IsbnCache, Library, Publisher, Series
from . import corrections
from .comicvine import cached_volume_publisher
from .filename_parser import parse_filename, series_key
from .language import from_publisher, known
from .language_corrections import label
from .library import get_or_create_publisher, locked_fields
from .publisher_list import entry_of, publisher_key, resolve, split
from .publishers import canonical

NONE = "This is a shop, a self-publishing service or a placeholder, no publisher"
JOINED = "The name joins a publisher with its imprint or studio"
NAMED = "The file name says the publisher"
POLISH = "An English comic under a Polish publisher"
COMICVINE = "ComicVine has another publisher for this run"
RUN = "Nearly all other issues of the run have another publisher"
ITEMS = "The items of the series have this publisher"

RUN_MIN, RUN_SHARE = 10, 0.9  # issues of a run in one language, and the share of the most common publisher


def _apart(a: str | None, b: str | None) -> bool:
    """Two publishers the shared list knows, and not a company with its imprint."""
    one, two = entry_of(a), entry_of(b)
    if one is None or two is None or one is two:
        return False
    return resolve(one.parent) is not two and resolve(two.parent) is not one


def _names(db: Session) -> Callable[[str | None, bool], str | None]:
    """``publishers.canonical``, each name asked once: thousands of items share a few hundred names."""
    @cache
    def right(name: str | None, book: bool) -> str | None:
        return canonical(db, name, book=book)

    return right


class _Runs:
    """The publishers of the library's comics, by series and language."""

    def __init__(self, db: Session):
        self.series: dict[tuple, Counter] = defaultdict(Counter)
        self.title: dict[tuple, Counter] = defaultdict(Counter)  # every run of a title
        for sid, key, library_id, language, name in db.execute(
                select(Series.id, Series.key, Series.library_id, Comic.language, Comic.publisher_name)
                .join(Comic, Comic.series_id == Series.id).join(Library, Library.id == Comic.library_id)
                .where(Library.kind.in_((KIND_COMIC, KIND_MANGA)), Comic.missing.is_(False), Comic.trashed.is_(False),
                       Comic.publisher_name.is_not(None))):
            self.series[sid, language][name] += 1
            self.title[library_id, key.split("@", 1)[0], language][name] += 1

    def most(self, comic: Comic) -> str | None:
        """The publisher nearly all issues of its run have."""
        names = self.series[comic.series_id, comic.language]
        name, n = names.most_common(1)[0] if names else (None, 0)
        return name if names.total() >= RUN_MIN and n >= RUN_SHARE * names.total() else None

    def english(self, comic: Comic) -> str | None:
        """The most common publisher of its series, else of the title's other runs, that is no Polish house."""
        for names in (self.series[comic.series_id, comic.language],
                      self.title[comic.library_id, comic.series.key.split("@", 1)[0], comic.language]):
            if found := next((name for name, _n in names.most_common() if from_publisher(name) != "pl"), None):
                return found
        return None


def _catalogue(db: Session) -> dict[str, list[str]]:
    """ISBN -> the publishers its catalogue records name."""
    out: dict[str, list[str]] = defaultdict(list)
    for row in db.scalars(select(IsbnCache)):
        try:
            record = json.loads(row.payload)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("publisher"):
            out[row.key.partition(":")[2]].append(str(record["publisher"]))
    return out


def _judge(comic: Comic, runs: _Runs, catalogue: dict[str, list[str]], spelled: Callable,
           online: Callable) -> tuple[str | None, str, bool] | None:
    """(publisher, reason, sure) when it is not the stored one."""
    name, book = comic.publisher_name, comic.library.kind == KIND_BOOK
    if spelled(name, book) is None:
        named = (spelled(other, book) for other in catalogue.get(comic.isbn or "", ()))
        return next((other for other in named if other), None), NONE, True
    if split(name) != name:
        return spelled(name, book), JOINED, True
    if comic.library.kind not in (KIND_COMIC, KIND_MANGA):
        return None
    named = parse_filename(Path(comic.original_name or comic.file_name).name).publisher
    if _apart(named, name):
        return spelled(named, False), NAMED, True
    if comic.series is None or comic.language != "en" or not known(comic):
        return None
    there = spelled(online(comic.series.cv_volume_id), False)
    if from_publisher(name) == "pl":
        return there or runs.english(comic), POLISH, False
    if _apart(there, name):
        return there, COMICVINE, False
    most = runs.most(comic)
    if _apart(most, name):
        return most, RUN, False
    return None


def _items(db: Session) -> Iterator[corrections.Fix]:
    runs, catalogue, spelled = _Runs(db), _catalogue(db), _names(db)
    online = cache(lambda volume_id: cached_volume_publisher(db, volume_id))  # asked once for all issues of a run
    rows = select(Comic).join(Library, Library.id == Comic.library_id).where(
        Library.is_dump.is_(False), Comic.missing.is_(False), Comic.trashed.is_(False), Comic.format != FMT_ATTACHMENT,
        Comic.publisher_name.is_not(None), Comic.publisher_name != "")
    for comic in corrections.in_portions(db, rows.options(joinedload(Comic.library), joinedload(Comic.series)), Comic.id):
        if "publisher_name" in locked_fields(comic):
            continue
        judged = _judge(comic, runs, catalogue, spelled, online)
        if judged and judged[0] != comic.publisher_name:
            new, reason, sure = judged
            yield corrections.Fix("comic", comic.id, label(comic), {"publisher_name": comic.publisher_name},
                                  {"publisher_name": new}, reason, sure)


def _apply_item(db: Session, fix: corrections.Fix) -> dict:
    comic = db.get(Comic, fix.entity_id)
    old = comic.publisher_name
    comic.publisher_name = fix.new["publisher_name"]
    series = comic.series
    if series is None or series.publisher is None or publisher_key(series.publisher.name) != publisher_key(old):
        return {}
    left = {publisher_key(name) for name in db.scalars(select(Comic.publisher_name).where(
        Comic.series_id == series.id, Comic.id != comic.id, Comic.trashed.is_(False),
        Comic.publisher_name.is_not(None)))}
    if publisher_key(old) in left:
        return {}
    kept = {"series": series.id, "publisher": series.publisher.name}
    _link(db, series, comic.publisher_name)
    return kept | {"followed": comic.publisher_name}


def _undo_item(db: Session, fix: corrections.Fix) -> None:
    comic, kept = db.get(Comic, fix.entity_id), fix.kept or {}
    comic.publisher_name = fix.old["publisher_name"]
    series = db.get(Series, kept["series"]) if "series" in kept else None
    if series is not None and publisher_key(_name(series)) == publisher_key(kept["followed"]):
        _link(db, series, kept["publisher"])


def _link(db: Session, series: Series, name: str | None) -> None:
    series.publisher = get_or_create_publisher(db, name)


def _name(series: Series) -> str | None:
    return series.publisher.name if series.publisher is not None else None


# --- series ---------------------------------------------------------------------------------------------------------

def _series(db: Session) -> Iterator[corrections.Fix]:
    held: dict[int, Counter] = defaultdict(Counter)
    for sid, name in db.execute(select(Comic.series_id, Comic.publisher_name).where(
            Comic.series_id.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False),
            Comic.publisher_name.is_not(None), Comic.publisher_name != "")):
        held[sid][name] += 1
    rows = {series_key(name): name for name in db.scalars(select(Publisher.name).order_by(Publisher.id.desc()))}
    known_names, spelled = set(rows.values()), _names(db)
    rows_of = select(Series).join(Library, Library.id == Series.library_id).where(
        Library.is_dump.is_(False)).options(joinedload(Series.publisher), joinedload(Series.library))
    for series in corrections.in_portions(db, rows_of, Series.id):
        stored, book = _name(series), series.library.kind == KIND_BOOK
        if stored is not None and spelled(stored, book) is not None:
            continue
        names = Counter()
        for name, n in held[series.id].items():
            if right := spelled(name, book):
                names[right] += n
        spellings = {publisher_key(name) for name in names}
        top = names.most_common(2)
        if len(spellings) > 1 and top[0][1] == top[1][1]:
            top = []  # nobody can tell
        new = top[0][0] if top else None
        if new and new not in known_names:  # the row it would join (``library.get_or_create_publisher``)
            new = rows.get(series_key(new), new)
        if new != stored:
            yield corrections.Fix("series", series.id, series.name, {"publisher_name": stored}, {"publisher_name": new},
                                  ITEMS if new else NONE, len(spellings) < 2)


def _current_series(db: Session, fix: corrections.Fix) -> dict:
    return {"publisher_name": _name(db.get(Series, fix.entity_id))}


def _apply_series(db: Session, fix: corrections.Fix) -> dict:
    _link(db, db.get(Series, fix.entity_id), fix.new["publisher_name"])
    return {}


def _undo_series(db: Session, fix: corrections.Fix) -> None:
    _link(db, db.get(Series, fix.entity_id), fix.old["publisher_name"])


corrections.register(corrections.Kind(
    "publisher", "Publishers",
    "Names that are no publisher, two names in one, and comics whose publisher does not fit their file name, their "
    "language, ComicVine or their run. One you typed or locked stays.", _items, _apply_item, _undo_item, order=50))
corrections.register(corrections.Kind(
    "series_publisher", "Series without a publisher",
    "They are missing from the publisher filter. The publisher is the one their items have.", _series, _apply_series,
    _undo_series, order=51, current=_current_series))
