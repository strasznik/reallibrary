"""Coverage map of a series: which issue numbers you own as single issues, which
are only inside collected editions (TPB / omnibus — from the OCR'd or ComicVine
"collects #1-6" list), which you have both ways, and which are missing.

0.46: where the copies overlap. Every number carries markers (single issue / TPB / omnibus, with a count; a story
arc counts as a TPB) and the files holding it; every edition lists the other editions it shares issues with (the
shared ranges, "fully contained in"); the stats count the numbers owned more than once and the editions fully
contained in another. Display only: nothing is trashed or changed. A copy in another language (both languages
known, ``library.other_language``) is never a repeat or an overlap, nor are two single issues of two different
ComicVine volumes (two runs in one series). Database only (the caller's loaded rows), no file reads.

The map runs from #1 to the highest number held. A gap longer than ``LONG_GAP`` is one entry of the map ("26–2299" with
its ``count``). Some numbers stand alone at the end, with no gap in front of them: the number of an event or a date
(``number_range.LAST_COUNTED``), annuals numbered by their years, and one number of a collected list far above all the
others (``_stands_alone``: "collecting #1-6 and #1000", or a page number the text recognition took for an issue).
"""

import json

from ..models import COLLECTED_FORMATS, FMT_ANNUAL, FMT_MANGA, FMT_STORY_ARC, Comic
from .collected import AI_WEB
from .filename_parser import number_value, series_key
from .library import is_annual, other_language
from .number_range import LAST_COUNTED, gaps, values

SINGLE_FORMATS = ("issue", "one_shot", "unknown")
# the marker a format shows: Z/I (single issue), T (TPB; a story arc is a hand-made TPB) or O (omnibus)
MARK = {"tpb": "tpb", "story_arc": "tpb", "omnibus": "omnibus"}
EDITION_NAMES = {"tpb": "TPB", "omnibus": "Omnibus", "story_arc": "Story Arc"}
LONG_GAP = 100  # more missing numbers in a row than this are one entry of the map
FAR, TIMES = 300, 3  # a single number of a collected list from FAR on, more than TIMES the highest other number
FIRST_YEAR = 1000  # an annual with a number from here on is numbered by its year


def edition_label(c: Comic) -> str:
    """"TPB Vol. 1", "Omnibus Vol. 2", "Story Arc"; the series page shows it for a collected edition."""
    return " ".join(x for x in (EDITION_NAMES.get(c.format, ""), f"Vol. {c.number}" if c.number else "") if x)


def _belongs(range_title: str | None, series_name: str, *, exact: bool = False, others=frozenset()) -> bool:
    """Does a "collects TITLE #1-6" range refer to this series? The same title, or one within the other ("Example Hero"
    in the list of "Example Hero Epic Collection"); but never annuals of a series of regular issues (they are numbered
    on their own: "Example Hero Annual #1-2" says nothing about #1-2) nor the other way round, and never the longer
    title of another series of the library (``others``: "Example Hero Adventures"; ``other_titles``). ``exact`` (0.46, a
    story arc's own list): only the same series name. A story arc often is a series of its own ("Saga - The War Story
    Arc") whose list names the comic series it comes from ("Saga (2012) #19-24"); the loose rule took "Saga" for a part
    of that name and showed the arc's series with #1-18 missing."""
    if not range_title:
        return True
    a, b = series_key(range_title), series_key(series_name)
    if a == b:
        return True
    if exact or is_annual(range_title) != is_annual(series_name):
        return False
    return a in b or (b in a and a not in others)


def other_titles(db, library_id: int, series_name: str | None) -> frozenset[str]:
    """The titles (keys) of the library's series that hold the series' own title and are longer ("examplehero" ->
    {"exampleheroadventures"}): ``others`` of ``_belongs``. One query."""
    from sqlalchemy import select

    from ..models import Series

    own = series_key(series_name or "")
    if not own:
        return frozenset()
    keys = db.scalars(select(Series.key).where(Series.library_id == library_id, Series.key.contains(own, autoescape=True)))
    return frozenset(key.split("@", 1)[0] for key in keys) - {own}


def _range_numbers(r: dict) -> list[float]:
    start = number_value(str(r.get("start") or ""))
    end = number_value(str(r.get("end") or "")) if r.get("end") else start
    if start is None:
        return []
    if end is None or end < start or end - start > 2000:
        end = start
    if start != int(start):  # "#12.5" style single entries
        return [start]
    return [float(n) for n in range(int(start), int(end) + 1)]


def _label(n: float) -> str:
    return str(int(n)) if n == int(n) else str(n)


def compress(numbers) -> list[str]:
    """[1, 2, 3, 5, 7.5] -> ["1-3", "5", "7.5"]: whole numbers in a row as one range."""
    out: list[str] = []
    run: list[float] = []
    for n in sorted(set(numbers)):
        if run and n == int(n) and run[-1] == int(run[-1]) and n == run[-1] + 1:
            run.append(n)
            continue
        if run:
            out.append(_label(run[0]) if len(run) == 1 else f"{_label(run[0])}-{_label(run[-1])}")
        run = [n]
    if run:
        out.append(_label(run[0]) if len(run) == 1 else f"{_label(run[0])}-{_label(run[-1])}")
    return out


def reprints(c: Comic, series_name: str | None) -> str | None:
    """1.3: the issues a collected edition reprints, for its card ("#7–12", "#1–6, #8"): its stored ranges of its
    own series (``_belongs``), else of the one series it names; None for a single issue or an unknown list."""
    if c.format not in COLLECTED_FORMATS or not c.collected_json or c.collected_json == "[]":
        return None
    try:
        ranges = [r for r in json.loads(c.collected_json) if isinstance(r, dict) and r.get("start") is not None]
    except ValueError:
        return None
    own = [r for r in ranges if _belongs(r.get("title"), series_name or "")]
    if not own and len({series_key(r.get("title") or "") for r in ranges}) == 1:
        own = ranges
    numbers = [n for r in own for n in _range_numbers(r)]
    if not numbers:
        return None
    return ", ".join("#" + part.replace("-", "–") for part in compress(numbers)[:4]) + (
        " …" if len(compress(numbers)) > 4 else "")


def _stands_alone(known: set[float], listed: set[float], annuals: bool) -> set[float]:
    """The numbers nothing is counted up to (module docstring). ``listed``: numbers known only as a single entry of a
    collected list, neither as a file nor inside a range."""
    whole = {n for n in known if n >= 1 and n == int(n)}
    alone = {n for n in whole if n > LAST_COUNTED or (annuals and n >= FIRST_YEAR)}
    counted = whole - alone
    if listed & counted:
        others = max(counted - listed, default=min(counted) if len(counted) > 1 else 0)
        alone |= {n for n in listed & counted if n >= FAR and n > TIMES * others}
    return alone


def _map(counted: set[int], first: int, others: set[float]) -> list[tuple[float, float]]:
    """The entries of the map as (first number, last number): every number held, every missing one, a long gap as one."""
    out = [(float(n), float(n)) for n in counted | others]
    for a, b in gaps(counted, first):
        out += [(float(a), float(b))] if b - a >= LONG_GAP else [(float(n), float(n)) for n in range(a, b + 1)]
    return sorted(out)


def _missing(label: str, count: int, overlaps: bool) -> dict:
    entry = {"n": label, "status": "missing", "count": count, "issue_ids": [], "collected_in": []}
    return entry | {"marks": {"issue": 0, "tpb": 0, "omnibus": 0}, "repeat": False, "files": []} if overlaps else entry


def apart(a: Comic, b: Comic) -> bool:
    """Two files that never repeat each other: another language (both known), or two single issues of two
    different ComicVine volumes (two runs of one name in one series)."""
    if other_language(a, b):
        return True
    return (a.format in SINGLE_FORMATS and b.format in SINGLE_FORMATS
            and bool(a.cv_volume_id and b.cv_volume_id) and a.cv_volume_id != b.cv_volume_id)


def _file(c: Comic, labels: dict[int, str]) -> dict:
    kind = "issue" if c.format in SINGLE_FORMATS or c.format == FMT_ANNUAL else c.format
    return {"id": c.id, "kind": kind, "mark": MARK.get(c.format, "issue"),
            "label": labels.get(c.id) or c.file_name, "file": c.file_name, "language": c.language}


def series_coverage(series_name: str, comics: list[Comic], *, overlaps: bool = True, magazine: bool = False,
                    others=frozenset()) -> dict:
    """``overlaps=False``: the number statuses only (Home's "finish" shelf), no markers, files or overlaps.
    ``magazine``: ``_magazine_coverage``. ``others``: ``other_titles``. The map of a manga that has numbered volumes too starts at the first number
    owned: chapters 97-103 next to volumes 1-22 miss no chapter 1-96, the volumes hold them (``missing.missing_numbers``
    has the same rule)."""
    if magazine:
        return _magazine_coverage(comics, overlaps)
    singles: dict[float, list[Comic]] = {}
    # 1.7: annuals are a numbering of their own: counted only in a series of annuals ("X Annual")
    annuals = is_annual(series_name)
    for c in comics:
        if (c.format in SINGLE_FORMATS or (annuals and c.format == FMT_ANNUAL)) and c.number_value is not None:
            for n in values(c):  # "c001-010" is there for every chapter it holds
                singles.setdefault(n, []).append(c)

    covered: dict[float, list[Comic]] = {}
    editions = []
    held: dict[int, set[float]] = {}  # edition id -> the numbers of this series it collects
    ranged: set[float] = set()  # the numbers inside a range of a list ("#1-6")
    by_id = {c.id: c for c in comics}
    for c in comics:
        if c.format not in COLLECTED_FORMATS:
            continue
        ranges = json.loads(c.collected_json or "[]")
        own, other = [], []
        numbers: set[float] = set()
        for r in ranges:
            label = r.get("label") or ""
            if r.get("start") is not None and _belongs(r.get("title"), series_name, exact=c.format == FMT_STORY_ARC,
                                                       others=others):
                own.append(label)
                found = _range_numbers(r)
                numbers.update(found)
                if len(found) > 1:
                    ranged.update(found)
            else:
                other.append(label)
        for n in numbers:
            covered.setdefault(n, []).append(c)
        held[c.id] = numbers
        # single issues of this edition's language (or of an unknown one): a copy in another language is no overlap
        overlap = sorted(n for n in numbers if any(not apart(c, s) for s in singles.get(n, [])))
        editions.append({
            "comic_id": c.id,
            "format": c.format,
            "number": c.number,
            "title": c.title,
            "language": c.language,
            "status": c.collected_status,  # found | manual | failed | pending
            "ranges": own,
            "other_ranges": other,  # e.g. "Annual #1", other series in the same book
            "covers": [_label(n) for n in sorted(numbers)],
            "overlap": [_label(n) for n in overlap],
            "overlap_ranges": compress(overlap),
        })

    labels = {c.id: edition_label(c) for c in comics if c.format in COLLECTED_FORMATS}
    stats = {"issue": 0, "collected": 0, "both": 0, "missing": 0, "repeated": 0, "contained": 0}
    if overlaps:
        for e in editions:
            me, mine = by_id[e["comic_id"]], held[e["comic_id"]]
            found = []
            for other_id, theirs in held.items():
                if other_id == me.id or not mine or apart(me, by_id[other_id]):
                    continue
                shared = mine & theirs
                if shared:
                    found.append({"comic_id": other_id, "label": labels.get(other_id) or by_id[other_id].file_name,
                                  "ranges": compress(shared), "count": len(shared),
                                  "full": mine <= theirs, "same": mine == theirs})
            found.sort(key=lambda o: (not o["full"], -o["count"], o["comic_id"]))
            e["overlaps"] = found
            e["contained_in"] = [o["comic_id"] for o in found if o["full"]]
            # 0.46: where the list came from ("Recalculate coverage"), with the pages an AI web search cited
            source = getattr(me, "collected_source", None)
            e["source"] = source
            e["sources"] = json.loads(getattr(me, "collected_sources_json", None) or "[]") if source == AI_WEB else []
        stats["contained"] = sum(1 for e in editions if e["contained_in"])

    known = set(singles) | set(covered)
    alone = _stands_alone(known, known - set(singles) - ranged, annuals)
    counted = {int(n) for n in known - alone if n >= 1 and n == int(n)}
    from_first = any(c.format == FMT_MANGA and c.number_value is not None for c in comics)
    first = min(counted, default=1) if from_first else 1
    entries = _map(counted, first, {n for n in known if n >= 0 and n not in counted})
    numbers = []
    also_in: dict[int, list[int]] = {}
    for n, end in entries:
        if n not in known:
            count = int(end - n) + 1
            stats["missing"] += count
            numbers.append(_missing(_label(n) if count == 1 else f"{_label(n)}–{_label(end)}", count, overlaps))
            continue
        has_single, has_collected = n in singles, n in covered
        status = "both" if has_single and has_collected else "issue" if has_single else "collected"
        stats[status] += 1
        entry = {
            "n": _label(n),
            "status": status,
            "issue_ids": [c.id for c in singles.get(n, [])],
            "collected_in": [c.id for c in covered.get(n, [])],
        }
        if overlaps:
            holders = singles.get(n, []) + covered.get(n, [])
            marks = {"issue": 0, "tpb": 0, "omnibus": 0}
            for c in holders:
                marks[MARK.get(c.format, "issue")] += 1
            repeat = any(not apart(a, b) for i, a in enumerate(holders) for b in holders[i + 1:])
            stats["repeated"] += repeat
            entry |= {"marks": marks, "repeat": repeat, "files": [_file(c, labels) for c in holders]}
            for s in singles.get(n, []):
                also_in.setdefault(s.id, []).extend(c.id for c in covered.get(n, []) if not apart(s, c))
        numbers.append(entry)
    return {
        "numbers": numbers,
        "editions": editions,
        "stats": stats,
        "max": _label(max(counted or alone)) if counted or alone else None,
        "min": str(first) if counted or not alone else _label(min(alone)),
        "has_collected": bool(editions),
        "unknown_editions": sum(1 for e in editions if not e["covers"]),
        "also_in": also_in,
    }


def _magazine_coverage(comics: list[Comic], overlaps: bool) -> dict:
    """The map of a magazine: its issues in any format (an EPUB issue is format "book"), from the first one owned (a
    magazine at #249 is not missing #1-248). Numbers that start again every year or volume are a map each, one after the
    other ("2024 #3"; services/magazine_order.py)."""
    from .magazine_order import coverage_parts

    numbers: list[dict] = []
    stats = {"issue": 0, "collected": 0, "both": 0, "missing": 0, "repeated": 0, "contained": 0}
    for period, owned in coverage_parts(comics):
        for n, end in _map(set(owned), min(owned), set()):
            n, end = int(n), int(end)
            label = f"{period}#{n}" if period else str(n)
            if n not in owned:
                stats["missing"] += end - n + 1
                numbers.append(_missing(label if n == end else f"{label}–{end}", end - n + 1, overlaps))
                continue
            files = owned[n]
            stats["issue"] += 1
            entry = {"n": label, "status": "issue", "issue_ids": [c.id for c in files], "collected_in": []}
            if overlaps:
                repeat = any(not apart(a, b) for i, a in enumerate(files) for b in files[i + 1:])
                stats["repeated"] += repeat
                entry |= {"marks": {"issue": len(files), "tpb": 0, "omnibus": 0}, "repeat": repeat,
                          "files": [_file(c, {}) for c in files]}
            numbers.append(entry)
    return {"numbers": numbers, "editions": [], "stats": stats, "max": numbers[-1]["n"] if numbers else None,
            "min": numbers[0]["n"] if numbers else "1", "has_collected": False, "unknown_editions": 0, "also_in": {}}


class _Part:
    """A collected edition as one volume of a creative run sees it: only the ranges of that volume."""

    def __init__(self, comic, ranges: list[dict]):
        self._comic, self.collected_json = comic, json.dumps(ranges)

    def __getattr__(self, name):
        return getattr(self._comic, name)


def creative_coverage(series_name: str, comics: list[Comic], volumes: list[int], *, overlaps: bool = True,
                      others=frozenset()) -> dict:
    """The coverage of a creative run (services/creative_runs.py): one series, several volumes, each with its own
    numbering. Every volume is covered on its own (a single issue by its volume year, a collected range by the run
    year it names, else by its edition's year), so "#1" of the 2011 volume and "#1" of the 2014 volume are two
    issues: nothing counts twice and nothing is missing because the other volume is shorter. The numbers come back
    as "2011 #1", volume after volume."""
    from .creative_runs import volume_for, volume_year

    whole = series_coverage(series_name, comics, overlaps=overlaps, others=others)
    numbers: list[dict] = []
    stats = dict.fromkeys(whole["stats"], 0)
    stats["contained"] = whole["stats"].get("contained", 0)
    also_in: dict[int, list[int]] = {}
    for volume in volumes:
        part: list = []
        for c in comics:
            own = volume_for(volumes, c.year, volume_year(c.volume))
            if c.format not in COLLECTED_FORMATS:
                if own == volume:
                    part.append(c)
                continue
            ranges = [r for r in json.loads(c.collected_json or "[]") if isinstance(r, dict)]
            mine = [r for r in ranges if volume_for(volumes, c.year, r.get("year") if isinstance(
                r.get("year"), int) else volume_year(c.volume)) == volume]
            if mine:
                part.append(_Part(c, mine))
        found = series_coverage(series_name, part, overlaps=overlaps, others=others)
        if not any(n["status"] != "missing" for n in found["numbers"]):
            continue
        for n in found["numbers"]:
            numbers.append({**n, "n": f"{volume} #{n['n']}", "volume": volume})
        for key in ("issue", "collected", "both", "missing", "repeated"):
            stats[key] += found["stats"].get(key, 0)
        for issue_id, ids in found.get("also_in", {}).items():
            also_in.setdefault(issue_id, []).extend(ids)
    return {**whole, "numbers": numbers, "stats": stats, "also_in": also_in, "max": None, "volumes": volumes}


def issue_notes(coverage: dict, labels: dict[int, str]) -> dict[int, list[str]]:
    """For every single issue: the collected editions that also contain it (in its language, or an unknown one)."""
    notes: dict[int, list[str]] = {}
    for issue_id, edition_ids in coverage.get("also_in", {}).items():
        if edition_ids:
            notes[issue_id] = [labels[cid] for cid in edition_ids if cid in labels]
    return notes
