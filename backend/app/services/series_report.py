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
* **CHECK SERIES RUN** - most of a series contradicts its own year or ComicVine link: nothing is proposed, the
  user looks at the series.

What a user decided stays as it is and is only listed: merged or pinned series, a start year typed in the Dump or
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

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_config
from ..models import KIND_COMIC, Comic, Library, OrganizeItem, RunCheck, Series, SeriesFix, SeriesMerge, utcnow
from . import creative_runs, run_match, series_match as M
from .filename_parser import series_key
from .run_match import base_key

log = logging.getLogger(__name__)

MERGE, MOVE, NEW, BACK, CHECK, CREATIVE = "merge", "move", "new", "back", "check", "creative"
NEAR = "the run years differ by one: the same run under another year, or the title's next run? Check first"
NEAR_NEW = "another run of this title starts a year from this one: one run under two years, or two runs? Check first"
UNCONFIRMED = "not confirmed by ComicVine or the AI: accept only when you know it is one creative run"
FILE = "series_report.json"
MAX_ITEMS = 400  # files listed per group in the answer (all of them are accepted)
GONE = "This group is no longer in the report: run it again"
NOTHING = "None of its files is where the report saw it: run the report again"
_SNAPSHOT = ("key", "name", "publisher_id", "year", "cv_volume_id", "cv_issue_count", "description",
             "description_source", "name_locked", "name_locked_by", "year_locked", "year_locked_by", "universe",
             "run_info_json", "run_start", "run_source", "creative_json")
_lock = threading.Lock()

_COLUMNS = run_match._COLUMNS + (Comic.file_name, Comic.locked_fields_json, Comic.special, Comic.library_id,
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
    order = {"high": 0, "medium-high": 1, "medium": 2}
    groups.sort(key=lambda g: (order.get(g["confidence"], 3), g["action"] in (BACK, CHECK), -g["count"],
                               g["target"]["name"].lower()))
    with _lock:
        old = load()
        ids = {g["id"] for g in groups}
        data = {"generated_at": utcnow().isoformat(), "groups": groups, "owner": owner[:500],
                "owner_count": len(owner), "stats": dict(stats), "creative_pairs": pairs,
                "skipped": [i for i in old.get("skipped") or [] if i in ids]}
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
    merged: set[int] = set()
    for source_id, target_id in db.execute(select(SeriesMerge.source_id, SeriesMerge.target_id).where(
            SeriesMerge.library_id == library.id, SeriesMerge.undone_at.is_(None))):
        merged |= {source_id, target_id}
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
            out.append("start year set on the series")
        if sid in merged and "series merged or joined" not in out:
            out.append("series merged or joined")
        if sid in checked:
            out.append("run check applied")
        return out

    def item_owner(r) -> list[str]:
        out = []
        marks = edited.get(r.id, set())
        if "run_year" in marks:
            out.append("start year typed in the Dump")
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

    def target_of(head: str, year: int) -> tuple[int | None, bool]:
        """(the series of the run that starts in ``year``, whether it is only a year off). A year off is never the
        same run by itself: such a target is a "check first"."""
        mine = by_head.get(head, [])
        hits = [sid for sid in mine if (run.get(sid) and run[sid][0] == year) or year in volumes(sid)]
        if hits:
            return best(hits), False
        # a series of the title nobody dated that shows this year: the run's home
        hits = [sid for sid in mine if (not run.get(sid) or run[sid][0] is None) and series[sid].year == year
                and not any(m.id in suspect for m in members[sid])]
        if hits:
            by_year.update(hits)
            return best(hits), False
        hits = [sid for sid in mine if run.get(sid) and run[sid][0] is not None and abs(run[sid][0] - year) == 1]
        return (best(hits), True) if hits else (None, False)

    plan: dict[tuple, list] = defaultdict(list)
    for r in rows:
        if r.id not in decided:
            continue
        year, strength, why = decided[r.id]
        sid, head = r.series_id, head_of[r.id]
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
        target, near = target_of(head, year)
        if target == sid:
            continue
        if own:
            owner_out.append(_owner_row(r, series[sid], own, year, why))
            continue
        if not recs[r.id].collected and r.id not in anchor and r.id not in suspect:
            continue  # nothing says this issue is misplaced
        plan[("to", sid, target if target else f"new:{year}", head)].append(
            (r, "high" if strength == "strong" and not near else "medium", why, near))
    stats["files"] += len(rows)
    stats["certain"] += len(anchor)
    stats["decided"] += sum(1 for k, v in decided.items() if k not in anchor and v[0] is not None)
    by_target: dict[tuple, list] = defaultdict(list)
    for (kind, sid, target, head), items in plan.items():
        by_target[(kind, head, target if kind == "to" else sid)].append((sid, items))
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
            shown = {"series_id": None, "name": M.head_title(recs[items[0][0].id].name), "year": year, "run": year,
                     "new": True}
            others = {run[sid][0] for sid in by_head.get(head, []) if run.get(sid) and run[sid][0] is not None}
            others |= {int(t[4:]) for (k, h, t) in by_target if k == "to" and h == head and isinstance(t, str)}
            if any(abs(other - year) == 1 for other in others):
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
        strong = sum(1 for x in items if x[1] == "high")
        confidence = "high" if strong == len(items) else "medium-high" if strong >= max(2, (len(items) + 1) // 2) \
            else "medium"
        if action in (BACK, CHECK) or (notes and action != NEW and len(notes) > (1 if series_owner(target) else 0)) \
                or NEAR_NEW in notes:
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
        })
        stats[action] += 1
    _creative(db, library, series, members, recs, run, by_head, series_owner, groups, stats, pairs)


def _creative(db: Session, library: Library, series: dict, members: dict, recs: dict, run: dict, by_head: dict,
              series_owner, groups: list, stats: Counter, pairs: list | None) -> None:
    """Creative runs (services/creative_runs.py): consecutive volumes of one title whose single issues share their
    main writer are proposed as ONE series: a certain group when ComicVine or the AI confirms the pair, else a
    "check first" one. Runs are never joined for their years alone."""
    known = creative_runs.answers(db)

    def issues(sid: int) -> list:
        return [m for m in members[sid] if not recs[m.id].collected and m.year and not m.special]

    def display(sid: int, key: str) -> str:
        for m in issues(sid):
            try:
                names = (json.loads(m.creators_json or "{}") or {}).get("writer") or []
            except (ValueError, AttributeError):
                names = []
            for name in names:
                if isinstance(name, str) and M.person_key(name) == key:
                    return name.strip()
        return key

    def held(sid: int) -> str:
        numbers = sorted(m.number_value for m in issues(sid) if m.number_value is not None)
        return f"{numbers[0]:g}-{numbers[-1]:g}" if numbers else ""

    edges = []
    for head, sids in by_head.items():
        dated = sorted((run[sid][0], sid) for sid in sids if run.get(sid) and run[sid][0] is not None
                       and issues(sid) and not creative_runs.volumes_of(series[sid]))
        for (first, a), (second, b) in zip(dated, dated[1:]):
            if first == second:
                continue
            wa, share_a, n_a = creative_runs.main_writer(recs[m.id].writers for m in issues(a))
            wb, share_b, n_b = creative_runs.main_writer(recs[m.id].writers for m in issues(b))
            last = max(m.year for m in issues(a))
            if not wa or wa != wb or min(share_a, share_b) < creative_runs.MAIN_SHARE \
                    or not -1 <= second - last <= creative_runs.NEXT_WITHIN:
                continue
            if series_owner(a) or series_owner(b):
                stats["creative_decided"] += 1  # the user decided one of them: left alone
                continue
            writer = display(a, wa)
            key = creative_runs.pair_key(library.id, head, first, second, wa)
            matched = [creative_runs.main_writer(recs[m.id].writers for m in issues(sid) if m.cv_issue_id)
                       for sid in (a, b)]
            answer = known.get(key)
            if all(w == wa and share >= creative_runs.MAIN_SHARE and n >= 2 for w, share, n in matched):
                status, text = "comicvine", f"ComicVine: {writer} writes the matched issues of both volumes"
            elif creative_runs.confirmed_by_ai(answer):
                status, text = "ai", "AI: one creative run, high confidence"
            elif answer and answer.get("same") is False:
                stats["creative_no"] += 1  # the AI says another run: not proposed
                continue
            else:
                status = "open"
                text = "AI: not sure" if answer else "AI: not asked yet"
                if not answer and pairs is not None:
                    pairs.append({"key": key, "title": M.head_title(series[a].name) or series[a].name,
                                  "writer": writer, "first": {"year": first, "issues": held(a)},
                                  "second": {"year": second, "issues": held(b)}})
            edges.append((a, b, status, text, writer, key))
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x

    for a, b, status, *_ in edges:
        if status != "open":
            parent[find(b)] = find(a)
    chains: dict[int, list] = defaultdict(list)
    for edge in edges:
        a, b, status = edge[:3]
        if status != "open":
            chains[find(a)].append(edge)
        elif find(a) != find(b) or a not in parent:
            chains[-(len(chains) + 1)].append(edge)  # an unconfirmed pair: a group of its own
    for chain in chains.values():
        sids = sorted({sid for a, b, *_ in chain for sid in (a, b)}, key=lambda sid: (run[sid][0], sid))
        confirmed = all(e[2] != "open" for e in chain)
        target, writer = sids[0], chain[0][4]
        title = M.head_title(series[target].name) or series[target].name
        years = [run[sid][0] for sid in sids]
        source = None if not confirmed else "comicvine" if all(e[2] == "comicvine" for e in chain) else "ai"
        items = [m for sid in sids[1:] for m in members[sid]]
        evidence = [[e[3], 1] for e in chain] + [[f"the same main writer on its volumes: {writer}", 1]]
        ids = sorted(m.id for m in items)
        groups.append({
            "id": hashlib.sha1(f"{library.id}|{CREATIVE}|{sids}|{ids}".encode()).hexdigest()[:16],
            "library_id": library.id, "action": CREATIVE, "confidence": "high" if confirmed else "medium",
            "target": {"series_id": target, "name": f"{title} by {writer}", "year": series[target].year or years[0],
                       "run": years[0], "new": False, "volumes": years},
            "sources": [{"series_id": sid, "name": series[sid].name, "year": series[sid].year,
                         "items": len(members[sid]), "total": len(members[sid])} for sid in sids[1:]],
            "count": len(items), "strong": len(items) if confirmed else 0,
            "items": [{"id": m.id, "series_id": m.series_id, "file_name": m.file_name, "name": recs[m.id].name,
                       "number": m.number_value, "year": m.year, "format": m.format, "sure": confirmed,
                       "why": [f"the {run[m.series_id][0]} volume"]}
                      for m in sorted(items, key=lambda m: (run[m.series_id][0], m.number_value or 0, m.id))],
            "evidence": evidence[:5], "notes": [] if confirmed else [UNCONFIRMED], "typed": [], "files": "none",
            "creative": {"series": sids, "volumes": years, "writer": writer, "source": source,
                         "keys": [e[5] for e in chain]},
        })
        stats[CREATIVE] += 1


def _owner_row(r, series: Series, own: list[str], year: int | None, why: list[str]) -> dict:
    return {"comic_id": r.id, "file_name": r.file_name, "series_id": series.id, "series": series.name,
            "series_year": series.year, "decision": own, "run": year, "why": why[:2]}


# ------------------------------------------------------------------------------------------------- answers


def view(db: Session) -> dict:
    """The stored report for the page: the groups still to decide, the skipped ones, and the applied log."""
    data = load()
    skipped = set(data.get("skipped") or [])
    groups = data.get("groups") or []
    out = []
    for g in groups:
        shown = dict(g, skipped=g["id"] in skipped)
        shown["items"] = g["items"][:MAX_ITEMS]
        out.append(shown)
    log_rows = db.scalars(select(SeriesFix).order_by(SeriesFix.id.desc()).limit(40))
    return {"generated_at": data.get("generated_at"), "groups": out, "stats": data.get("stats") or {},
            "owner": data.get("owner") or [], "owner_count": data.get("owner_count") or 0,
            # creative runs: the pairs of volumes the AI could be asked about (never asked by itself), and
            # whether an AI is switched on
            "ai_pairs": len(data.get("creative_pairs") or []), "ai_on": bool(_ai_on(db)),
            "log": [{"id": f.id, "action": f.action, "summary": f.summary, "comics": f.comics, "by": f.by,
                     "created_at": f.created_at.isoformat() if f.created_at else None,
                     "undone": f.undone_at is not None, "can_undo": f.action != BACK and f.undone_at is None}
                    for f in log_rows]}


def _ai_on(db: Session) -> bool:
    from ..settings_store import enabled_ai_providers

    return bool(enabled_ai_providers(db))


def group(group_id: str) -> dict:
    found = next((g for g in load().get("groups") or [] if g["id"] == group_id), None)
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
    elif target.run_start is None and shown.get("run"):
        target.run_start, target.run_source = shown["run"], "owner"  # the user confirmed this series' run
    snapshots = {}
    moved = []
    for comic in comics:
        source = db.get(Series, comic.series_id)
        if source is not None and source.id not in snapshots:
            snapshots[source.id] = {f: getattr(source, f) for f in _SNAPSHOT}
        moved.append([comic.id, comic.series_id, comic.series_name, comic.edition_line])
        if series_key(comic.series_name or "") != base_key(target.key):
            comic.edition_line = comic.edition_line or comic.series_name  # its own name stays as its line
        comic.series_name = target.name
        comic.series_id = target.id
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


def _apply_creative(db: Session, g: dict, by: str | None) -> dict:
    """Accepts a creative-run group: the volumes' series become one series named after the title and its writer;
    every single issue takes its volume's start year (``Comic.volume``, kept against later scans), so the two
    numberings never collide. The database only; undone like any other group."""
    from . import series_rules
    from .library import cleanup_empty_series, lock

    info = g["creative"]
    rows = [db.get(Series, sid) for sid in info["series"]]
    if any(s is None or s.library_id != g["library_id"] for s in rows):
        _done(g["id"])
        raise ValueError(NOTHING)
    target = rows[0]
    snapshots: dict = {"target": {f: getattr(target, f) for f in _SNAPSHOT}}
    moved = []
    for s, volume in zip(rows, info["volumes"]):
        if s.id != target.id:
            snapshots[s.id] = {f: getattr(s, f) for f in _SNAPSHOT}
        for comic in db.scalars(select(Comic).where(Comic.series_id == s.id, Comic.trashed.is_(False))):
            moved.append([comic.id, comic.series_id, comic.series_name, comic.edition_line, comic.volume,
                          comic.locked_fields_json])
            if comic.format not in M.COLLECTED and not comic.special:
                comic.volume = volume  # "2011 #1" / "2014 #1": the volume is part of the issue's number here
                lock(comic, "volume")
            comic.series_id = target.id
    target.name = g["target"]["name"][:255]
    series_rules.lock_name(target, series_rules.OWNER)  # the user's series: nothing automatic takes it apart
    if target.run_start is None:
        target.run_start, target.run_source = info["volumes"][0], "owner"
    creative_runs.mark(target, info["volumes"], info["writer"], info.get("source") or "owner",
                       "; ".join(text for text, _ in g.get("evidence") or [])[:400])
    row = SeriesFix(library_id=g["library_id"], action=CREATIVE, summary=summary(g), target_id=target.id,
                    comics_json=json.dumps(moved), series_json=json.dumps(snapshots, ensure_ascii=False),
                    comics=len(moved), by=by)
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
            reuse = False
        else:
            reuse = True
        if source is None:
            if snap is None:
                continue
            if db.scalar(select(Series.id).where(Series.library_id == row.library_id, Series.key == snap["key"])):
                raise ValueError("A series with the old key exists again: undo is not possible")
            source = Series(library_id=row.library_id, **{k: v for k, v in snap.items() if k in _SNAPSHOT})
            if reuse:
                source.id = old_series  # old links (/series/<id>) work again
            db.add(source)
            db.flush()
            restored[old_series] = source
        comic.series_id, comic.series_name, comic.edition_line = source.id, old_name, old_line
        if len(more) == 2:  # a creative run: the issue's volume and its locks as they were
            comic.volume, comic.locked_fields_json = more
        back.append(comic.id)
    if not back:
        raise ValueError("None of its comics is in that series any more")
    target = db.get(Series, row.target_id) if was and row.target_id else None
    if target is not None:
        for f in ("name", "name_locked", "name_locked_by", "creative_json", "run_start", "run_source"):
            setattr(target, f, was.get(f))
    row.undone_at = utcnow()
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    log.info("Series report: fix %s undone, %d comics back, by %s", row.id, len(back), by)
    return {"comic_ids": back, "fix_id": row.id, "moved": len(back)}
