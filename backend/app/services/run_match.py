"""A series is a run: the bridge between the run matcher (``series_match``) and the database.

``series_match`` answers "which run does this file belong to?" from plain records. This module builds those records
from the database (never from a file, never from the network), stores the answer on the Dump proposal
(``OrganizeItem.match_json``) and tells the accept where the file goes:

* **decided** (a join or a new run on evidence): the proposal shows the run with its reasons and the accept files
  into that run's series, whatever the edition's line is called. The line name is kept on the comic
  (``Comic.edition_line``) and its series name becomes the run's, so a later scan keeps it there
  (``library._assign_series``);
* **uncertain** (``abstain``): no automatic proposal. The card lists the candidates in the matcher's order and the
  accept waits for the user's pick (``set_choice``) or a start year typed on the card;
* **its collected list** (``contents``): an edition named after its story, whose title the library has no series of,
  goes to the run its list says it reprints when that is sure; an answer that is not sure is only shown on the card
  ("by its collected list"), and the user files it there with one click (``set_choice`` "c");
* **nothing to say** (one known run and nothing against it, the first files of a title): the rules of
  ``library._pick_run`` file it as before.

The accept re-asks the matcher against the library as it is at that moment (``before_accept``), refuses a silent
change of run, and checks the target run against the file (``series_match.check``): a run the file cannot belong
to needs the user's "accept anyway".

Only comics in comic libraries have runs: manga, books, magazines, specials and annuals are left to their own rules.
"""

from __future__ import annotations

import json
from functools import lru_cache
import logging
import time

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import KIND_COMIC, Comic, CvCache, Library, OrganizeItem, Series
from . import contents, creative_runs, series_match as M
from .fan_made import fan_made
from .filename_parser import number_value, parse_filename, series_key

log = logging.getLogger(__name__)

# 1.7: no "annual": annuals keep their own rules (a year series of annuals, library.annual_year), like specials
FORMATS = ("issue", "one_shot", "tpb", "omnibus", "story_arc", "unknown")
CHOOSE = "Uncertain which run this belongs to: choose the series on its card (or type a start year)"
CHANGED = "The library changed since this proposal was made: look at the series it proposes now"
EXACT_SOURCES = ("list", "comicvine", "owner")
MAX_CANDIDATES = 8


class RunMismatch(ValueError):
    """The file cannot belong to the run of the series it is being filed into (the user may accept anyway)."""


# ------------------------------------------------------------------------------------------- the catalogue

_catalogue: dict = {"stamp": None, "checked": 0.0, "data": {}}


def catalogue(db: Session) -> dict[int, dict]:
    """The cached ComicVine volumes (search results and volume details already in ``cv_cache``) as a catalogue of
    runs: id -> {name, start_year, count_of_issues, publisher}. A database read, never a request; kept in memory
    until the cache table changes."""
    now = time.monotonic()
    if _catalogue["stamp"] is not None and now - _catalogue["checked"] < 60:
        return _catalogue["data"]
    stamp = tuple(db.execute(select(func.count(CvCache.key), func.max(CvCache.fetched_at))).one())
    _catalogue["checked"] = now
    if stamp == _catalogue["stamp"]:
        return _catalogue["data"]
    data: dict[int, dict] = {}

    def add(vol) -> None:
        if not isinstance(vol, dict) or not vol.get("id") or not vol.get("name"):
            return
        try:
            vid, start = int(vol["id"]), int(vol.get("start_year") or 0)
        except (TypeError, ValueError):
            return
        if not start:
            return
        publisher = vol.get("publisher")
        known = data.get(vid, {})
        data[vid] = {"name": vol["name"], "start_year": start,
                     "count_of_issues": vol.get("count_of_issues") or known.get("count_of_issues") or 0,
                     "publisher": (publisher.get("name") if isinstance(publisher, dict) else publisher)
                     or known.get("publisher")}

    rows = db.execute(select(CvCache.payload).where(or_(CvCache.key.like("search?%"), CvCache.key.like("volume/%"),
                                                        CvCache.key.like("volumes?%"))))
    for (payload,) in rows:
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("results"), (list, dict)):
            parsed = parsed["results"]
        for vol in parsed if isinstance(parsed, list) else [parsed]:
            add(vol)
    _catalogue.update(stamp=stamp, data=data)
    return data


def forget_catalogue() -> None:
    _catalogue.update(stamp=None, checked=0.0, data={})


# --------------------------------------------------------------------------------------------- the records

_COLUMNS = (Comic.id, Comic.series_id, Comic.series_name, Comic.edition_line, Comic.format, Comic.number_value,
            Comic.year, Comic.title, Comic.language, Comic.creators_json, Comic.collected_json, Comic.cv_volume_id,
            Comic.volume, Comic.publisher_name, Comic.collected_status, Comic.file_name, Comic.original_name,
            Comic.collected_source)


@lru_cache(maxsize=65536)
def _name_line(name: str) -> str:
    return series_key(parse_filename(name).series)


def _file_line(fmt: str, original_name: str | None, file_name: str | None) -> str:
    """``Rec.file_line``: the line a collected edition's file is named after (the name it arrived with)."""
    name = original_name or file_name
    return _name_line(name) if fmt in M.COLLECTED and name else ""


def _people(creators_json: str | None) -> frozenset[str]:
    try:
        creators = json.loads(creators_json or "{}")
    except ValueError:
        return frozenset()
    if not isinstance(creators, dict):
        return frozenset()
    return M.person_keys(creators.get("writer"))


def _ranges(collected_json: str | None) -> tuple[dict, ...]:
    try:
        return tuple(r for r in json.loads(collected_json or "[]") if isinstance(r, dict))
    except ValueError:
        return ()


def _fmt(fmt: str | None) -> str:
    return "issue" if fmt in (None, "", "unknown") else fmt


def _row_rec(row) -> M.Rec:
    fmt = _fmt(row.format)
    fan = fan_made(row)
    return M.Rec(id=row.id, name=row.edition_line or row.series_name or "", fmt=fmt, number=row.number_value,
                 year=None if fan else row.year, title=row.title, language=row.language, writers=_people(row.creators_json),
                 ranges=_ranges(row.collected_json), cv_volume_id=row.cv_volume_id,
                 volume=row.volume if row.volume and row.volume >= 1930 else None, publisher=row.publisher_name,
                 pending=fmt in M.COLLECTED and row.collected_status == "pending",
                 file_line=_file_line(fmt, row.original_name, row.file_name), guessed=row.collected_source in M.GUESSED,
                 fan=fan)


def _item_year(item: OrganizeItem, comic: Comic) -> int | None:
    """The proposal's year; without one, the year the file got after it was proposed (a metadata match), unless the
    user emptied the field."""
    return item.year or (None if "year" in _edited(item) else comic.year)


def item_rec(item: OrganizeItem, comic: Comic) -> M.Rec:
    """The Dump file as its proposal describes it."""
    fmt = _fmt(item.format or comic.format)
    fan = fan_made(comic, fmt)
    return M.Rec(id=comic.id, name=item.series or comic.series_name or "", fmt=fmt,
                 number=number_value(item.number), year=None if fan else _item_year(item, comic), title=item.title,
                 language=comic.language,
                 writers=_people(comic.creators_json), ranges=_ranges(comic.collected_json),
                 cv_volume_id=comic.cv_volume_id, volume=comic.volume if comic.volume and comic.volume >= 1930 else None,
                 publisher=item.publisher or comic.publisher_name,
                 pending=fmt in M.COLLECTED and comic.collected_status == "pending",
                 file_line=_file_line(fmt, comic.original_name, comic.file_name),
                 guessed=comic.collected_source in M.GUESSED, fan=fan)


def comic_rec(comic: Comic) -> M.Rec:
    return _row_rec(comic)


def base_key(key: str | None) -> str:
    return (key or "").split("@", 1)[0]


_titles: dict[int, tuple] = {}  # library -> (made at, made from, known titles, runs the lists name)
TITLES_KEPT = 60.0  # seconds; an accept of many files does not read the library's titles again for each


def known_titles(db: Session, library_id: int, cat: dict) -> tuple[contents.Titles, contents.Counter]:
    """The titles a collected list is read with and the runs the library's editions name (``contents``)."""
    now = time.monotonic()
    kept = _titles.get(library_id)
    if kept is not None and kept[1] is cat and kept[2] is db.get_bind() and now - kept[0] < TITLES_KEPT:
        return kept[3], kept[4]
    rows = list(db.execute(select(*_COLUMNS).where(
        Comic.library_id == library_id, Comic.trashed.is_(False), Comic.missing.is_(False), Comic.book_id.is_(None),
        Comic.collected_json.is_not(None))))
    issues = select(Comic.id).where(Comic.series_id == Series.id, Comic.format.not_in(M.COLLECTED)).exists()
    names = list(db.scalars(select(Series.name).where(Series.library_id == library_id).order_by(issues.desc(),
                                                                                                Series.id)))
    titles = contents.Titles([v["name"] for v in cat.values()] + names)
    listed = contents.listed_runs([rec for r in rows if (rec := _row_rec(r)).collected], titles)
    _titles[library_id] = (now, cat, db.get_bind(), titles, listed)
    return titles, listed


def by_contents(db: Session, library_id: int, comic: Comic, rec: M.Rec,
                own: list[M.SeriesView]) -> tuple[contents.Answer, list] | None:
    """The run an edition's collected list says it reprints, when that is another title's than its name's, with the
    library's series of that title. Never when the library has a series of the edition's own name (``own``): the user
    keeps it, and the series report proposes the whole line at once."""
    if not rec.collected or not rec.ranges or any(v.members for v in own):
        return None
    cat = catalogue(db)
    with db.no_autoflush:
        titles, listed = known_titles(db, library_id, cat)
        views: dict[str, list] = {}

        def of(head: str) -> list[M.SeriesView]:
            if head not in views:
                views[head] = series_views(db, library_id, head, exclude=comic.id, cat=cat)
            return views[head]

        got = contents.answer(rec, titles, of, cat, file_name=comic.original_name or comic.file_name, listed=listed)
    return (got, of(got.main.head)) if got is not None else None


def series_views(db: Session, library_id: int, head: str, *, cv_volume_id: int | None = None,
                 exclude: int | None = None, cat: dict | None = None) -> list[M.SeriesView]:
    """The library's series of a head title (and the one linked to ``cv_volume_id``, whatever its name) with their
    files, as the matcher reads them."""
    where = or_(Series.key == head, Series.key.like(head.replace("%", "").replace("_", "") + "@%"))
    if cv_volume_id:
        where = or_(where, Series.cv_volume_id == cv_volume_id)
    rows = list(db.scalars(select(Series).where(Series.library_id == library_id, where).order_by(Series.id)))
    rows = [s for s in rows if base_key(s.key) == head or (cv_volume_id and s.cv_volume_id == cv_volume_id)]
    return build_views(db, rows, head, exclude=exclude, cat=cat)


def build_views(db: Session, rows: list[Series], head: str, *, exclude: int | None = None,
                cat: dict | None = None, members: dict[int, list] | None = None) -> list[M.SeriesView]:
    if not rows:
        return []
    cat = catalogue(db) if cat is None else cat
    if members is None:
        members = {}
        found = db.execute(select(*_COLUMNS).where(Comic.series_id.in_([s.id for s in rows]), Comic.trashed.is_(False),
                                                   Comic.missing.is_(False), Comic.book_id.is_(None)))
        for row in found:
            if row.id != exclude:
                members.setdefault(row.series_id, []).append(_row_rec(row))
    views = []
    for s in rows:
        # a series of this title's key is one of its runs, whatever the user renamed it to
        name = s.name if M.line_of(s.name or "").head == head and M.line_of(s.name or "").bare else \
            (head if base_key(s.key) == head else s.name or "")
        volumes = creative_runs.volumes_of(s)
        if volumes:
            # a creative run: one series, several volumes. The matcher sees each volume as a run of its own (all
            # with this series' id), so an issue of the 2014 volume is matched to that numbering
            by_volume: dict[int, list] = {v: [] for v in volumes}
            for m in members.get(s.id, []):
                named = M._range_year(m, head) if m.collected else None
                by_volume[creative_runs.volume_for(volumes, m.year, named or m.volume)].append(m)
            views += [M.SeriesView(id=s.id, name=name, members=by_volume[v], run=v, exact=True) for v in volumes]
            continue
        view = M.SeriesView(id=s.id, name=name, members=members.get(s.id, []), cv_volume_id=s.cv_volume_id)
        view.run, view.exact, _ = series_run(s, view.members, cat, head if base_key(s.key) == head else None)
        views.append(view)
    return views


def series_run(series: Series, members: list[M.Rec], cat: dict, head: str | None = None) \
        -> tuple[int | None, bool, str | None]:
    """(start year, exact, source) of the run a library series is, None when nobody knows: the stored run, its
    ComicVine volume, the user's start year, what its editions' collected lists name, else what its single issues
    say (the listed run they fit, or the first cover year of a run held from its start)."""
    head = head or base_key(series.key)
    if (volumes := creative_runs.volumes_of(series)):
        return volumes[0], True, "creative"
    if series.run_start:
        return series.run_start, series.run_source in EXACT_SOURCES, series.run_source or "cover"
    vol = cat.get(series.cv_volume_id) if series.cv_volume_id else None
    if vol and series_key(vol["name"]) == head and (vol.get("count_of_issues") or 0) >= M.MIN_RUN_ISSUES:
        return vol["start_year"], True, "comicvine"
    if series.year_locked and series.year_locked_by in (None, "owner") and series.year:
        return series.year, True, "owner"
    runs = _catalogue_years(cat, head)
    named: dict[int, int] = {}
    for m in members:
        if m.collected and (year := M._range_year(m, head)) is not None:
            named[year] = named.get(year, 0) + 1
    issues = sorted((m.number, m.year) for m in members if not m.collected and m.year and m.number is not None)
    if named:
        year, votes = max(named.items(), key=lambda kv: (kv[1], -kv[0]))
        if not issues or votes >= 2:
            return year, True, "list"
    if issues:
        # a #0 or #-1 can come out in the middle of a run: the first regular issue says when it began
        n, y = next((i for i in issues if i[0] >= 1), issues[0])
        could = [r for r in runs if M._could_publish(r, n, y)]
        if len(could) == 1:
            return could[0], True, "comicvine"
        near = [r for r in could if abs(r - y) <= 1 and n <= 24]
        if len(near) == 1:
            return near[0], True, "comicvine"
        if n <= M.USUAL:
            return y, False, "cover"
    return None, False, None


def _catalogue_years(cat: dict, head: str) -> list[int]:
    return sorted({v["start_year"] for v in M._volumes(cat, head)
                   if (v.get("count_of_issues") or 0) >= M.MIN_RUN_ISSUES})


# -------------------------------------------------------------------------------------------- the decision


def applies(db: Session, item: OrganizeItem, comic: Comic) -> bool:
    """The file is a comic going to a comic library: its series is a run."""
    library = db.get(Library, item.library_id) if item.library_id else None
    if library is None or library.is_dump or library.kind != KIND_COMIC:
        return False
    fmt = item.format or comic.format
    if fmt not in FORMATS or comic.special or comic.book_id:
        return False
    name = (item.series or "").strip()
    return bool(name) and not M.is_annual(name)


def load(item: OrganizeItem | None) -> dict:
    try:
        data = json.loads(item.match_json) if item is not None and item.match_json else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _store(item: OrganizeItem, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, sort_keys=True) if data else None
    if item.match_json != text:
        item.match_json = text


def decide(db: Session, item: OrganizeItem, comic: Comic) -> tuple[M.Decision, list[M.SeriesView], M.Rec]:
    rec = item_rec(item, comic)
    cat = catalogue(db)
    head = M.line_of(rec.name).head
    vol = cat.get(rec.cv_volume_id) if rec.cv_volume_id and not rec.collected else None
    heads = {head} | ({M.line_of(vol["name"]).head} if vol else set())
    views: list[M.SeriesView] = []
    seen: set[tuple] = set()
    with db.no_autoflush:
        for h in sorted(heads):
            for view in series_views(db, item.library_id, h, cv_volume_id=rec.cv_volume_id, exclude=comic.id, cat=cat):
                if (view.id, view.run) not in seen:  # (a creative run: one view per volume, one series id)
                    seen.add((view.id, view.run))
                    views.append(view)
    return M.decide(rec, views, catalogue=cat), views, rec


def refresh(db: Session, item: OrganizeItem, comic: Comic) -> dict:
    """Asks the matcher and stores its answer on the proposal (the user's pick among candidates is kept while its
    series exists). Returns the stored data ({} when the file has no runs)."""
    if not applies(db, item, comic):
        _store(item, {})
        return {}
    old = load(item)
    decision, views, rec = decide(db, item, comic)
    if _nothing_to_choose(decision, rec):
        # every known run is ruled out, or one run is left without enough for it: a question with one answer is
        # no question. The old rules file it (they may start a run of its own), and the accept check below warns
        # when they pick a run the file does not fit
        decision = M.Decision("new" if not decision.candidates or decision.reasons[-1:] == [M.NO_KNOWN_RUN]
                              else "join", None, None, "none", decision.reasons, decision.candidates)
    from .organizer import merged_home

    # a merge the user made covers the files that come later: only the file's own ComicVine series says more
    merged = merged_home(db, item, comic)
    if merged is not None and decision.action == "join" and rec.cv_volume_id and (
            linked := db.get(Series, decision.series_id or 0)) is not None and linked.id != merged.target.id \
            and linked.cv_volume_id == rec.cv_volume_id:
        merged = None
    if merged is not None:
        decision = M.Decision("join", merged.target.id, None, "strong", [merged.reason], [])
    book = by_contents(db, item.library_id, comic, rec, views) \
        if merged is None and not (decision.action == "join" and decision.strength in ("strong", "medium")) else None
    if book is not None and "series" in _edited(item):
        book[0].sure = False  # the user typed the series: the list is only shown
    if book is not None and book[0].sure:
        d = book[0].decision
        decision = M.Decision(d.action, d.series_id, d.run, "strong", book[0].reasons, d.candidates, exact=True)
        views, rec = book[1], book[0].rec
    by_id = {v.id: v for v in views}
    by_id.update({v.id: v for v in views if v.id == decision.series_id and v.run == decision.run})  # (its volume)
    candidates = []
    # volumes named like the file in each candidate series ("Omnibus v01–v04"): the hint on its chip
    named = M.same_name_volumes(rec, views)
    for run, series_id, score in decision.candidates[:MAX_CANDIDATES]:
        if run is None and series_id is None:
            continue
        candidates.append({"run": run, "series_id": series_id, "score": score,
                           "same_name": M.volumes_label(rec.fmt, named[series_id]) if series_id in named else None})
    data: dict = {"decision": {"action": decision.action, "series_id": decision.series_id, "run": decision.run,
                               "exact": decision.exact, "strength": decision.strength,
                               "reasons": decision.reasons[:6], "candidates": candidates}}
    if merged is not None:
        data["decision"]["merged"] = True
    if book is not None:
        d = book[0].decision
        if book[0].sure:
            data["decision"]["title"] = book[0].main.name
        else:
            data["contents"] = {"title": book[0].main.name, "series_id": d.series_id if d.action == "join" else None,
                                "run": d.run, "reasons": book[0].reasons[:3]}
    choice = old.get("choice")
    if isinstance(choice, dict) and (choice.get("run") or db.get(Series, choice.get("series_id") or 0) is not None):
        data["choice"] = choice
    target = _target(data)
    if target is not None:
        data["target"] = list(target)
    series_id = target[1] if target is not None and target[0] == "series" else None
    if target is None and decision.action != "abstain":
        series_id = _legacy_series(db, item, comic)  # what the old rules (or the user's start year) will pick
    if book is not None and (data.get("choice") or {}).get("title"):
        rec, by_id = book[0].rec, {v.id: v for v in book[1]}  # filed there by the user: checked as a book of that title
    level, reasons = (None, []) if merged is not None and series_id == merged.target.id else \
        _check(db, rec, series_id, by_id, item.library_id)
    if level:
        data["check"] = {"level": level, "reasons": reasons, "series_id": series_id}
    _store(item, data)
    return data


OTHER_BOOK = "the run already holds another book with this volume number"


def _nothing_to_choose(decision: M.Decision, rec: M.Rec) -> bool:
    if decision.action != "abstain":
        return False
    last = decision.reasons[-1] if decision.reasons else ""
    if not rec.collected and (all(c[0] is None for c in decision.candidates)
                              or last == "no known run of the title could have published it"):
        # a single issue no dated run could have published, next to series of editions nobody dated: the old
        # rules start its run (or join the editions of its year)
        return True
    if last in (M.NO_KNOWN_RUN, OTHER_BOOK):
        return True
    # at most one run is left that nothing weighty speaks against (-3: beyond its issues, other writers on the
    # same issues, a paperback line decades after them)
    return last == "not enough evidence for one run" \
        and sum(1 for c in decision.candidates if (c[2] or 0) > -3) <= 1


def _legacy_series(db: Session, item: OrganizeItem, comic: Comic) -> int | None:
    from .organizer import _joined_series

    saved, item.match_json = item.match_json, None  # (the answer being built is not stored yet)
    try:
        series = _joined_series(db, item, comic)
    except Exception:  # the check is advice: never in the way of a proposal
        log.debug("Run check: no series for proposal %s", item.id, exc_info=True)
        series = None
    finally:
        item.match_json = saved
    return series.id if series is not None else None


def _target(data: dict) -> tuple[str, int] | None:
    """The accept target the stored answer names: the user's pick, else a decision made on evidence."""
    choice = data.get("choice") or {}
    if choice.get("series_id"):
        return ("series", int(choice["series_id"]))
    if choice.get("run"):
        return ("year", int(choice["run"]))
    d = data.get("decision") or {}
    if d.get("strength") not in ("strong", "medium"):
        return None
    if d.get("action") == "join" and d.get("series_id"):
        return ("series", int(d["series_id"]))
    if d.get("action") == "new" and d.get("run"):
        return ("year", int(d["run"]))
    return None


def _edited(item: OrganizeItem) -> set[str]:
    try:
        return set(json.loads(item.edited_json or "[]"))
    except (ValueError, TypeError):
        return set()


def other_title(item: OrganizeItem | None) -> str | None:
    """The title of the run the edition's collected list names, when the file goes there (not the title of its name)."""
    data = load(item)
    choice = data.get("choice") or {}
    return choice.get("title") if choice else (data.get("decision") or {}).get("title")


def stored_target(item: OrganizeItem | None) -> tuple[str, int] | None:
    target = load(item).get("target")
    return (str(target[0]), int(target[1])) if isinstance(target, list) and len(target) == 2 else None


def uncertain(item: OrganizeItem | None) -> bool:
    """The matcher asked and the user has not answered (no pick, no start year)."""
    data = load(item)
    return (data.get("decision") or {}).get("action") == "abstain" and not data.get("choice") \
        and not (item is not None and item.run_year)


def _run_info(db: Session, series_id: int, by_id: dict[int, M.SeriesView], library_id: int) -> M.RunInfo | None:
    view = by_id.get(series_id)
    cat = catalogue(db)
    if view is None:
        series = db.get(Series, series_id)
        if series is None or series.library_id != library_id:
            return None
        built = build_views(db, [series], base_key(series.key), cat=cat)
        view = built[0] if built else None
    if view is None:
        return None
    head = M.line_of(view.name).head
    count = None
    if view.run is not None:
        count = max((v.get("count_of_issues") or 0 for v in M._volumes(cat, head)
                     if v["start_year"] == view.run), default=0) or None
        if count is not None and count < M.MIN_RUN_ISSUES:
            count = None
    return M.RunInfo(view.run, count=count, series=[view], exact=view.exact)


def _check(db: Session, rec: M.Rec, series_id: int | None, by_id: dict[int, M.SeriesView],
           library_id: int) -> tuple[str | None, list[str]]:
    if not series_id:
        return None, []
    run = _run_info(db, series_id, by_id, library_id)
    return M.check(rec, run) if run is not None else (None, [])


def set_choice(db: Session, item: OrganizeItem, value: str | None) -> None:
    """The user's pick on an uncertain card: "s:<series id>", "y:<run start year>", "c" (the run its
    collected list names), or empty for none."""
    data = load(item)
    data.pop("choice", None)
    text = (value or "").strip()
    if text.startswith("s:") and text[2:].isdecimal():
        series = db.get(Series, int(text[2:]))
        if series is None or series.library_id != item.library_id:
            raise ValueError("Series not found")
        data["choice"] = {"series_id": series.id}
    elif text.startswith("y:") and text[2:].isdecimal() and 1930 <= int(text[2:]) <= 2100:
        data["choice"] = {"run": int(text[2:])}
    elif text == "c" and (book := data.get("contents")):  # the run its collected list names
        data["choice"] = {"title": book["title"], **(
            {"series_id": book["series_id"]} if book.get("series_id") else {"run": book["run"]})}
    elif text:
        raise ValueError("Unknown choice")
    _store(item, data)


def forget_choice(item: OrganizeItem) -> None:
    """The proposal is about another title now (the user typed another series name, picked another library, matched the
    file by hand): a run picked among those of the old one says nothing about it. ``refresh`` answers anew."""
    data = load(item)
    if data.pop("choice", None) is not None:
        data.pop("target", None)
        _store(item, data)


def new_series_name(item: OrganizeItem | None) -> str | None:
    """The name of the run series a decided "new run" starts: the head title of the edition's line."""
    target = stored_target(item)
    if item is None or target is None or target[0] != "year":
        return None
    return M.head_title(other_title(item) or item.series or "") or None


# ----------------------------------------------------------------------------------------------- the accept


def filing_order(item: OrganizeItem) -> tuple:
    """Files accepted together are filed in the order they came out, so a new series starts with its first issue
    and gets that issue's year. Files without runs keep their order (all equal)."""
    decision = load(item).get("decision")
    if not decision:
        return 0, 0, 0
    year = item.year or 9999
    number = number_value(item.number)
    return item.run_year or decision.get("run") or year, year, 9999 if number is None else number


def before_accept(db: Session, item: OrganizeItem, comic: Comic, *, allow_mismatch: bool = False,
                  filed: set[int] | frozenset[int] = frozenset()) -> None:
    """Asks again against the library as it is now. ValueError: the matcher is uncertain and the user has not
    chosen, or the proposal's run changed; ``RunMismatch``: the file cannot belong to the target run.
    ``filed``: the series the same accept already filed files into. What this accept made itself is no change of the
    library: in a new monthly that began in autumn the issues dated next year are "a new run" of that year until
    #1 is filed, and then they join it."""
    if not applies(db, item, comic):
        if item.match_json:
            _store(item, {})
        return
    old = load(item).get("decision") or {}
    data = refresh(db, item, comic)
    if item.run_year:
        return  # the user's start year decides (``organizer.accept_target``)
    new = data["decision"]
    if not data.get("choice"):
        if new["action"] == "abstain":
            raise ValueError(CHOOSE)
        strong = ("strong", "medium")
        if old.get("strength") in strong and new["strength"] in strong and old.get("run") and new.get("run") \
                and (old["run"], old.get("title")) != (new["run"], new.get("title")) \
                and not (new["action"] == "join" and new.get("series_id") in filed):
            raise ValueError(CHANGED)
    check = data.get("check") or {}
    if check.get("level") == "impossible" and not allow_mismatch:
        raise RunMismatch("; ".join(check.get("reasons") or ["it cannot belong to that run"]))


def name_for_run(db: Session, item: OrganizeItem, comic: Comic, target: tuple[str, int] | None) -> None:
    """Before the comic is put into its series: when the matcher (or the user's pick) files an edition into a run
    whose name is not the edition's own ("Example Hero by Ann Writer" into "Example Hero"), the comic takes the
    run's name and keeps its own as its line."""
    if target is None or stored_target(item) != tuple(target):
        return
    if (load(item).get("decision") or {}).get("merged") and not load(item).get("choice"):
        return  # a merged series' file: named like the others of the merge (``merged_names.take``)
    own = (comic.series_name or "").strip()
    if target[0] == "series":
        series = db.get(Series, target[1])
        name = series.name if series is not None and series.library_id == item.library_id else None
        differs = name is not None and series_key(own) != base_key(series.key)
    else:
        name = M.head_title(other_title(item) or own)
        differs = bool(name) and series_key(name) != series_key(own)
    if name and differs:
        comic.edition_line = own[:512]
        comic.series_name = name


def after_accept(db: Session, item: OrganizeItem, comic: Comic) -> None:
    """The series a decided file joined learns its run's start year (never its shown year)."""
    data = load(item)
    series = db.get(Series, comic.series_id) if comic.series_id else None
    choice, d = data.get("choice") or {}, data.get("decision") or {}
    volumes = creative_runs.volumes_of(series)
    if volumes and comic.format not in M.COLLECTED and not comic.special:
        # a creative run holds several volumes: the issue takes its volume's start year ("2014 #1"), kept against
        # later scans, so the numberings never collide
        from .library import lock

        decided = d.get("run") if d.get("series_id") == series.id else None
        volume = decided if decided in volumes else creative_runs.volume_for(
            volumes, comic.year, creative_runs.volume_year(comic.volume))
        if volume is not None:
            comic.volume = volume
            lock(comic, "volume")
    if series is None or stored_target(item) is None:
        return
    run = choice.get("run") or (d.get("run") if not choice else None)
    if not run:
        return
    source = "owner" if choice else ("list" if d.get("exact") else "cover")
    if series.run_start is None or (source in EXACT_SOURCES and series.run_source not in EXACT_SOURCES):
        series.run_start, series.run_source = int(run), source
    if choice.get("run") and series.year == int(run):
        from . import series_rules

        # a run the user started by its year: that start year is the user's (like one typed on the card)
        series_rules.lock_year(series, int(run), series_rules.OWNER)


def stays_in_run(comic: Comic, current: Series | None, name: str) -> bool:
    """A comic filed into a run under its line name stays in that run's series whatever a scan reads as its
    series name: the name is one of that title's lines, or the very line it was filed under (an edition named after its
    story, in the run it reprints)."""
    if current is None or not comic.edition_line:
        return False
    head = base_key(current.key)
    return head in (M.line_of(name).head, M.line_of(comic.edition_line).head, series_key(name)) \
        or series_key(name) == series_key(comic.edition_line)


# ------------------------------------------------------------------------------------------------- the card


def card(db: Session | None, item: OrganizeItem | None) -> dict | None:
    """What the Dump card shows of the matcher's answer: the decided run, or the candidates of an uncertain one."""
    data = load(item)
    d = data.get("decision")
    if not d or item is None:
        return None
    ids = {c["series_id"] for c in d.get("candidates") or [] if c.get("series_id")}
    if (data.get("contents") or {}).get("series_id"):
        ids.add(data["contents"]["series_id"])
    target = stored_target(item)
    if target is not None and target[0] == "series":
        ids.add(target[1])
    check = data.get("check") or None
    if check and check.get("series_id"):
        ids.add(check["series_id"])
    names: dict[int, tuple] = {}
    if db is not None and ids:
        counts = dict(db.execute(select(Comic.series_id, func.count(Comic.id)).where(
            Comic.series_id.in_(ids), Comic.trashed.is_(False), Comic.missing.is_(False)).group_by(Comic.series_id)).all())
        for s in db.scalars(select(Series).where(Series.id.in_(ids))):
            names[s.id] = (s.name, s.year, counts.get(s.id, 0))
    head = M.head_title(other_title(item) or item.series or "")
    book = data.get("contents")
    if book and book.get("series_id") and book["series_id"] not in names:
        book = None
    candidates = []
    for c in d.get("candidates") or []:
        sid, run = c.get("series_id"), c.get("run")
        if sid and sid not in names:
            continue
        name, year, count = names.get(sid, (head, run, 0))
        candidates.append({"choice": f"s:{sid}" if sid else f"y:{run}", "series_id": sid, "run": run, "name": name,
                           "year": run or year, "count": count, "score": c.get("score"),
                           "same_name": c.get("same_name")})
    choice = data.get("choice") or {}
    out = {
        "action": d.get("action"), "run": d.get("run"), "strength": d.get("strength"),
        "reasons": d.get("reasons") or [], "candidates": candidates,
        "uncertain": uncertain(item),
        # the run its collected list names, when that is not sure: offered, never taken by itself
        "contents": {"choice": "c", "series_id": book["series_id"], "new": not book["series_id"],
                     "name": names[book["series_id"]][0] if book["series_id"] else M.head_title(book["title"]),
                     "year": book["run"], "count": names[book["series_id"]][2] if book["series_id"] else 0,
                     "reasons": book["reasons"]} if book and not choice else None,
        "choice": "c" if choice.get("title") else f"s:{choice['series_id']}" if choice.get("series_id") else f"y:{choice['run']}" if choice.get("run") else None,
        "target": None, "check": None,
        "line": item.series if target is not None and not d.get("merged") and series_key(head) != series_key(item.series or "") else None,
    }
    if target is not None:
        if target[0] == "series" and target[1] in names:
            name, year, count = names[target[1]]
            # the run's start year: the decision's, else (the user's pick) the candidate's, else the shown year
            run = next((c.get("run") for c in d.get("candidates") or [] if c.get("series_id") == target[1]), None) \
                if choice else d.get("run")
            out["target"] = {"series_id": target[1], "name": name, "year": run or year, "count": count, "new": False}
        elif target[0] == "year":
            out["target"] = {"series_id": None, "name": head, "year": target[1], "count": 0, "new": True}
    if check:
        sid = check.get("series_id")
        out["check"] = {"level": check.get("level"), "reasons": check.get("reasons") or [],
                        "series": names[sid][0] if sid in names else None,
                        "year": names[sid][1] if sid in names else None}
    return out


def refresh_uncertain(db: Session) -> int:
    """The Dump proposals waiting for the user's pick of a run (an uncertain answer, no pick yet) are asked again, so
    a rule added since (volumes named like the file) can answer them. A pick the user made stays. Database only;
    the number asked again."""
    rows = db.execute(select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id).where(
        OrganizeItem.status.in_(("proposed", "error")), OrganizeItem.match_json.is_not(None))).all()
    done = 0
    for item, comic in rows:
        if uncertain(item):
            refresh(db, item, comic)
            done += 1
    return done


def refresh_title(db: Session, library_id: int, name: str, *, skip: int | None = None) -> int:
    """After an accept: the proposals still in the Dump for the same head title are asked again (the library they
    were decided against has changed). Database only."""
    head = M.line_of(name or "").head
    if not head:
        return 0
    rows = db.execute(select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id).where(
        OrganizeItem.library_id == library_id, OrganizeItem.status.in_(("proposed", "error")),
        OrganizeItem.series_key.like(head.replace("%", "").replace("_", "") + "%"))).all()
    done = 0
    for item, comic in rows:
        if item.id == skip or M.line_of(item.series or "").head != head:
            continue
        before = item.match_json
        refresh(db, item, comic)
        done += before != item.match_json
    return done
