"""How often is the run a collected list names the right one (backend services/contents.py)?

Synthetic libraries with a known answer: titles that share words ("Crimson Hero", "Mighty Crimson Hero"), several runs
each, some a year apart, and collected editions named after their story. Their lists are read badly on purpose: a
letter wrong or lost, the first word of a title lost, a year misread or missing, a list cut short, credits taken for
titles. Themed books (single issues picked from many years) and crossovers have no run at all.

    PYTHONPATH=backend backend/.venv/bin/python scripts/series_bench/contents_bench.py [--seeds 1 2 3] [--bad 0.1]

Prints, for sure and unsure answers: how many, how many of them are wrong, and the wrong ones by what was misread.
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import contents, series_match as M  # noqa: E402
from app.services.filename_parser import series_key  # noqa: E402
from world import ADJ  # noqa: E402

NOUN = ["Falcon", "Sentinel", "Warden", "Comet", "Lantern", "Raven", "Titan", "Specter", "Ranger", "Phantom", "Oracle"]
LONGER = ["Mighty", "Amazing", "New", "Uncanny"]
STORY = ["The Long Night", "First Light", "Broken Crown", "No Way Down", "Second Dawn", "The Last Toll", "Cold Iron"]
THEME = ["The Many Loves", "The Women", "Greatest Foes", "The Saga"]


def misread(rng: random.Random, text: str) -> str:
    i = rng.randrange(1, len(text))
    return text[:i] + rng.choice(["", rng.choice("aeinorst")]) + text[i + 1:]


def library(rng: random.Random, bad: float, titles: int = 60):
    """(books: [(record, right (key, year) or None, what was misread)], views by title key, catalogue)."""
    names: list[str] = []
    while len(names) < titles:
        name = f"{rng.choice(ADJ)} {rng.choice(NOUN)}"
        if name not in names:
            names.append(name)
            if rng.random() < 0.3:
                names.append(f"{rng.choice(LONGER)} {name}")
    runs, books, uid = {}, [], 1
    for name in names:
        start = rng.randint(1965, 2000)
        for _ in range(rng.randint(1, 4)):
            runs[(name, start)] = rng.choice([5, 12, 25, 50, 90])
            start += max(1, runs[(name, start)] // 12) + rng.choice([0, 0, 1, 5, 9])
    views, catalogue = {}, {}
    for (name, start), size in runs.items():
        if rng.random() < 0.5:
            catalogue[len(catalogue) + 1] = {"name": name, "start_year": start, "count_of_issues": size,
                                             "publisher": None}
        held = rng.random()
        members = [M.Rec(id=100000 + uid * 200 + n, name=name, fmt="issue", number=float(n), year=start + n // 12)
                   for n in range(1, size + 1)] if held < 0.35 else []
        if held < 0.6:
            views.setdefault(series_key(name), []).append(M.SeriesView(
                id=uid, name=name, run=start, exact=rng.random() < 0.7, members=members or [M.Rec(
                    id=100000 + uid * 200, name=name, fmt="tpb", number=1.0, year=start + 1, ranges=(
                        {"title": name, "start": "1", "end": "5", "year": start},))]))
        uid += 1
    keys = list(runs)
    for rid in range(1, 900):
        name, start = rng.choice(keys)
        size, kind, what = runs[(name, start)], rng.random(), []
        first = rng.randrange(1, max(2, size - 4), 5) if size > 5 else 1
        last = min(size, first + rng.choice([4, 5, 11]))
        year = start + last // 12 + rng.choice([0, 1, 1, 12])
        right = (series_key(name), start)
        if kind < 0.1:  # a themed book
            picked = sorted(rng.sample(range(1, size + 1), min(size, 4)))
            ranges, right, label = [(name, n, n, start) for n in picked], None, f"{rng.choice(THEME)} Of {rng.choice(ADJ)}"
        elif kind < 0.2:  # a crossover
            other = rng.choice(keys)
            ranges, right = [(name, first, first + 2, start), (other[0], 1, 3, other[1])], None
            label = f"{rng.choice(STORY)} Event"
        else:
            ranges = [(name, first, last, start)]
            label = f"{name}{rng.choice([': ', ' - '])}{rng.choice(STORY)}" if rng.random() < 0.8 else rng.choice(STORY)
        out = []
        for title, a, b, y in ranges:
            if rng.random() < bad:
                title, _ = misread(rng, title), what.append("letter")
            if rng.random() < bad / 2 and title.count(" ") > 1:
                title, _ = title.split(" ", 1)[1], what.append("first word lost")
            if rng.random() < bad:
                y, _ = rng.choice([y - 1, y + 1, y + 10, y - 10, y - 30]), what.append("year")
            elif rng.random() < 0.4:
                y = None
            out.append({"title": title, "start": str(a), "end": str(b), "year": y})
        if rng.random() < bad:
            out.append({"title": "Editor in chief", "start": "1", "end": None, "year": None})
        if rng.random() < bad / 2:  # the list goes on with a back-up story and its own part was cut
            other = rng.choice(keys)
            out, _ = [{"title": other[0], "start": "1", "end": "4", "year": other[1]}], what.append("cut list")
        books.append((M.Rec(id=rid, name=label, fmt="tpb", year=year, ranges=tuple(out)), right, tuple(what)))
    return names, books, views, catalogue


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    p.add_argument("--bad", type=float, default=0.1, help="how often each kind of misreading happens")
    p.add_argument("--show", type=int, default=0, help="print this many wrong sure answers")
    args = p.parse_args()
    count: Counter = Counter()
    causes: dict[bool, Counter] = {True: Counter(), False: Counter()}
    shown = 0
    for seed in args.seeds:
        names, books, views, catalogue = library(random.Random(seed), args.bad)
        titles = contents.Titles(names)
        listed = contents.listed_runs([b for b, _, _ in books], titles)
        for rec, right, what in books:
            got = contents.answer(rec, titles, lambda h: views.get(h, []), catalogue, listed=listed)
            count["books"] += 1
            count["has a run"] += right is not None
            if got is None:
                continue
            ok = right == (got.main.head, got.decision.run)
            count[(got.sure, ok)] += 1
            if not ok:
                causes[got.sure][what or ("theme or crossover" if right is None else "nothing misread",)] += 1
                if got.sure and shown < args.show:
                    shown += 1
                    print(rec.name, rec.year, rec.ranges, "right:", right, "got:", got.main.name, got.decision.run)
    print(f"{count['books']} books, {count['has a run']} with a run of their own")
    for sure in (True, False):
        good, wrong = count[(sure, True)], count[(sure, False)]
        print(f"{'sure' if sure else 'not sure'}: {good + wrong} answers, {wrong} wrong "
              f"({100 * good / max(1, good + wrong):.1f}% right)", dict(causes[sure].most_common(6)))


if __name__ == "__main__":
    main()
