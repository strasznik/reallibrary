"""The series consistency report: where the library does not follow "a series is a run", as proposals to accept.

On request (Admin -> Tools), from the database only: no file is read, nothing is scanned, nothing changes until the
user accepts a group. The report first takes the files whose run is certain (an edition whose collected list names
the run's year, an issue matched to a listed ComicVine volume, an issue that fits its own series' run) as a clean
reference, asks the run matcher (``series_match``) about every other file against that reference, and compares
each answer with the series the file sits in. One group = one target series:

* **MERGE** - whole series whose files all belong to the target's run (a creator line, a fragment);
* **MOVE** - some files of a series belong to another run's series;
* **NEW SERIES** - the files' run has no series yet ("Example Hero (1964)");
* **BACK TO DUMP** - a file cannot belong to its series' run and the matcher cannot name its run: the user files
  it again;
* **MERGE** also puts a run back together that is stored as several series of one title and one start year
  (``_same_run``: an applied AI split once gave every single issue a series of its own). The start-year lock those
  series carry came with the split, so it does not keep them out;
* an edition whose collected list holds another title's issues than its name says ("Example Hero: The Long Night" that
  reprints "Example Hero (1974) #12-17") goes to that title's run, also as one of the actions above (``contents``);
* **CHECK SERIES RUN** - most of a series contradicts its own year or ComicVine link: nothing is proposed, the
  user looks at the series.

What a user decided stays as it is and is only listed, unless an edition's own collected list names another run: then it
is offered in a group of its own (``by_hand``) that is never part of "accept all". Such decisions are: merged or pinned series, a start year typed in the Dump or
set on a series, a run picked among the candidates on a Dump card, a series name set in the editor, an applied run
check. A series name typed on a Dump card is not a
run decision: such files are part of the proposals and keep the typed name as their line name.

Accepting a group changes the database only (series membership, the run's name on the comic, the old name as its
line); folders follow at the next "Tidy up folders". Every accepted group is logged (``SeriesFix``) and can be
undone, except Back to the Dump, which moves files.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import Counter, defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import (KIND_COMIC, Comic, Library, OrganizeItem, RunCheck, Series, SeriesFix, SeriesMerge, VariantCover,
                      utcnow)
from . import contents, creative_runs, run_match, series_match as M, series_row
from .filename_parser import series_key
from .run_match import base_key

log = logging.getLogger(__name__)

MERGE, MOVE, NEW, BACK, CHECK, CREATIVE = "merge", "move", "new", "back", "check", "creative"
NEAR = "the run years differ by one: the same run under another year, or the title's next run? Check first"
NEAR_NEW = "another run of this title starts a year from this one: one run under two years, or two runs? Check first"
ONE_RUN = "the same title and start year: one run stored as several series"
LINE_SPLIT = "this line splits across runs: its volumes go to different series here. Check first"
YEAR_SET, YEAR_TYPED = "start year set on the series", "start year typed in the Dump"
BY_HAND = "This group includes a series you decided: accept it on its own"
UNCONFIRMED = "not confirmed by ComicVine or the AI: accept only when you know it is one creative run"
TWO_VOLUMES = "its list starts at #1 twice: it collects two volumes of the title"
STRAYS = "its series also holds files of another run: accept the group that moves them first, then run the report again"
FILE = "series_report.json"
MAX_ITEMS = 400  # files listed per group in the answer (all of them are accepted)
GONE = "This group is no longer in the report: run it again"
NOTHING = "None of its files is where the report saw it: run the report again"
_VARIANTS = "_variants"  # in a stored source row (``series_row.values``): its variant covers, which follow its comics
_TARGET_FIELDS = ("name", "name_locked", "name_locked_by", "creative_json", "run_start", "run_source")
_lock = threading.Lock()

_COLUMNS = run_match._COLUMNS + (Comic.locked_fields_json, Comic.special, Comic.library_id,
                                 Comic.cv_issue_id)


# ------------------------------------------------------------------------------------------------ storage


def _path():
    return get_config().data_dir / FILE


def load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict) -> None:
    path = _path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------------------------- the report


def _json_set(text: str | None) -> set[str]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return set()
    return set(value) if isinstance(value, list) else set()


def _content(g: dict) -> tuple:
    """What a group is, whatever its title and writer are keyed by: a skipped one stays skipped when only that changed."""
    target = g["target"]
    return (g["library_id"], g["action"], target.get("series_id"), target.get("run") if target.get("new") else None,
            tuple(target.get("volumes") or ()), tuple(sorted(i["id"] for i in g["items"])))


def build(db: Session, progress=None) -> dict:
    """The report of every comic library, stored for the page (``load``). Skipped groups stay skipped."""
    groups: list[dict] = []
    owner: list[dict] = []
    pairs: list[dict] = []  # creative-run pairs the AI has no answer for yet
    stats: Counter = Counter()
    cat = run_match.catalogue(db)
    for library in db.scalars(select(Library).where(Library.kind == KIND_COMIC, Library.is_dump.is_(False))):
        if progress:
            progress(f"Reading the series of {library.name}")
        _library(db, library, cat, groups, owner, stats, pairs)
    # a file in a creative-run group is offered there only: plain groups hide it while that group is pending
    for g in groups:
        if g["action"] != CREATIVE:
            for c in (c for c in groups if c["action"] == CREATIVE and c["library_id"] == g["library_id"]):
                both = sorted({i["id"] for i in g["items"]} & {i["id"] for i in c["items"]})
                if both:
                    g.setdefault("shadow", {})[c["id"]] = both
    order = {"high": 0, "medium-high": 1, "medium": 2}
    groups.sort(key=lambda g: (order.get(g["confidence"], 3), g["action"] in (BACK, CHECK), -g["count"],
                               g["target"]["name"].lower()))
    with _lock:
        old = load()
        hidden = set(old.get("skipped") or [])
        same = {_content(g) for g in old.get("groups") or [] if g["id"] in hidden}
        data = {"generated_at": utcnow().isoformat(), "groups": groups, "owner": owner[:500],
                "owner_count": len(owner), "stats": dict(stats), "creative_pairs": pairs,
                "skipped": [g["id"] for g in groups if g["id"] in hidden or _content(g) in same]}
        save(data)
    return data


def _library(db: Session, library: Library, cat: dict, groups: list, owner_out: list, stats: Counter,
             pairs: list | None = None) -> None:
    series = {s.id: s for s in db.scalars(select(Series).where(Series.library_id == library.id))}
    rows = [r for r in db.execute(select(*_COLUMNS).where(
        Comic.library_id == library.id, Comic.trashed.is_(False), Comic.missing.is_(False), Comic.book_id.is_(None),
        Comic.series_id.is_not(None))) if r.series_id in series]
    if not rows:
        return
    edited: dict[int, set[str]] = {}
    picked: set[int] = set()  # the user picked the run among the matcher's candidates on the Dump card
    for cid, text, match in db.execute(
            select(OrganizeItem.comic_id, OrganizeItem.edited_json, OrganizeItem.match_json)
            .join(Comic, Comic.id == OrganizeItem.comic_id).where(Comic.library_id == library.id)):
        edited[cid] = _json_set(text)
        if match and '"choice"' in match:
            picked.add(cid)
    merged = set(db.scalars(select(SeriesMerge.target_id).where(SeriesMerge.library_id == library.id,
                                                                SeriesMerge.undone_at.is_(None))))
    checked = set(db.scalars(select(RunCheck.series_id).where(RunCheck.decided.is_not(None),
                                                              RunCheck.series_id.is_not(None))))
    recs = {r.id: run_match._row_rec(r) for r in rows}
    members: dict[int, list] = defaultdict(list)
    for r in rows:
        members[r.series_id].append(r)

    def series_owner(sid: int) -> list[str]:
        s, out = series[sid], []
        if s.name_locked:
            out.append("series merged or joined" if s.name_locked_by == "merge" else "series name pinned")
        if s.year_locked and s.year_locked_by in (None, "owner"):
            out.append(YEAR_SET)
        if sid in merged and "series merged or joined" not in out:
            out.append("series merged or joined")
        if sid in checked:
            out.append("run check applied")
        return out

    def item_owner(r) -> list[str]:
        out = []
        marks = edited.get(r.id, set())
        if "run_year" in marks:
            out.append(YEAR_TYPED)
        if r.id in picked:
            out.append("run picked in the Dump")
        if "series_name" in _json_set(r.locked_fields_json) and "series" not in marks:
            out.append("series name set in the editor")
        return out

    def typed(r) -> bool:  # a name typed on a Dump card: a line name to keep, not a run decision
        return "series_name" in _json_set(r.locked_fields_json) and "series" in edited.get(r.id, set())

    head_of = {r.id: M.line_of(recs[r.id].name).head for r in rows}
    runs_of_head: dict[str, list[int]] = {}

    def listed(head: str) -> list[int]:
        if head not in runs_of_head:
            runs_of_head[head] = run_match._catalogue_years(cat, head)
        return runs_of_head[head]

    run: dict[int, tuple] = {}
    for sid, ms in members.items():
        run[sid] = run_match.series_run(series[sid], [recs[m.id] for m in ms], cat)
    # the files whose run is certain: the clean reference
    views: dict[str, dict[int, M.SeriesView]] = defaultdict(dict)
    anchor: dict[int, tuple[int, str, bool]] = {}
    suspect: dict[int, str] = {}

    def ref(head: str, year: int, name: str) -> M.SeriesView:
        if year not in views[head]:
            views[head][year] = M.SeriesView(id=-(len(views[head]) + 1), name=M.head_title(name) or name, run=year,
                                             exact=True)
        return views[head][year]

    skipped = set()
    for r in sorted(rows, key=lambda r: r.id):
        rec, head = recs[r.id], head_of[r.id]
        if r.special or M.is_annual(rec.name) or r.format not in run_match.FORMATS or not head:
            skipped.add(r.id)
            continue
        year = why = None
        sure = True
        if rec.collected:
            if (named := M._range_year(rec, head)) is not None:
                year, why = named, "its collected list names the run"
        else:
            vol = cat.get(rec.cv_volume_id) if rec.cv_volume_id else None
            known = run.get(r.series_id)
            if vol and series_key(vol["name"]) == head and (vol.get("count_of_issues") or 0) >= M.MIN_RUN_ISSUES:
                year, why = vol["start_year"], "its ComicVine volume"
                sure = rec.number is None or not rec.year or M._could_publish(year, rec.number, rec.year)
            elif known and known[0] is not None and base_key(series[r.series_id].key) == head:
                start = known[0]
                fits = rec.number is None or not rec.year or M._could_publish(start, rec.number, rec.year) \
                    or (not known[1] and M._could_publish(start - 1, rec.number, rec.year))
                if fits:
                    year, why, sure = start, "an issue of its series' run", known[2] == "list" or bool(
                        series[r.series_id].cv_volume_id)
                else:
                    suspect[r.id] = f"#{rec.number:g} of {rec.year} cannot be an issue of the {start} run"
        if year is not None:
            ref(head, year, rec.name).members.append(rec)
            anchor[r.id] = (year, why, sure)
    # the matcher's answer for the rest, against the reference
    decided: dict[int, tuple] = {}
    for r in rows:
        if r.id in skipped:
            continue
        if r.id in anchor:
            year, why, sure = anchor[r.id]
            decided[r.id] = (year, "strong" if sure else "medium", [why])
            continue
        rec, head = recs[r.id], head_of[r.id]
        d = M.decide(rec, list(views[head].values()), catalogue=cat)
        if d.action in ("join", "new") and d.run is not None and d.strength in ("strong", "medium"):
            decided[r.id] = (d.run, d.strength, d.reasons)
        else:
            decided[r.id] = (None, d.action, d.reasons)
    by_head: dict[str, list[int]] = defaultdict(list)
    for sid in members:
        by_head[base_key(series[sid].key)].append(sid)
    by_year: set[int] = set()

    def volumes(sid: int) -> list[int]:
        return creative_runs.volumes_of(series[sid])

    def best(hits: list[int]) -> int:
        return max(hits, key=lambda sid: (bool(series_owner(sid)), bool(run.get(sid) and run[sid][1]),
                                          any(not recs[m.id].collected for m in members[sid]), len(members[sid]), -sid))

    def two_runs(head: str, a: int, b: int) -> bool:
        """Runs a year apart that are two runs: ComicVine lists both, or the collected lists name each."""
        return {a, b} <= set(listed(head)) or contents.two_runs(in_lists, head, a, b)

    def target_of(head: str, year: int) -> tuple[int | None, bool]:
        """(the series of the run that starts in ``year``, whether it is only a year off). A year off is never the
        same run by itself: such a target is a "check first", and no target at all when each of the two years
        is known as a run's (``two_runs``)."""
        mine = by_head.get(head, [])
        hits = [sid for sid in mine if (run.get(sid) and run[sid][0] == year) or year in volumes(sid)]
        if hits:
            return best(hits), False
        # a series of the title nobody dated that shows this year: the run's home
        hits = [sid for sid in mine if (not run.get(sid) or run[sid][0] is None) and series[sid].year == year
                and not any(m.id in suspect for m in members[sid])]
        # its run was only read off its covers (a first issue missing, a wrong date): the year it shows is as good
        # when most of its issues could be that run's
        hits = hits or [sid for sid in mine if run.get(sid) and not run[sid][1] and series[sid].year == year
                        and _shows_run(members[sid], recs, year)]
        if hits:
            by_year.update(hits)
            return best(hits), False
        hits = [sid for sid in mine if run.get(sid) and run[sid][0] is not None and abs(run[sid][0] - year) == 1
                and not two_runs(head, run[sid][0], year)]
        return (best(hits), True) if hits else (None, False)

    # what the editions hold, when it is another title's run than their name's
    titles = contents.Titles([v["name"] for v in cat.values()]
                             + [series[sid].name for sid in members if any(not recs[m.id].collected for m in members[sid])]
                             + [s.name for s in series.values()])
    editions = [r for r in rows if recs[r.id].collected and r.id not in skipped]
    in_lists = contents.listed_runs([recs[r.id] for r in editions], titles)
    held: dict[int, contents.Answer] = {}
    for r in editions:
        if r.id not in anchor and not volumes(r.series_id):
            got = contents.answer(recs[r.id], titles, lambda h: list(views[h].values()) if h in views else [], cat,
                                  file_name=r.file_name, listed=in_lists)
            if got is not None:
                held[r.id] = got
    split_books, follow = contents.lines(
        [(r.series_id, recs[r.id]) for r in editions], held, titles,
        lambda rec: rec.id in anchor or decided.get(rec.id, (None,))[0] is not None)

    lead, going = _same_run(series, members, recs, run, decided, head_of, series_owner, item_owner, best)
    plan: dict[tuple, list] = defaultdict(list)
    title_of: dict[tuple[str, int], str] = {}  # (title key, run year) -> the name of a run only the lists know
    for r in rows:
        if r.id in going and not (r.id in held and held[r.id].sure):  # (its list says more than its name)
            sid = r.series_id
            plan[("to", sid, lead[sid], base_key(series[lead[sid]].key))].append((r, going[r.id], [ONE_RUN], False))
            continue
        if r.id not in decided:
            continue
        year, strength, why = decided[r.id]
        sid, head = r.series_id, head_of[r.id]
        if (book := held.get(follow.get(r.id, r.id))) is not None:
            head, year = book.main.head, book.decision.run
            strength = "strong" if book.sure and r.id in held and r.id not in split_books else "medium"
            why = book.reasons if r.id in held else [contents.LINE, *book.reasons[:1]]
            title_of[(head, year)] = book.main.name
        own = series_owner(sid) + item_owner(r)
        if year is None:
            known, bad = run.get(sid), suspect.get(r.id)
            rec = recs[r.id]
            if not bad and known and known[0] is not None and rec.collected and base_key(series[sid].key) == head:
                span = M._span(rec, head)
                count = max((v.get("count_of_issues") or 0 for v in M._volumes(cat, head)
                             if v["start_year"] == known[0]), default=0)
                if rec.year and known[0] > rec.year + 1:
                    bad = f"printed in {rec.year}, before the {known[0]} run of its series began"
                elif span and count >= M.MIN_RUN_ISSUES and span[1] > count + 1 and known[1]:
                    bad = f"collects up to #{span[1]:g}, the {known[0]} run has {count} issues"
            if bad:
                if own:
                    owner_out.append(_owner_row(r, series[sid], own, None, [bad]))
                else:
                    plan[(BACK, sid, None, head)].append((r, "medium", [bad], False))
            continue
        if strength == "strong" and recs[r.id].collected and _restarts(recs[r.id], head):
            strength, why = "medium", [TWO_VOLUMES, *why]
        target, near = target_of(head, year)
        target = lead.get(target, target)
        if target == sid:
            continue
        if own and (strength != "strong" or near or not recs[r.id].collected):  # (a book's list names its run itself)
            owner_out.append(_owner_row(r, series[sid], own, year, why))
            continue
        if not recs[r.id].collected and r.id not in anchor and r.id not in suspect:
            continue  # nothing says this issue is misplaced
        kind = "hand" if own else "loose" if book is not None and strength != "strong" else "to"
        plan[(kind, sid, target if target else f"new:{year}", head)].append(
            (r, "high" if strength == "strong" and not near else "medium", why, near))
    stats["files"] += len(rows)
    stats["certain"] += len(anchor)
    stats["decided"] += sum(1 for k, v in decided.items() if k not in anchor and v[0] is not None)
    # ("hand": files you decided, "loose": what a list says without being sure: groups of their own, so the certain
    # files of the same run stay a certain group)
    by_target: dict[tuple, list] = defaultdict(list)
    line_targets: dict[tuple, set] = defaultdict(set)  # a creator line's volumes: the series they go to
    for (kind, sid, target, head), items in plan.items():
        by_target[(kind, head, target if kind != BACK else sid)].append((sid, items))
        for x in items:
            line = M.line_of(recs[x[0].id].name)
            if kind != BACK and recs[x[0].id].collected and line.creators:
                line_targets[(head, line.key)].add(target)
    split_lines = {key for key, targets in line_targets.items() if len(targets) > 1}
    for (kind, head, target), parts in by_target.items():
        items = [x for _, part in parts for x in part]
        whole = [sid for sid, part in parts if len(part) == len(members[sid])]
        notes: list[str] = []
        if kind == BACK and len(items) * 2 > len(members[target]):
            action, shown = CHECK, {"series_id": target, "name": series[target].name, "year": series[target].year,
                                    "run": run[target][0] if run.get(target) else None, "new": False}
        elif kind == BACK:
            action, shown = BACK, {"series_id": None, "name": series[target].name, "year": None, "run": None,
                                   "new": False}
        elif isinstance(target, str):
            action = NEW
            year = int(target[4:])
            shown = {"series_id": None, "name": M.head_title(title_of.get((head, year))
                                                             or recs[items[0][0].id].name), "year": year, "run": year,
                     "new": True}
            others = {run[sid][0] for sid in by_head.get(head, []) if run.get(sid) and run[sid][0] is not None}
            others |= {int(t[4:]) for (k, h, t) in by_target if k != BACK and h == head and isinstance(t, str)}
            if any(abs(other - year) == 1 and not two_runs(head, other, year) for other in others):
                notes.append(NEAR_NEW)
        else:
            action = MERGE if len(whole) == len(parts) else MOVE
            s = series[target]
            shown = {"series_id": target, "name": s.name, "year": s.year,
                     "run": run[target][0] if run.get(target) else None, "new": False}
            if series_owner(target):
                notes.append("the target is a series you decided: files are only added to it")
            if shown["run"] and s.year and abs(shown["run"] - s.year) > 1:
                notes.append(f"the target shows ({s.year}) but its files are the {shown['run']} run: check its year")
            if target in by_year:
                notes.append("the target was chosen by the year it shows: its own run is not proven")
            if any(x[3] for x in items):
                notes.append(NEAR)
        if kind != BACK and any((head, M.line_of(recs[x[0].id].name).key) in split_lines or x[0].id in split_books
                                for x in items):
            notes.append(LINE_SPLIT)
        if kind == "hand":
            yours = ", ".join(f"{series[sid].name} ({series[sid].year})" if series[sid].year else series[sid].name
                              for sid, _ in parts)
            notes.insert(0, f"includes your series {yours}: accepting this group is your new decision for it")
        strong = sum(1 for x in items if x[1] == "high")
        confidence = "high" if strong == len(items) else "medium-high" if strong >= max(2, (len(items) + 1) // 2) \
            else "medium"
        expected = (kind == "hand") + (action != NEW and target in series and bool(series_owner(target)))
        if action in (BACK, CHECK) or (action != NEW and len(notes) > expected) or NEAR_NEW in notes \
                or LINE_SPLIT in notes:
            confidence = "medium"
        evidence = Counter(w for x in items for w in x[2][:3])
        names = sorted({recs[x[0].id].name for x in items if typed(x[0])})
        ids = sorted(x[0].id for x in items)
        key = hashlib.sha1(f"{library.id}|{action}|{target}|{ids}".encode()).hexdigest()[:16]
        groups.append({
            "id": key, "library_id": library.id, "action": action, "confidence": confidence, "target": shown,
            "sources": [{"series_id": sid, "name": series[sid].name, "year": series[sid].year, "items": len(part),
                         "total": len(members[sid])} for sid, part in sorted(parts, key=lambda p: -len(p[1]))],
            "count": len(items), "strong": strong,
            "items": [{"id": x[0].id, "series_id": x[0].series_id, "file_name": x[0].file_name,
                       "name": recs[x[0].id].name, "number": x[0].number_value, "year": x[0].year,
                       "format": x[0].format, "sure": x[1] == "high", "why": x[2][:2]}
                      for x in sorted(items, key=lambda x: (x[0].series_id, x[0].number_value or 0, x[0].id))],
            "evidence": [[text, n] for text, n in evidence.most_common(4)],
            "notes": notes, "typed": names[:6],
            "files": "dump" if action == BACK else "none",
            "by_hand": kind == "hand",  # never part of "accept all certain groups"
        })
        stats[action] += 1
    _creative(db, library, groups, stats, pairs, series=series, members=members, recs=recs, run=run,
              by_head=by_head, series_owner=series_owner, item_owner=item_owner, decided=decided, head_of=head_of,
              rows=rows)


def _same_run(series: dict, members: dict, recs: dict, run: dict, decided: dict, head_of: dict, series_owner,
              item_owner, best) -> tuple[dict[int, int], dict[int, str]]:
    """({series id: the series that keeps the run}, {file id: "high" | "medium"}) for every run stored as several
    series: one title key and one start year. A file goes along only when it can be the run's itself (``_of_run``) and
    its number is free there (``_together``); the kept series must be mostly such files too, so a series that shows a
    year its files contradict takes nothing in. Single issues are "high"; editions alone are "check first": a book's
    year may be its printing's. A start-year lock is no decision against it (every piece carries the same year); a
    pinned name, a merge, an applied run check or a file the user filed by hand keeps a series out."""
    from .series_names import joined_key

    # "Example & Other" and "Example and the Other" are one title (then always "check first")
    def title_of(sid: int) -> str:
        s = series[sid]
        return joined_key(s.name) if series_key(s.name or "") == base_key(s.key) else base_key(s.key)

    own_of = {cid: joined_key(M.head_title(recs[cid].name)) for cid in head_of}
    groups: dict[tuple, list[int]] = defaultdict(list)
    for sid in members:
        s = series[sid]
        known = run[sid] if run.get(sid) and run[sid][0] is not None else None
        year = s.year or (known[0] if known and known[1] else None)
        if not year or creative_runs.volumes_of(s) or M.is_annual(s.name or ""):
            continue
        if known and abs(known[0] - year) > (0 if known[1] else M.EARLY_SLACK):
            continue  # it shows one year and holds another run
        groups[(title_of(sid), year)].append(sid)
    lead: dict[int, int] = {}
    going: dict[int, str] = {}
    for (head, year), sids in groups.items():
        if len(sids) < 2:
            continue
        fit = {sid: [m for m in members[sid] if _of_run(recs[m.id], m, own_of[m.id], decided.get(m.id), head, year)]
               for sid in sids}
        # a file whose date denies the run its start year was typed for: one of the two is wrong, "check first"
        doubt = {m.id for sid in sids for m in members[sid]
                 if m not in fit[sid] and own_of[m.id] == head and series[sid].year_locked
                 and YEAR_TYPED in item_owner(m)}
        homes = [sid for sid in sids if len(fit[sid]) * 2 > len(members[sid])]
        if not homes:
            continue
        # the series of the run's single issues is its home, unless the user decided another one of them
        with_issues = [sid for sid in homes if any(not recs[m.id].collected for m in fit[sid])]
        pinned = [sid for sid in homes if any(d != YEAR_SET for d in series_owner(sid))]
        first = best(pinned or with_issues or homes)
        held = [recs[m.id] for m in fit[first]]
        volume = series[first].cv_volume_id if first in with_issues else None
        for sid in sorted(set(sids) - {first}):
            mine = [m for m in members[sid] if m.id in doubt or m in fit[sid]]
            issues = any(not recs[m.id].collected for m in mine)
            linked = series[sid].cv_volume_id if issues else None  # an edition's volume is the edition's own
            if not mine or [d for d in series_owner(sid) if d != YEAR_SET] \
                    or any(d != YEAR_TYPED for m in mine for d in item_owner(m)) \
                    or (volume and linked and volume != linked) \
                    or not _together(held, [recs[m.id] for m in mine], year):
                continue
            volume = volume or linked
            held += [recs[m.id] for m in mine]
            lead[sid] = lead[first] = first
            alike = base_key(series[sid].key) == base_key(series[first].key)
            going.update({m.id: "high" if alike and m.id not in doubt and (
                not recs[m.id].collected or (issues and len(mine) == len(members[sid]))) else "medium" for m in mine})
    return lead, going


def _shows_run(rows: list, recs: dict, year: int) -> bool:
    issues = [r for r in (recs[m.id] for m in rows) if not r.collected and r.number is not None and r.year]
    return bool(issues) and 2 * sum(M._could_publish(year, r.number, r.year) for r in issues) > len(issues)


def _restarts(rec: M.Rec, head: str) -> bool:
    """An edition that collects two volumes of its title (#1-5 and #1-23): the year its list gives most of the
    issues is no proof of one run, whatever the list says."""
    first = [n for r in M.own_ranges(rec, head) if len(n := M._numbers(r)) > 1 and min(n) <= 1]
    return len(first) > 1 and len({tuple(sorted(n)) for n in first}) > 1


def _of_run(rec: M.Rec, row, name_head: str, answer: tuple | None, head: str, year: int) -> bool:
    """This file can belong to the run of ``head`` that started in ``year``: its own evidence names no other title or
    run, and its date is possible for its number."""
    if name_head != head:
        return False
    if rec.collected:
        named = M._range_year(rec, M.line_of(rec.name).head)
        return named == year or (named is None and (answer is None or answer[0] in (None, year))
                                 and (not rec.year or rec.year >= year))
    if rec.volume and 1930 <= rec.volume <= 2100:
        return rec.volume == year
    if not rec.year:
        return True
    if rec.number is None or row.special:
        return rec.year >= year - M.EARLY_SLACK
    return M._could_publish(year, rec.number, rec.year)


def _together(held: list, mine: list, year: int) -> bool:
    """The files of two series can be one run's: no number held by both from years further apart than the slack
    between a cover and an on-sale date. A file that names the run's year itself (ComicInfo volume) is the run's
    whatever its date says."""
    def dated(recs):
        return [r for r in recs if r.number is not None and r.year and r.volume != year]

    years: dict[tuple, set[int]] = defaultdict(set)
    for r in dated(held):
        years[(r.collected, r.number, r.language)].add(r.year)
    return all(any(abs(y - r.year) <= M.EARLY_SLACK for y in seen) for r in dated(mine)
               if (seen := years.get((r.collected, r.number, r.language))))


RESTART = 3  # a volume of a creative run starts its numbers again (#1-3); higher: the same volume, continued
LINE_GAP = 6  # years between the starts of two volumes of one creative run, at most


def _creative(db: Session, library: Library, groups: list, stats: Counter, pairs: list | None, *, series: dict,
              members: dict, recs: dict, run: dict, by_head: dict, series_owner, item_owner, decided: dict,
              head_of: dict, rows: list) -> None:
    """Creative runs (services/creative_runs.py): volumes of one title that one writer continued are proposed as
    ONE series. Two things make a pair of volumes a candidate: their single issues share their main writer, the
    second volume starts its numbers again and began right after the first one's last issue; or one edition line
    of a creator ("<Title> by <Writer>") collects both volumes (its collected lists name both run years). A
    candidate is a certain group only when ComicVine or the AI confirms it, else a "check first" one. Runs are
    never joined for their years alone."""
    known = creative_runs.answers(db)

    def issues(sid: int) -> list:
        return [m for m in members[sid] if not recs[m.id].collected and m.year and not m.special]

    def spelled(candidates, key: str) -> str:
        for m in candidates:
            try:
                names = (json.loads(m.creators_json or "{}") or {}).get("writer") or []
            except (ValueError, AttributeError):
                names = []
            for name in names:
                if isinstance(name, str) and M.person_key(name) == key:
                    return name.strip()
        return key

    def held(head: str, year: int) -> str:
        numbers = sorted(m.number_value for sid in by_head.get(head, []) if run.get(sid) and run[sid][0] == year
                         for m in issues(sid) if m.number_value is not None)
        return f"{numbers[0]:g}-{numbers[-1]:g}" if numbers else ""

    # (head, writer key) -> {(first year, second year): [status, evidence, files that spell the writer]}
    found: dict[tuple, dict[tuple, list]] = defaultdict(dict)
    for head, sids in by_head.items():
        dated = sorted((run[sid][0], sid) for sid in sids if run.get(sid) and run[sid][0] is not None
                       and issues(sid) and not creative_runs.volumes_of(series[sid])
                       and not M.is_annual(series[sid].name or ""))
        for (first, a), (second, b) in zip(dated, dated[1:]):
            if first == second:
                continue
            wa, share_a, _ = creative_runs.main_writer(recs[m.id].writers for m in issues(a))
            wb, share_b, _ = creative_runs.main_writer(recs[m.id].writers for m in issues(b))
            last = max(m.year for m in issues(a))
            numbers_a = {m.number_value for m in issues(a)}
            numbers_b = {m.number_value for m in issues(b) if m.number_value is not None}
            # the second volume starts its numbers again (#1, or numbers the first volume holds too): numbers that
            # simply go on are one volume filed as two series, not a creative run
            restarts = bool(numbers_b) and (min(numbers_b) <= 1 or bool(numbers_a & numbers_b))
            if not wa or wa != wb or min(share_a, share_b) < creative_runs.MAIN_SHARE \
                    or not -1 <= second - last <= creative_runs.NEXT_WITHIN or not restarts \
                    or second - first > LINE_GAP:
                continue
            matched = [creative_runs.main_writer(recs[m.id].writers for m in issues(sid) if m.cv_issue_id)
                       for sid in (a, b)]
            cv = all(w == wa and share >= creative_runs.MAIN_SHARE and n >= 2 for w, share, n in matched)
            found[(head, wa)][(first, second)] = ["comicvine" if cv else "open", None, issues(a)]
    lines: dict[tuple, dict[int, list]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        rec = recs[r.id]
        year = decided.get(r.id, (None,))[0]
        line = M.line_of(rec.name)
        if not rec.collected or year is None or not line.creators or M._range_year(rec, head_of[r.id]) is None:
            continue
        for writer in rec.writers:  # the line's own creator among the edition's writers
            if writer.split()[-1] in line.creators:
                lines[(head_of[r.id], writer)][year].append(r)
    for (head, writer), by_year in lines.items():
        years = sorted(by_year)
        for first, second in zip(years, years[1:]):
            if second - first > LINE_GAP or (first, second) in found[(head, writer)]:
                continue
            spans = [span for span in (M._span(recs[r.id], head) for r in by_year[second]) if span]
            if not spans or min(span[0] for span in spans) > RESTART:
                continue  # the numbers go on: one volume under two years, not a second volume
            name = recs[by_year[first][0].id].name
            found[(head, writer)][(first, second)] = [
                "open", f"the edition line {name} collects both volumes", by_year[first] + by_year[second]]
    for (head, writer), edges in found.items():
        if not edges:
            continue
        title = None
        for (first, second), edge in edges.items():
            status, text, files = edge
            name = spelled(files, writer)
            title = title or M.head_title(recs[files[0].id].name) or recs[files[0].id].name
            key = creative_runs.pair_key(library.id, head, first, second, writer)
            answer = known.get(key)
            if status == "comicvine":
                edge[1] = f"ComicVine: {name} writes the matched issues of both volumes"
            elif creative_runs.confirmed_by_ai(answer):
                edge[0], edge[1] = "ai", "AI: one creative run, high confidence"
            elif answer and answer.get("same") is False:
                edge[0] = "no"  # the AI says another run: not proposed
                stats["creative_no"] += 1
            else:
                edge.append(text)
                edge[1] = "AI: not sure" if answer else "AI: not asked yet"
                if not answer and pairs is not None:
                    pairs.append({"key": key, "title": title, "writer": name,
                                  "first": {"year": first, "issues": held(head, first)},
                                  "second": {"year": second, "issues": held(head, second)}})
        # chains of confirmed pairs are one group; an unconfirmed pair is a group of its own
        live = {pair: e for pair, e in edges.items() if e[0] != "no"}
        chains: list[list[tuple]] = []
        for pair in sorted(live):
            if live[pair][0] != "open" and chains and live[chains[-1][-1]][0] != "open" and chains[-1][-1][1] == pair[0]:
                chains[-1].append(pair)
            else:
                chains.append([pair])
        for chain in chains:
            years = sorted({y for pair in chain for y in pair})
            confirmed = all(live[pair][0] != "open" for pair in chain)
            name = spelled(live[chain[0]][2], writer)
            homes = [sid for y in years for sid in by_head.get(head, []) if run.get(sid) and run[sid][0] == y
                     and not creative_runs.volumes_of(series[sid])]
            # a volume's series the user decided is part of the group: accepted only by hand, as a new decision
            yours = [sid for sid in homes if series_owner(sid)]
            target = homes[0] if homes else None
            items, volume_of = [], {}
            strays = 0  # files of the target series that belong to another run: accepting would sweep them in
            for r in rows:
                if head_of.get(r.id) != head:
                    continue
                year = decided.get(r.id, (None,))[0]
                if r.series_id in homes and year not in years:
                    if year is not None and min(abs(year - y) for y in years) > 1:
                        strays += r.series_id == target
                        continue  # filed among this run's books, but its own list or number names another run
                    year = run[r.series_id][0]  # a file of a volume's own series goes with it
                elif year is None and recs[r.id].collected and (r.year or 0) >= years[0] \
                        and writer.split()[-1] in M.line_of(recs[r.id].name).creators:
                    # "<Title> by <Writer>" whose list nobody read: its line goes there, it does not stay behind
                    if series_owner(r.series_id) or item_owner(r):
                        continue
                    volume_of[r.id] = None
                    if r.series_id != target:
                        items.append(r)
                    continue
                if year not in years or (r.series_id not in homes and (series_owner(r.series_id) or item_owner(r))):
                    continue
                volume_of[r.id] = year
                if r.series_id != target:
                    items.append(r)
            if not items:
                continue
            source = None if not confirmed else \
                "comicvine" if all(live[pair][0] == "comicvine" for pair in chain) else "ai"
            evidence = []
            for pair in chain:
                evidence.append([live[pair][1], 1])
                if len(live[pair]) > 3 and live[pair][3]:
                    evidence.append([live[pair][3], 1])
            evidence.append([f"the same main writer on its volumes: {name}", 1])
            notes = [] if confirmed else [UNCONFIRMED]
            if strays:
                notes.append(STRAYS)
            if yours:
                names = ", ".join(dict.fromkeys(
                    f"{series[sid].name} ({series[sid].year})" if series[sid].year else series[sid].name
                    for sid in yours))
                notes.insert(0, f"includes your series {names}: accepting this group is your new decision for it")
            by_series: Counter = Counter(r.series_id for r in items)
            ids = sorted(r.id for r in items)
            groups.append({
                "id": hashlib.sha1(f"{library.id}|{CREATIVE}|{head}|{writer}|{years}|{ids}".encode()).hexdigest()[:16],
                "library_id": library.id, "action": CREATIVE,
                "confidence": "high" if confirmed and not strays else "medium",
                "target": {"series_id": target, "name": f"{title} by {name}",
                           "year": (series[target].year if target else None) or years[0], "run": years[0],
                           "new": target is None, "volumes": years},
                "sources": [{"series_id": sid, "name": series[sid].name, "year": series[sid].year, "items": n,
                             "total": len(members[sid])} for sid, n in by_series.most_common()],
                "count": len(items), "strong": len(items) if confirmed else 0,
                "items": [{"id": r.id, "series_id": r.series_id, "file_name": r.file_name, "name": recs[r.id].name,
                           "number": r.number_value, "year": r.year, "format": r.format, "sure": confirmed,
                           "volume": volume_of[r.id], "why": [f"the {volume_of[r.id]} volume" if volume_of[r.id]
                                                              else f"its name gives the run's writer: {name}"]}
                          for r in sorted(items, key=lambda r: (volume_of[r.id] or years[-1] + 1, r.number_value or 0,
                                                             r.id))],
                "evidence": evidence[:6], "notes": notes, "typed": [], "files": "none",
                "by_hand": bool(yours),  # never part of "accept all certain groups"
                "creative": {"volumes": years, "writer": name, "source": source, "head": head,
                             "title": title, "target_volumes": {str(i): v for i, v in volume_of.items() if v}},
            })
            stats[CREATIVE] += 1


def _owner_row(r, series: Series, own: list[str], year: int | None, why: list[str]) -> dict:
    return {"comic_id": r.id, "file_name": r.file_name, "series_id": series.id, "series": series.name,
            "series_year": series.year, "decision": own, "run": year, "why": why[:2]}


# ------------------------------------------------------------------------------------------------- answers


def view(db: Session) -> dict:
    """The stored report for the page: the groups still to decide and the skipped ones."""
    data = load()
    skipped = set(data.get("skipped") or [])
    groups = data.get("groups") or []
    out = []
    for g in groups:
        g = _effective(g, groups, skipped)
        if g is None:
            continue
        shown = dict(g, skipped=g["id"] in skipped)
        shown["items"] = g["items"][:MAX_ITEMS]
        shown.pop("shadow", None)
        out.append(shown)
    return {"generated_at": data.get("generated_at"), "groups": out, "stats": data.get("stats") or {},
            "owner": data.get("owner") or [], "owner_count": data.get("owner_count") or 0,
            # creative runs: the pairs of volumes the AI could be asked about (never asked by itself), and
            # whether an AI is switched on
            "ai_pairs": len(data.get("creative_pairs") or []), "ai_on": bool(_ai_on(db))}


LOG_SHOWN = 40  # a portion of the log; "Show older" asks for the next


def log_page(db: Session, before: int | None = None, limit: int = LOG_SHOWN) -> dict:
    """The accepted groups, newest first; with ``before`` (the id of the last one shown) those older than it."""
    query = select(SeriesFix).order_by(SeriesFix.id.desc()).limit(limit)
    return {"total": db.scalar(select(func.count(SeriesFix.id))) or 0, "items": [
        {"id": f.id, "action": f.action, "summary": f.summary, "comics": f.comics, "by": f.by,
         "created_at": f.created_at.isoformat() if f.created_at else None,
         "undone": f.undone_at is not None, "can_undo": f.action != BACK and f.undone_at is None}
        for f in db.scalars(query.where(SeriesFix.id < before) if before else query)]}


def _ai_on(db: Session) -> bool:
    from ..settings_store import enabled_ai_providers

    return bool(enabled_ai_providers(db))


def _effective(g: dict, groups: list[dict], skipped: set) -> dict | None:
    """The group as it is offered now: without the files a pending creative-run group covers (skipped or gone:
    they are this group's again). None when nothing is left."""
    pending = {c["id"] for c in groups if c["action"] == CREATIVE and c["id"] not in skipped}
    hidden = {i for gid, ids in (g.get("shadow") or {}).items() if gid in pending for i in ids}
    if not hidden:
        return g
    items = [i for i in g["items"] if i["id"] not in hidden]
    if not items:
        return None
    left = Counter(i["series_id"] for i in items)
    sources = [dict(src, items=left[src["series_id"]]) for src in g["sources"] if left.get(src["series_id"])]
    return dict(g, items=items, count=len(items), strong=min(g.get("strong", 0), len(items)),
                sources=sources or g["sources"])


def group(group_id: str) -> dict:
    data = load()
    groups = data.get("groups") or []
    found = next((g for g in groups if g["id"] == group_id), None)
    found = _effective(found, groups, set(data.get("skipped") or [])) if found is not None else None
    if found is None:
        raise LookupError(GONE)
    return found


def skip(group_id: str, skipped: bool = True) -> None:
    with _lock:
        data = load()
        ids = [i for i in data.get("skipped") or [] if i != group_id]
        if skipped:
            ids.append(group_id)
        data["skipped"] = ids
        save(data)


def _done(group_id: str) -> None:
    with _lock:
        data = load()
        data["groups"] = [g for g in data.get("groups") or [] if g["id"] != group_id]
        save(data)


def summary(g: dict) -> str:
    sources = ", ".join(f"{s['name']} ({s['year']})" if s["year"] else s["name"] for s in g["sources"][:3])
    target = g["target"]
    name = f"{target['name']} ({target['year']})" if target.get("year") else target["name"]
    if g["action"] == BACK:
        return f"{g['count']} from {sources} back to the Dump"
    return f"{g['count']} from {sources} -> {name}"[:480]


def apply(db: Session, group_id: str, *, by: str | None = None) -> dict:
    """Accepts one group (MERGE / MOVE / NEW SERIES): the database only. Returns {"comic_ids", "fix_id", "moved"};
    LookupError when the group is gone, ValueError when nothing of it is where the report saw it."""
    from .library import cleanup_empty_series, get_or_create_publisher

    g = group(group_id)
    if g["action"] == CREATIVE:
        return _apply_creative(db, g, by)
    if g["action"] not in (MERGE, MOVE, NEW):
        raise ValueError("This group is not accepted this way")
    library_id = g["library_id"]
    comics = []
    for it in g["items"]:
        comic = db.get(Comic, it["id"])
        if comic is not None and not comic.trashed and comic.library_id == library_id \
                and comic.series_id == it["series_id"]:
            comics.append(comic)
    if not comics:
        _done(group_id)
        raise ValueError(NOTHING)
    shown = g["target"]
    target = db.get(Series, shown["series_id"]) if shown.get("series_id") else None
    created = None
    if target is None:
        if g["action"] != NEW:
            _done(group_id)
            raise ValueError(NOTHING)
        key = series_key(shown["name"])
        # the run may have got its series since the report was made: another group of the same run was accepted first
        target = next((s for s in db.scalars(select(Series).where(
            Series.library_id == library_id, Series.run_start == shown["run"], Series.run_source == "owner").order_by(
            Series.id)) if base_key(s.key) == key and not creative_runs.volumes_of(s)), None)
    if target is None:
        taken = set(db.scalars(select(Series.key).where(Series.library_id == library_id)))
        new_key, n = (key if key not in taken else f"{key}@{shown['run']}"), 2
        while new_key in taken:
            new_key, n = f"{key}@{shown['run']}-{n}", n + 1
        target = Series(library_id=library_id, key=new_key, name=shown["name"], year=shown["run"],
                        run_start=shown["run"], run_source="owner")
        publisher = next((c.publisher_name for c in comics if c.publisher_name), None)
        if publisher and (pub := get_or_create_publisher(db, publisher)) is not None:
            target.publisher_id = pub.id
        db.add(target)
        db.flush()
        created = target.id
    elif target.library_id != library_id:
        raise ValueError(NOTHING)
    snapshots = {}
    if created is None and target.run_start is None and shown.get("run"):
        snapshots["target"] = {"run_start": None, "run_source": target.run_source}
        target.run_start, target.run_source = shown["run"], "owner"  # the user confirmed this series' run
    moved = []
    for comic in comics:
        source = db.get(Series, comic.series_id)
        if source is not None and source.id not in snapshots:
            snapshots[source.id] = series_row.values(source)
        moved.append([comic.id, comic.series_id, comic.series_name, comic.edition_line])
        if series_key(comic.series_name or "") != base_key(target.key):
            comic.edition_line = comic.edition_line or comic.series_name  # its own name stays as its line
        comic.series_name = target.name
        comic.series_id = target.id
    _take_along(db, snapshots, target.id)
    row = SeriesFix(library_id=library_id, action=g["action"], summary=summary(g), target_id=target.id,
                    created_series_id=created, comics_json=json.dumps(moved),
                    series_json=json.dumps(snapshots, ensure_ascii=False), comics=len(moved), by=by)
    db.add(row)
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    _done(group_id)
    log.info("Series report: %s accepted (%s), %d comics, fix %s, by %s", g["action"], row.summary, len(moved),
             row.id, by)
    return {"comic_ids": [c.id for c in comics], "fix_id": row.id, "moved": len(moved)}


def _take_along(db: Session, snapshots: dict, target_id: int) -> None:
    """A source the move emptied goes: its favourites and read-later places go to the target like those of a merge, and
    its stored row says which they were and which variant covers follow its comics (``undo`` gives both back)."""
    from . import queue

    db.flush()
    gone = {sid: snap for sid, snap in snapshots.items()
            if sid != "target" and db.scalar(select(Comic.id).where(Comic.series_id == sid).limit(1)) is None}
    for sid, snap in gone.items():
        if places := queue.series_places(db, sid, target_id):
            snap[queue.PLACES] = places
        if variants := list(db.scalars(select(VariantCover.id).where(VariantCover.series_id == sid))):
            snap[_VARIANTS] = variants
    for sid, snap in gone.items():
        if queue.PLACES in snap:
            queue.rehome_series(db, sid, target_id)


def _apply_creative(db: Session, g: dict, by: str | None) -> dict:
    """Accepts a creative-run group: its files become one series named after the title and its writer (the series
    of the first volume when the library has one, else a new one); every single issue takes its volume's start
    year (``Comic.volume``, kept against later scans), so the numberings never collide. The database only; undone
    like any other group."""
    from . import series_rules
    from .library import cleanup_empty_series, get_or_create_publisher, lock

    info, shown, library_id = g["creative"], g["target"], g["library_id"]
    volume_of = {int(k): v for k, v in (info.get("target_volumes") or {}).items()}
    comics = []
    for it in g["items"]:
        comic = db.get(Comic, it["id"])
        if comic is not None and not comic.trashed and comic.library_id == library_id \
                and comic.series_id == it["series_id"]:
            comics.append(comic)
    if not comics:
        _done(g["id"])
        raise ValueError(NOTHING)
    target = db.get(Series, shown["series_id"]) if shown.get("series_id") else None
    snapshots: dict = {}
    created = None
    if target is None:
        if shown.get("series_id"):
            _done(g["id"])
            raise ValueError(NOTHING)
        taken = set(db.scalars(select(Series.key).where(Series.library_id == library_id)))
        key, n = f"{info['head']}@{info['volumes'][0]}", 2
        while key in taken:
            key, n = f"{info['head']}@{info['volumes'][0]}-{n}", n + 1
        target = Series(library_id=library_id, key=key, name=shown["name"][:255], year=info["volumes"][0])
        publisher = next((c.publisher_name for c in comics if c.publisher_name), None)
        if publisher and (pub := get_or_create_publisher(db, publisher)) is not None:
            target.publisher_id = pub.id
        db.add(target)
        db.flush()
        created = target.id
    else:
        snapshots["target"] = {f: getattr(target, f) for f in _TARGET_FIELDS}
        comics += [c for c in db.scalars(select(Comic).where(Comic.series_id == target.id, Comic.trashed.is_(False)))]
    moved = []
    for comic in comics:
        source = db.get(Series, comic.series_id)
        if source is not None and source.id != target.id and source.id not in snapshots:
            snapshots[source.id] = series_row.values(source)
        moved.append([comic.id, comic.series_id, comic.series_name, comic.edition_line, comic.volume,
                      comic.locked_fields_json])
        volume = volume_of.get(comic.id)
        if volume and comic.format not in M.COLLECTED and not comic.special:
            comic.volume = volume  # "2011 #1" / "2014 #1": the volume is part of the issue's number here
            lock(comic, "volume")
        if series_key(comic.series_name or "") != info["head"]:
            comic.edition_line = comic.edition_line or comic.series_name  # its own name stays as its line
            comic.series_name = info.get("title") or comic.series_name
        comic.series_id = target.id
    target.name = shown["name"][:255]
    series_rules.lock_name(target, series_rules.OWNER)  # the user's series: nothing automatic takes it apart
    if target.run_start is None:
        target.run_start, target.run_source = info["volumes"][0], "owner"
    creative_runs.mark(target, info["volumes"], info["writer"], info.get("source") or "owner",
                       "; ".join(text for text, _ in g.get("evidence") or [])[:400])
    _take_along(db, snapshots, target.id)
    row = SeriesFix(library_id=library_id, action=CREATIVE, summary=summary(g), target_id=target.id,
                    created_series_id=created, comics_json=json.dumps(moved),
                    series_json=json.dumps(snapshots, ensure_ascii=False), comics=len(moved), by=by)
    db.add(row)
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    _done(g["id"])
    log.info("Series report: creative run accepted (%s), %d comics, fix %s, by %s", row.summary, len(moved), row.id, by)
    return {"comic_ids": [m[0] for m in moved], "fix_id": row.id, "moved": len(moved)}


def note_back(db: Session, g: dict, comic_ids: list[int], *, by: str | None = None) -> int:
    """The log line of a Back to the Dump group (its files are moved by the ``back_to_dump`` job: no undo here)."""
    row = SeriesFix(library_id=g["library_id"], action=BACK, summary=summary(g), comics_json=json.dumps(
        [[cid, None, None, None] for cid in comic_ids]), series_json="{}", comics=len(comic_ids), by=by)
    db.add(row)
    db.flush()
    _done(g["id"])
    return row.id


def undo(db: Session, fix_id: int, *, by: str | None = None) -> dict:
    """Takes one accepted group back: its comics that are still in the target return to the series they were in
    (a series removed since comes back under its old id and key) with their old names."""
    from . import queue
    from .library import cleanup_empty_series

    row = db.get(SeriesFix, fix_id)
    if row is None:
        raise LookupError("Not found")
    if row.undone_at is not None or row.action == BACK:
        raise ValueError("This cannot be undone")
    stored = json.loads(row.series_json or "{}")
    was = stored.pop("target", None)  # a creative run: the target series as it was
    snapshots = {int(k): v for k, v in stored.items()}
    back = []
    restored: dict[int, Series] = {}
    for cid, old_series, old_name, old_line, *more in json.loads(row.comics_json or "[]"):
        comic = db.get(Comic, cid)
        if comic is None or comic.series_id != row.target_id or old_series is None:
            continue
        snap = snapshots.get(old_series)
        source = restored.get(old_series) or db.get(Series, old_series)
        if source is not None and snap is not None and source.key != snap["key"]:
            source = None  # its id was given to another series since: it comes back under a new one
        if source is None:
            if snap is None:
                continue
            if db.scalar(select(Series.id).where(Series.library_id == row.library_id, Series.key == snap["key"])):
                raise ValueError("A series with the old key exists again: undo is not possible")
            source = series_row.revive(db, row.library_id, snap, old_series)
            db.add(source)
            db.flush()
            restored[old_series] = source
        comic.series_id, comic.series_name, comic.edition_line = source.id, old_name, old_line
        if len(more) == 2:  # a creative run: the issue's volume and its locks as they were
            comic.volume, comic.locked_fields_json = more
        back.append(comic.id)
    if not back:
        raise ValueError("None of its comics is in that series any more")
    places = {}
    for sid, snap in snapshots.items():
        source = restored.get(sid) or db.get(Series, sid)
        if source is None or source.key != snap["key"]:
            continue
        places[source.id] = snap.get(queue.PLACES)
        for vid in snap.get(_VARIANTS) or []:
            variant = db.get(VariantCover, vid)
            if variant is not None and variant.series_id == row.target_id:
                variant.series_id = source.id
    queue.give_places(db, places, row.target_id, undone=row)
    target = db.get(Series, row.target_id) if was and row.target_id else None
    if row.action != CREATIVE and db.scalar(select(SeriesFix.id).where(
            SeriesFix.target_id == row.target_id, SeriesFix.id != row.id, SeriesFix.undone_at.is_(None)).limit(1)):
        target = None  # another accepted group still says which run the target is
    if target is not None:
        for f in _TARGET_FIELDS:
            if f in was:
                setattr(target, f, was[f])
    row.undone_at = utcnow()
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    log.info("Series report: fix %s undone, %d comics back, by %s", row.id, len(back), by)
    return {"comic_ids": back, "fix_id": row.id, "moved": len(back)}
