"""Synthetic comic libraries with a known answer, for measuring how files are put into series.

Every name here is invented (titles from two word lists, people from a list of made-up names, made-up scan
groups). A "title" gets a few runs of single issues (each run starts in its own year and has its own main
writer), and around them the collected editions real libraries hold: TPBs named like the run, "<Title> by <Writer>"
lines, omnibuses of an old run printed decades later, fan-made and second editions, Epic Collection style lines,
annuals, other-language copies, duplicate scans, ComicVine renames and look-alike series that must stay apart.

Each file carries what the app would know about it (its file name, the series name ComicInfo / ComicVine / the AI
gave, the format as detected, writers, the collected-issues list with its noise, ComicVine ids) and the series it
belongs in under three policies:

- ``line``: single issues and editions named like the run go to the run they reprint (the 1.3 rule); a named line
  ("<Title> by <Writer>", any spelling of its creators, omnibus, fan-made and second editions) is a series of its
  own per run it reprints; an "Epic Collection" style line is one series.
- ``run``: every edition goes to the run it reprints, whatever its line name (an "Epic Collection" style line stays
  a series of its own: its volumes follow a character's whole history, not one run).
- ``family``: like ``line``, but a creator line is one series across runs.

An edition that reprints two runs accepts either. ``PROFILE`` holds invented round rates for the noise; pass
another profile to calibrate on your own library.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

PROFILE = {
    "ranges": 0.6,  # a collected edition has a collected-issues list
    "range_year": 0.3,  # that list names the run's start year
    "garbage": 0.1,  # a noise label (OCR) next to the real ranges
    "writer": 0.95,  # writers known
    "cv_issue": 0.15,  # a single issue is matched to ComicVine
    "cv_edition": 0.1,  # a collected edition is matched to its ComicVine volume
    "catalogue": 0.5,  # a run is in the cached ComicVine volume list
    "volume_year": 0.05,  # ComicInfo <Volume> holds the run's start year
    "misformat": 0.1,  # a TPB detected as an omnibus
    "foreign": 0.3,  # the cached ComicVine list also holds a translation's volume of the title (another publisher)
    "book_volumes": 0.3,  # ... and one-book volumes named like the title (a TPB or a one-shot, 1-3 issues)
    "volume_wrong": 0.03,  # ComicInfo <Volume> of an edition holds the edition's own year
    "cover_ahead": 0.15,  # a run's issues are cover-dated a year after its start year
    "late_collection": 0.3,  # a "Complete Collection" paperback line printed years after the run
    "spelling": 0.1,  # a writer spelled another way ("A. Quill")
    "year_off": 0.05,  # a collected list names the run a year off its start (an indicia year against a listed one)
    # the publishing rhythm (the prototype's rules assume about these; perturb them to test that assumption)
    "cadence": [12],  # issues a year, one value per run drawn from this list
    "tpb_size": [5, 6],  # issues a TPB collects
    "tpb_lag": [0, 0, 1],  # years between a TPB's last issue and the TPB
}

ADJ = ["Crimson", "Silver", "Night", "Hollow", "Azure", "Ember", "Frost", "Golden", "Velvet", "Copper", "Ivory",
       "Scarlet", "Obsidian", "Pale", "Thorn", "Ashen", "Cobalt", "Saffron", "Lunar", "Rust"]
NOUN = ["Warden", "Lark", "Comet", "Sentinel", "Harbinger", "Vesper", "Rook", "Specter", "Tempest", "Mariner",
        "Paladin", "Wraith", "Corsair", "Lantern", "Nomad", "Heron", "Bastion", "Quarry", "Jackal", "Sparrow"]
PEOPLE = ["Ada Quill", "Bo Penn", "Cal Varga", "Dina Holt", "Ezra Lund", "Fay Moreau", "Gil Okafor", "Hana Brisk",
          "Ivo Kettle", "Jun Marrow", "Kit Sallow", "Lou Fennick", "Mara Dunmore", "Ned Ashgrove", "Oona Pike",
          "Pim Larkspur", "Rhea Toller", "Sol Imrie", "Tova Grange", "Uri Bellweather"]
ARTISTS = ["Vic Harrow", "Wen Calloway", "Yara Stroud", "Zed Mallory"]
WORDS = ["Dark", "Harbor", "Glass", "Oath", "Ruin", "Echo", "Ledger", "Hunger", "Lantern", "Winter", "Debt",
         "Spire", "Choir", "Siege", "Ember", "Riddle", "Tide", "Mask", "Vow", "Throne"]
GROUPS = ["(Digital) (Papercut)", "(Digital) (Inkwell-Scans)", "(Webrip) (NoGroup)", "(Digital-HD) (Margin)"]


@dataclass
class Item:
    uid: int
    file_name: str
    fmt: str  # the format as detected (may be wrong)
    language: str = "en"
    series: str | None = None  # a series name ComicInfo, ComicVine or the AI gave (None: the file name's)
    writers: list[str] = field(default_factory=list)
    collected: list[dict] = field(default_factory=list)
    cv_volume_id: int | None = None
    cv_issue_id: int | None = None
    volume: int | None = None  # ComicInfo <Volume> as a year
    truth: dict[str, frozenset[str]] = field(default_factory=dict)  # policy -> acceptable series labels
    family: str = ""  # scenario tag for per-family scores
    world: int = 0


@dataclass
class Run:
    start: int
    length: int
    writer: str
    cv_id: int
    cadence: int = 12
    ahead: int = 0  # cover dates run this many years ahead of the start year

    def year_of(self, n: int) -> int:
        return self.start + self.ahead + (n - 1) // self.cadence


@dataclass
class World:
    items: list[Item]
    catalogue: dict[int, dict]  # cached ComicVine volumes: id -> {name, start_year, count_of_issues}


def _title(rng: random.Random, used: set[str]) -> str:
    while True:
        name = f"{rng.choice(ADJ)} {rng.choice(NOUN)}"
        if name not in used:
            used.add(name)
            return name


def _surname(person: str) -> str:
    return person.split()[-1]


class _Maker:
    def __init__(self, rng: random.Random, profile: dict, world: int):
        self.rng, self.p, self.world = rng, profile, world
        self.items: list[Item] = []
        self.catalogue: dict[int, dict] = {}
        self.cv_next = 100000 + world * 1000
        self.names: set[str] = set()

    def chance(self, key: str) -> bool:
        return self.rng.random() < self.p[key]

    def cv_id(self) -> int:
        self.cv_next += 1
        return self.cv_next

    def add(self, file_name: str, fmt: str, truth: dict, family: str, **kw) -> Item | None:
        if file_name in self.names:  # the same file twice (an issue slice and the old-run issues): one file
            return None
        self.names.add(file_name)
        item = Item(uid=0, file_name=file_name, fmt=fmt, truth={k: frozenset(v) for k, v in truth.items()},
                    family=family, world=self.world, **kw)
        self.items.append(item)
        return item

    def ranges(self, title: str, run: Run, first: int, last: int, *, extra: bool = False,
               force_year: bool | None = None) -> list[dict]:
        if not self.chance("ranges"):
            return []
        year = run.start if (force_year if force_year is not None else self.chance("range_year")) else None
        if year and self.chance("year_off"):
            year += 1  # the same run under another source's year: never joined for the year alone
        out = [{"title": title, "start": str(first), "end": str(last), "year": year,
                "label": f"{title}{f' ({year})' if year else ''} #{first}-{last}"}]
        if extra:
            out.append({"title": f"{self.rng.choice(ADJ)} {self.rng.choice(NOUN)}", "start": "9", "end": "10",
                        "year": None, "label": "material"})
        if self.chance("garbage"):
            noise = self.rng.choice([f"img {title}", f"_ {title[:2]}", f"magazine for as {title.upper()}",
                                     f"{title[:3].lower()}"])
            out.append({"title": noise, "start": str(self.rng.randint(1, 40)), "end": None, "year": None,
                        "label": noise})
        return out

    def writers(self, *names: str) -> list[str]:
        if not self.chance("writer"):
            return []
        return [f"{n.split()[0][0]}. {n.split()[-1]}" if self.chance("spelling") else n for n in names]


def title_world(rng: random.Random, title: str, profile: dict, world: int, used: set[str]) -> World:
    m = _Maker(rng, profile, world)
    group = rng.choice(GROUPS)
    # runs: an old one sometimes, then modern relaunches; consecutive runs may share their writer
    starts: list[int] = []
    if rng.random() < 0.5:
        starts.append(rng.choice([1964, 1968, 1972, 1979]))
    if rng.random() < 0.4:
        starts.append(rng.choice([1993, 1998, 2001]))
    modern = sorted(rng.sample([2008, 2011, 2014, 2015, 2016, 2019, 2022, 2024], rng.choice([2, 2, 3])))
    starts += modern
    people = rng.sample(PEOPLE, 6)
    runs: list[Run] = []
    for i, start in enumerate(starts):
        length = rng.randint(120, 380) if start < 1990 else rng.randint(40, 130) if start < 2005 \
            else rng.randint(12, 40)
        cadence = rng.choice(profile["cadence"])
        if i + 1 < len(starts):  # a title's runs follow each other: this one ends before the next begins
            length = max(4, min(length, (starts[i + 1] - start) * cadence))
        writer = runs[-1].writer if runs and start >= 2005 and rng.random() < 0.35 else people[i % len(people)]
        run = Run(start, length, writer, m.cv_id(), cadence,
                  1 if start >= 2005 and m.chance("cover_ahead") else 0)
        runs.append(run)
        if m.chance("catalogue"):
            m.catalogue[run.cv_id] = {"name": title, "start_year": start, "count_of_issues": length,
                                      "publisher": "Example Comics"}
    if m.chance("foreign"):  # a translation's volume: no run of the title
        m.catalogue[m.cv_id()] = {"name": title, "start_year": rng.choice(starts) + rng.randint(1, 3),
                                  "count_of_issues": rng.randint(6, 40), "publisher": "Beispiel Verlag"}
    if m.chance("book_volumes"):  # a TPB or a one-shot catalogued as a volume of that name
        m.catalogue[m.cv_id()] = {"name": title, "start_year": rng.randint(2009, 2025),
                                  "count_of_issues": rng.randint(1, 3), "publisher": "Example Comics"}
    R = {run.start: f"R:{title}@{run.start}" for run in runs}

    def three(label_line, label_run, label_family):
        return {"line": label_line, "run": label_run, "family": label_family}

    # single issues of some runs (a slice), sometimes renamed by a ComicVine match
    for run in runs:
        if run.start < 2005 and rng.random() < 0.7:
            continue
        if rng.random() < 0.35:
            continue
        first = rng.randint(1, max(1, run.length - 10))
        for n in range(first, min(run.length, first + rng.randint(3, 10)) + 1):
            year = run.year_of(n)
            cv = rng.random() < profile["cv_issue"]
            renamed = cv and rng.random() < 0.4
            m.add(f"{title} {n:03d} ({year}) {group}.cbz", "issue",
                  three({R[run.start]}, {R[run.start]}, {R[run.start]}),
                  "cv_renamed" if renamed else "issues",
                  series=f"{title}: {rng.choice(WORDS)} {rng.choice(WORDS)}" if renamed else None,
                  writers=m.writers(run.writer), cv_volume_id=run.cv_id if cv else None,
                  cv_issue_id=m.cv_id() if cv else None)

    # TPBs named like the run, numbered per run (the 1.3 rule: they join the run they reprint)
    for run in runs:
        if run.start < 2005 or rng.random() < 0.3:
            continue
        per = rng.choice(profile["tpb_size"])
        for vol in range(1, max(1, run.length // per) + 1):
            first, last = (vol - 1) * per + 1, min(run.length, vol * per)
            year = run.year_of(last) + rng.choice(profile["tpb_lag"])
            sub = f"{rng.choice(WORDS)} {rng.choice(WORDS)}"
            cv = m.chance("cv_edition")
            m.add(f"{title} v{vol:02d} - {sub} ({year}) {group}.cbz", "tpb",
                  three({R[run.start]}, {R[run.start]}, {R[run.start]}), "run_tpb",
                  writers=m.writers(run.writer), collected=m.ranges(title, run, first, last),
                  cv_volume_id=m.cv_id() if cv else None,
                  volume=run.start if m.chance("volume_year") else year if m.chance("volume_wrong") else None)
            if vol == 1 and rng.random() < 0.3:  # the same volume in another language: the same series
                m.add(f"{title} v01 - {sub} ({year + rng.randint(1, 4)}) (PL).cbz", "tpb",
                      three({R[run.start]}, {R[run.start]}, {R[run.start]}), "translation",
                      language="pl", writers=m.writers(run.writer), collected=[])

    # creator lines: "<Title> by <Writer>" per modern run, the same writer's next run restarting or
    # continuing under a longer name, omnibus / second / fan-made editions, a junk tail from OCR or the AI
    by_writer: dict[str, list[Run]] = {}
    for run in runs:
        if run.start >= 2005:
            by_writer.setdefault(run.writer, []).append(run)
    for writer, wruns in by_writer.items():
        if rng.random() < 0.4:
            continue
        line = f"{title} by {writer}"
        fam = f"L:{title}|{_surname(writer)}"
        artist = rng.choice(ARTISTS)
        for k, run in enumerate(wruns):
            per = rng.choice(profile["tpb_size"])
            name = line if k == 0 or rng.random() < 0.5 else f"{title} by {writer} & {artist}"
            short = name if rng.random() < 0.7 else f"{title} by {_surname(writer)} & {_surname(artist)}"
            vols = max(1, min(7, run.length // per))
            offset = 0 if k == 0 or rng.random() < 0.6 else 3  # a second run's TPBs continue the numbers (v04...)
            label = {f"{fam}@{run.start}"}
            for vol in range(1, vols + 1):
                first, last = (vol - 1) * per + 1, min(run.length, vol * per)
                year = run.year_of(last) + rng.choice(profile["tpb_lag"]) + rng.choice([0, 1])
                fmt = "omnibus" if m.chance("misformat") else "tpb"
                ci_series = f"{name} Vol. {vol + offset} Collection" if rng.random() < 0.08 else None
                m.add(f"{short} v{vol + offset:02d} ({year}) {group}.cbz", fmt,
                      three(label, {R[run.start]}, {fam}), "creator_line_misformat" if fmt == "omnibus"
                      else "creator_line_junk" if ci_series else "creator_line_run2" if k else "creator_line",
                      series=ci_series, writers=m.writers(writer),
                      collected=m.ranges(title, run, first, last, extra=rng.random() < 0.3))
                if vol == 1 and rng.random() < 0.3:  # another scan of v01 with another year, no title
                    m.add(f"{short} v{vol + offset:02d} ({year + 1}) (Scan).cbz", "tpb",
                          three(label, {R[run.start]}, {fam}), "duplicate_scan", writers=m.writers(writer),
                          collected=[])
        first_run = wruns[0]
        if rng.random() < 0.5:  # an official omnibus printed years later (a second edition), and a fan-made one
            span = min(first_run.length, rng.choice([18, 27]))
            year = max(rng.choice([2021, 2023, 2025]), first_run.year_of(span) + 2)
            m.add(f"{line} Omnibus v01 ({year}, 2nd edition) {group}.cbz", "omnibus",
                  three({f"{fam}@{first_run.start}"}, {R[first_run.start]}, {fam}), "creator_omnibus",
                  writers=m.writers(writer), collected=m.ranges(title, first_run, 1, span))
            if rng.random() < 0.6:
                m.add(f"{line} Omnibus Vol. 1 (Fan Made) ({max(rng.choice([2016, 2017, 2018]), first_run.year_of(span) + 1)}).cbz",
                      "omnibus",
                      three({f"{fam}@{first_run.start}"}, {R[first_run.start]}, {fam}), "fan_made",
                      writers=m.writers(writer), collected=[])
            if len(wruns) > 1 and rng.random() < 0.6:  # a second volume spanning both runs: either is right
                second = wruns[1]
                m.add(f"{line} Omnibus v02 ({year + 1}, 2nd edition) {group}.cbz", "omnibus",
                      three({f"{fam}@{first_run.start}", f"{fam}@{second.start}"},
                            {R[first_run.start], R[second.start]}, {fam}), "spanning_omnibus",
                      writers=m.writers(writer),
                      collected=m.ranges(title, first_run, span + 1, first_run.length)
                      + m.ranges(title, second, 1, min(second.length, 18)))
        if first_run.start <= 2016 and m.chance("late_collection"):  # paperbacks printed long after the run
            for vol in range(1, min(3, max(1, first_run.length // 12)) + 1):
                first, last = (vol - 1) * 12 + 1, min(first_run.length, vol * 12)
                m.add(f"{line} - The Complete Collection v{vol:02d} ({first_run.year_of(last) + rng.randint(5, 9)}) "
                      f"{group}.cbz", "tpb",
                      three({f"{fam}@{first_run.start}"}, {R[first_run.start]}, {fam}), "late_collection",
                      writers=m.writers(writer), collected=m.ranges(title, first_run, first, last))
        if rng.random() < 0.3:  # another writer's line of the same title: never the same series
            other = rng.choice([p for p in PEOPLE if p != writer])
            run = rng.choice(runs)
            m.add(f"{title} by {other} v01 ({run.start + 1}) {group}.cbz", "tpb",
                  three({f"L:{title}|{_surname(other)}@{run.start}"}, {R[run.start]},
                        {f"L:{title}|{_surname(other)}"}), "other_creator",
                  writers=m.writers(other), collected=m.ranges(title, run, 1, 6))

    # an omnibus line of the old run, printed decades later, no year in its lists
    old = [run for run in runs if run.start < 1990]
    if old and rng.random() < 0.8:
        run = old[0]
        if rng.random() < 0.3:  # some of its single issues are in the library
            for n in range(1, rng.randint(4, 9)):
                m.add(f"{title} {n:03d} ({run.year_of(n)}) {group}.cbz", "issue",
                      {"line": {R[run.start]}, "run": {R[run.start]}, "family": {R[run.start]}}, "old_issues",
                      writers=m.writers(run.writer))
        bounds = [1, 42, 75, 120]
        for vol in range(1, 4):
            first, last = bounds[vol - 1], min(run.length, bounds[vol] - 1)
            year = 2016 + vol * rng.randint(1, 3)
            m.add(f"{title} Omnibus v{vol:02d} ({year}) {group}.cbz", "omnibus",
                  {"line": {R[run.start]}, "run": {R[run.start]}, "family": {R[run.start]}}, "old_omnibus",
                  writers=m.writers(run.writer),
                  collected=m.ranges(title, run, first, last, extra=True, force_year=rng.random() < 0.15))
        if rng.random() < 0.5:  # an Epic Collection style line: a series of its own, out-of-order years
            label = f"E:{title} Epic Collection"
            for vol in rng.sample(range(1, 12), 4):
                first = (vol - 1) * 12 + 1
                m.add(f"{title} Epic Collection v{vol:02d} - {rng.choice(WORDS)} ({rng.randint(2014, 2025)}) "
                      f"{group}.cbz", "tpb", {"line": {label}, "run": {label}, "family": {label}},
                      "epic", writers=m.writers(run.writer), collected=m.ranges(title, run, first, first + 11))

    # annuals: every year a series of its own
    if rng.random() < 0.3:
        run = runs[-1]
        for year in (run.start, run.start + 1):
            label = f"A:{title} Annual@{year}"
            m.add(f"{title} Annual 001 ({year}) {group}.cbz", "issue",
                  {"line": {label}, "run": {label}, "family": {label}}, "annual", writers=m.writers(run.writer))

    # look-alikes that must stay apart: "<Title> Noir" issues, "<Title>: <Subtitle>" one-shot TPB
    if rng.random() < 0.4:
        label = f"N:{title} Noir"
        for n in range(1, 5):
            m.add(f"{title} Noir {n:03d} (2010) {group}.cbz", "issue",
                  {"line": {label}, "run": {label}, "family": {label}}, "lookalike", writers=m.writers(people[-1]))
    if rng.random() < 0.4:
        sub = f"{rng.choice(WORDS)} {rng.choice(WORDS)}"
        label = f"N:{title}: {sub}"
        m.add(f"{title} - {sub} (2011) {group}.cbz", "tpb", {"line": {label}, "run": {label}, "family": {label}},
              "lookalike", writers=m.writers(people[-2]))
    return World(m.items, m.catalogue)


def make(seed: int, titles: int = 40, profile: dict | None = None) -> World:
    """A library of ``titles`` invented titles; uids follow the generation order."""
    rng = random.Random(seed)
    profile = {**PROFILE, **(profile or {})}
    used: set[str] = set()
    items: list[Item] = []
    catalogue: dict[int, dict] = {}
    for n in range(titles):
        world = title_world(rng, _title(rng, used), profile, n, used)
        items += world.items
        catalogue.update(world.catalogue)
    for uid, item in enumerate(items, start=1):
        item.uid = uid
    return World(items, catalogue)


def arrival(world: World, order: str, seed: int) -> list[Item]:
    """The order files are accepted in: ``name`` (the Dump list sorted by file name) or ``shuffle``."""
    items = list(world.items)
    if order == "name":
        return sorted(items, key=lambda i: (i.file_name.casefold(), i.uid))
    random.Random(seed).shuffle(items)
    return items
