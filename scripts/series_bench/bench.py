#!/usr/bin/env python3
"""Scores how files are put into series on a synthetic library with a known answer (``world.py``).

For every file, in the order it is accepted, a matcher answers: join a series, start a new one, or (the prototype
only) abstain and ask the user. The answer is scored against the library as it stands at that moment:

- correct: joined the series of its answer, or started one when the library had none yet;
- wrong join: joined a series of another answer (misfiled);
- wrong new: started a series although the library already had its own (fragmented);
- abstained: asked the user; the file then goes where its answer says (as the user would put it), or stays out of
  the library with ``--abstained out``.

A series' answer is the most common answer of its files. The baseline is the app itself: a temporary database,
each file proposed in the Dump (``organizer.propose``) and accepted (``accept_target`` + ``assign_series``, no
file is moved) by the backend given with ``--baseline-backend`` (another checkout, e.g. a ``git archive v1.3``
extract), scored under every policy of ``world.py``. The prototype is ``app.services.series_match`` of this
checkout, scored under the policy ``run`` (``R``, ``R+cat`` with the cached volume list, ``-<rule>`` ablations).

    backend/.venv/bin/python scripts/series_bench/bench.py --seeds 1 2 3 --orders name shuffle
    backend/.venv/bin/python scripts/series_bench/bench.py --baseline-backend /tmp/v1.3/backend --label 1.3

Prints a table per policy and per scenario family with ``--families``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import world as W

POLICIES = ("line", "run", "family")


# ------------------------------------------------------------------------------------------------ baseline

def run_baseline(backend: str, seed: int, order: str, titles: int, profile: str | None = None,
                 abstained: str = "user") -> list[dict]:
    """The app's own rules (``backend``), in a child process: [{"uid", "series", "new"}] in accept order."""
    out = subprocess.run([sys.executable, str(Path(__file__)), "_baseline", "--backend", backend, "--seed",
                          str(seed), "--order", order, "--titles", str(titles), "--abstained", abstained]
                         + (["--profile", profile] if profile else []),
                         capture_output=True, text=True, check=False)
    if out.returncode:
        raise SystemExit(out.stderr[-4000:])
    return json.loads(out.stdout)


def _profile(path: str | None) -> dict | None:
    return json.loads(Path(path).read_text()) if path else None


def W_run_year(labels) -> int | None:
    years = [int(lab.rsplit("@", 1)[1]) for lab in labels if lab.startswith("R:")]
    return min(years) if years else None


def _baseline_child(backend: str, seed: int, order: str, titles: int, profile: str | None = None,
                    abstained: str = "user") -> None:
    root = Path(tempfile.mkdtemp(prefix="rl-series-bench-"))
    os.environ.update(RC_DATA_DIR=str(root / "data"), RC_LIBRARY_DIR=str(root / "library"),
                      RC_WATCH_ENABLED="false")
    sys.path.insert(0, backend)
    import logging

    logging.disable(logging.WARNING)
    from app.db import create_schema, init_engine, session_scope
    from app.models import Comic, CvCache, Library, OrganizeItem, Series
    from app.services import library as L
    from app.services import organizer
    from app.services.comicvine import volume_cache_key
    from app.services.filename_parser import number_value, parse_filename

    init_engine()
    create_schema()
    world = W.make(seed, titles, _profile(profile))
    items = W.arrival(world, order, seed)
    result = []
    with session_scope() as db:
        comics = Library(name="Comics", path=str(root / "library" / "Comics"), kind="comic")
        dump = Library(name="Dump", path=str(root / "library" / "Dump"), kind="comic", is_dump=True)
        db.add_all([comics, dump])
        for cv_id, vol in world.catalogue.items():  # the cached ComicVine volume list
            db.add(CvCache(key=volume_cache_key(cv_id), payload=json.dumps(
                {"id": cv_id, **vol, "publisher": {"name": vol.get("publisher")}})))
        db.flush()
        rows = {}
        for item in items:  # the whole batch lands in the Dump first (a bulk import), then is accepted
            p = parse_filename(item.file_name)
            comic = Comic(library_id=dump.id, path=str(root / "library" / "Dump" / item.file_name),
                          file_name=item.file_name, file_ext="cbz", series_name=item.series or p.series,
                          number=p.number, number_value=number_value(p.number), number_kind=p.number_kind,
                          year=p.year, format=item.fmt, title=p.title, volume=item.volume or p.volume,
                          language=item.language, publisher_name="Example Comics",
                          creators_json=json.dumps({"writer": item.writers}) if item.writers else None,
                          collected_json=json.dumps(item.collected) if item.collected else None,
                          collected_status="found" if item.collected else "na",
                          cv_volume_id=item.cv_volume_id, cv_issue_id=item.cv_issue_id)
            db.add(comic)
            db.flush()
            rows[item.uid] = comic.id
        for item in items:
            organizer.propose(db, db.get(Comic, rows[item.uid]))
        db.flush()
        try:  # a backend with the run matcher in its Dump path asks when unsure (older ones never do)
            from app.services import run_match
        except ImportError:
            run_match = None
        answer: dict[int, Counter] = defaultdict(Counter)
        for item in items:
            comic = db.get(Comic, rows[item.uid])
            it = db.query(OrganizeItem).filter_by(comic_id=comic.id).one()
            asked = False
            if run_match is not None:
                try:
                    run_match.before_accept(db, it, comic, allow_mismatch=True)
                except ValueError:
                    # uncertain: the user picks the series of the answer among the library's, else its run's year
                    asked = True
                    acc = item.truth["run"]
                    fits = [sid for sid, c in answer.items() if c and c.most_common(1)[0][0] in acc]
                    year = W_run_year(acc)
                    if abstained == "out" or not (fits or year):
                        result.append({"uid": item.uid, "series": None, "new": False, "abstain": True})
                        continue
                    run_match.set_choice(db, it, f"s:{max(fits, key=lambda sid: sum(answer[sid].values()))}"
                                         if fits else f"y:{year}")
                    run_match.refresh(db, it, comic)
            target = organizer.accept_target(db, it, comic)
            before = set(db.scalars(Series.__table__.select().with_only_columns(Series.id)))
            comic.library_id = comics.id
            comic.series_name, comic.number, comic.year = it.series, it.number, it.year
            comic.number_value, comic.title = number_value(it.number), it.title
            comic.format = it.format or comic.format
            if run_match is not None:
                run_match.name_for_run(db, it, comic, target)
            L.assign_series(db, comic, comics, target=target)
            if run_match is not None:
                run_match.after_accept(db, it, comic)
            it.status = "applied"
            db.flush()
            for label in item.truth["run"]:
                answer[comic.series_id][label] += 1
            result.append({"uid": item.uid, "series": comic.series_id, "new": comic.series_id not in before,
                           "abstain": asked})
    import shutil

    shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(result))


# ---------------------------------------------------------------------------------------------- prototypes

def _rec(item: W.Item):
    from app.services.filename_parser import number_value, parse_filename, split_omnibus
    from app.services.series_match import Rec, person_key

    p = parse_filename(item.file_name)
    name = split_omnibus(item.series or p.series)[0] or p.series
    return Rec(id=item.uid, name=name, fmt=item.fmt, number=number_value(p.number), year=p.year, title=p.title,
               language=item.language, writers=frozenset(person_key(w) for w in item.writers),
               ranges=tuple(item.collected), cv_volume_id=item.cv_volume_id, volume=item.volume,
               publisher="Example Comics")


def _run_year(labels) -> int | None:
    """The start year in a run answer ("R:<title>@<year>"), None for the other kinds of series."""
    return W_run_year(labels)


def run_prototype(design: str, world: W.World, items: list[W.Item], abstained: str = "user") -> list[dict]:
    """[{"uid", "series", "new", "abstain", "reasons"}] in accept order, under policy ``run``. An abstained file
    goes where its answer says (``abstained`` "user": the user's choice) or stays out of the library ("out": it
    waits in the Dump, so later files cannot lean on it)."""
    from app.services import series_match as M
    from app.services.filename_parser import series_key

    series: list[M.SeriesView] = []
    by_id: dict[int, M.SeriesView] = {}
    answer: dict[int, Counter] = defaultdict(Counter)
    out = []
    for item in items:
        rec = _rec(item)
        base, *off = design.split("-")  # "R+cat-recency-writers": with the catalogue, without those rules
        d = M.decide(rec, series, catalogue=world.catalogue if "+cat" in base else None,
                     off=frozenset(o for o in off if o != "force"))
        if d.action == "abstain" and "force" in off:  # never ask: the 1.3-like guess instead
            d = _guess(rec, series)
        abstain = d.action == "abstain"
        target = by_id.get(d.series_id) if d.action == "join" else None
        acc = item.truth["run"]
        if abstain:
            if abstained == "out":
                out.append({"uid": item.uid, "series": None, "new": False, "abstain": True, "reasons": d.reasons,
                            "key": series_key(rec.name)})
                continue
            fits = [s for s in series if answer[s.id] and answer[s.id].most_common(1)[0][0] in acc]
            target = max(fits, key=lambda s: len(s.members)) if fits else None
            d.run, d.exact = _run_year(acc), True
        new = target is None
        if new:  # a new series is the run's, named like it ("<Title>", not "<Title> by <Writer>")
            target = M.SeriesView(id=len(series) + 1, name=M.head_title(rec.name), run=d.run,
                                  exact=d.exact and d.run is not None,
                                  cv_volume_id=rec.cv_volume_id if not rec.collected else None)
            series.append(target)
            by_id[target.id] = target
        elif d.run is not None and (target.run is None or (d.exact and not target.exact)):
            target.run, target.exact = d.run, d.exact  # the series learns its run's start year
        target.members.append(rec)
        for label in acc:
            answer[target.id][label] += 1
        out.append({"uid": item.uid, "series": target.id, "new": new, "abstain": abstain, "reasons": d.reasons,
                    "key": series_key(rec.name)})
    return out


def _guess(rec, series):
    """What the app does today when it has no evidence: the latest run of the name begun by the file's year."""
    from app.services import series_match as M

    head = M.line_of(rec.name).head
    mine = [s for s in series if M.line_of(s.name).head == head and M.line_of(s.name).bare]
    begun = [s for s in mine if s.run is not None and rec.year and s.run <= rec.year + 1] or mine
    if not begun:
        return M.Decision("new", None, rec.year if not rec.collected else None, "weak", ["no series"])
    s = max(begun, key=lambda s: s.run or 0)
    return M.Decision("join", s.id, s.run, "weak", ["the latest run begun"])


# ------------------------------------------------------------------------------------------------- scoring

def score(world: W.World, items: list[W.Item], decisions: list[dict], policy: str) -> dict:
    by_uid = {i.uid: i for i in items}
    answer: dict[int, Counter] = defaultdict(Counter)
    tally = Counter()
    fam: dict[str, Counter] = defaultdict(Counter)
    final: dict[int, int] = {}
    for d in decisions:
        item = by_uid[d["uid"]]
        acc = item.truth[policy]
        labels = {sid: c.most_common(1)[0][0] for sid, c in answer.items() if c}
        if d.get("abstain"):
            tally["abstain"] += 1
            fam[item.family]["abstain"] += 1
            if d["series"] is None:  # it waits in the Dump
                continue
            for label in acc:
                answer[d["series"]][label] += 1
            final[item.uid] = d["series"]
            continue
        if d["new"]:
            verdict = "wrong_new" if any(lab in acc for lab in labels.values()) else "correct"
        else:
            verdict = "correct" if labels.get(d["series"]) in acc else "wrong_join"
        tally[verdict] += 1
        fam[item.family][verdict] += 1
        for label in acc:
            answer[d["series"]][label] += 1
        final[item.uid] = d["series"]
    # B-cubed precision / recall of the final grouping against each file's first answer
    truth = {uid: min(by_uid[uid].truth[policy]) for uid in final}
    pred_groups, true_groups = defaultdict(set), defaultdict(set)
    for uid, sid in final.items():
        pred_groups[sid].add(uid)
        true_groups[truth[uid]].add(uid)
    p = sum(len({u for u in pred_groups[final[uid]] if truth[u] == truth[uid]}) / len(pred_groups[final[uid]])
            for uid in final) / max(len(final), 1)
    r = sum(len({u for u in true_groups[truth[uid]] if final[u] == final[uid]}) / len(true_groups[truth[uid]])
            for uid in final) / max(len(final), 1)
    return {"tally": tally, "families": fam, "bcubed_p": p, "bcubed_r": r, "n": len(decisions)}  # B3: filed files


def _row(name: str, s: dict) -> str:
    t, n = s["tally"], s["n"]
    decided = n - t["abstain"]
    prec = t["correct"] / decided if decided else 0
    return (f"| {name} | {n} | {100 * t['correct'] / n:.1f} | {100 * t['wrong_join'] / n:.1f} | "
            f"{100 * t['wrong_new'] / n:.1f} | {100 * t['abstain'] / n:.1f} | {100 * prec:.1f} | "
            f"{s['bcubed_p']:.3f} | {s['bcubed_r']:.3f} |")


def _merge(scores: list[dict]) -> dict:
    out = {"tally": Counter(), "families": defaultdict(Counter), "bcubed_p": 0.0, "bcubed_r": 0.0, "n": 0}
    for s in scores:
        out["tally"] += s["tally"]
        for k, v in s["families"].items():
            out["families"][k] += v
        out["n"] += s["n"]
    out["bcubed_p"] = sum(s["bcubed_p"] for s in scores) / len(scores)
    out["bcubed_r"] = sum(s["bcubed_r"] for s in scores) / len(scores)
    return out


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "_baseline":
        a = argparse.ArgumentParser()
        a.add_argument("_cmd")
        a.add_argument("--backend")
        a.add_argument("--seed", type=int)
        a.add_argument("--order")
        a.add_argument("--titles", type=int)
        a.add_argument("--profile")
        a.add_argument("--abstained", default="user")
        x = a.parse_args()
        _baseline_child(x.backend, x.seed, x.order, x.titles, x.profile, x.abstained)
        return 0
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    default_backend = str(HERE.parents[1] / "backend")
    parser.add_argument("--baseline-backend", action="append", default=None,
                        help="backend folder of a version to score (repeatable; default: this checkout)")
    parser.add_argument("--label", action="append", default=None, help="a name per --baseline-backend")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    parser.add_argument("--orders", nargs="+", default=["name", "shuffle"])
    parser.add_argument("--titles", type=int, default=40)
    parser.add_argument("--designs", nargs="+", default=["R", "R+cat"],
                        help='R (the prototype), "+cat" (with the cached ComicVine volume list), "-<rule>" (left '
                             'out: writers, recency, counts, line, dates, catalogue_filter, range_year, single; '
                             'force = never abstain)')
    parser.add_argument("--abstained", choices=["user", "out"], default="user",
                        help="an abstained file is filed by the user (default) or stays out of the library")
    parser.add_argument("--families", action="store_true", help="also a table per scenario family")
    parser.add_argument("--profile", help="a JSON file of noise rates replacing world.PROFILE's")
    parser.add_argument("--no-baseline", action="store_true", help="prototypes only")
    parser.add_argument("--json", help="write every decision to this file")
    args = parser.parse_args()
    sys.path.insert(0, default_backend)
    scratch = tempfile.mkdtemp(prefix="rl-series-bench-")
    os.environ.setdefault("RC_DATA_DIR", scratch)
    try:
        return _run(args, default_backend)
    finally:
        import shutil

        shutil.rmtree(scratch, ignore_errors=True)


def _run(args, default_backend: str) -> int:
    backends = args.baseline_backend or [default_backend]
    labels = args.label or [f"baseline:{Path(b).parent.name}" for b in backends]
    results: dict[tuple[str, str], list[dict]] = defaultdict(list)
    dump = []
    for seed in args.seeds:
        world = W.make(seed, args.titles, _profile(args.profile))
        for order in args.orders:
            items = W.arrival(world, order, seed)
            for backend, label in zip([] if args.no_baseline else backends, labels):
                decisions = run_baseline(backend, seed, order, args.titles, args.profile, args.abstained)
                for policy in POLICIES:
                    results[(label, policy)].append(score(world, items, decisions, policy))
                dump.append({"matcher": label, "seed": seed, "order": order, "decisions": decisions})
            for design in args.designs:
                decisions = run_prototype(design, world, items, args.abstained)
                results[(design, "run")].append(score(world, items, decisions, "run"))
                dump.append({"matcher": design, "policy": "run", "seed": seed, "order": order,
                             "decisions": decisions})
    head = ("| matcher | files | correct % | wrong join % | wrong new % | abstained % | precision of answers % "
            "| B3 precision | B3 recall |\n|---|---|---|---|---|---|---|---|---|")
    for policy in POLICIES:
        print(f"\n### policy {policy} (seeds {args.seeds}, orders {args.orders})\n\n{head}")
        for (name, pol), scores in results.items():
            if pol == policy:
                print(_row(name, _merge(scores)))
        if args.families:
            for (name, pol), scores in results.items():
                if pol != policy:
                    continue
                merged = _merge(scores)
                print(f"\n{name} by scenario: " + "; ".join(
                    f"{fam} {c['correct']}/{c['wrong_join']}/{c['wrong_new']}/{c['abstain']}"
                    for fam, c in sorted(merged["families"].items())))
    spread = defaultdict(list)
    for (name, pol), scores in results.items():
        if pol == "run":
            spread[name] = [round(100 * s["tally"]["correct"] / max(s["n"] - s["tally"]["abstain"], 1), 1)
                            for s in scores]
    print("\nprecision of answers % per seed/order (policy run): " + "; ".join(f"{k} {v}" for k, v in spread.items()))
    if args.json:
        Path(args.json).write_text(json.dumps(dump, default=lambda o: asdict(o) if hasattr(o, "__dict__") else str(o)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
