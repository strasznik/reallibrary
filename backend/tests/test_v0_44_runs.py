"""0.44: one name, several runs. A Dump frame of one name can hold TPBs of several runs (v01 several
times, each with another year). Among collected editions of one name a volume number that repeats with another
year starts another run (``library.volume_runs``), in the library (``_pick_run``) and in the Dump grouping; the
start year is a boundary for single issues too (``library.issue_fits``)."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import organizer
from app.services.library import assign_series, volume_runs
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

# a frame of five runs (file-name years; 2001 run = v01 2002 / v02 2003)
FRAME_TPBS = [
    ("v01 - First Light (2002)", "1", 2002), ("v02 - Last Ember (2003)", "2", 2003),
    ("v01 - Wings & Horns (2009)", "1", 2009), ("v02 - Cold Echoes (2009)", "2", 2009),
    ("v03 - Still Waiting (2010)", "3", 2010),
    ("v01 - Sharp Turns (2014)", "1", 2014), ("v02 - Seek-Hope (2015)", "2", 2015),
    ("v03 - Roads-Maps (2015)", "3", 2015),
    ("v01 - Debts Of The North (2019)", "1", 2019), ("v02 - The Paper Crown (2019)", "2", 2019),
    ("- Rope & the New Arrivals (2011)", None, 2011), ("- Storm To Be Weathered By (2011)", None, 2011),
    ("- Under The Bell (2014)", None, 2014),
]


def test_the_rule_on_a_frame_of_several_runs():
    new = [(i, float(n), y, t) for i, (t, n, y) in enumerate(FRAME_TPBS) if n]
    runs = volume_runs([], new)
    by_run: dict[str, list[int]] = {}
    for i, label in runs.items():
        by_run.setdefault(label, []).append(i)
    assert by_run == {"y2002": [0, 1], "y2009": [2, 3, 4], "y2014": [5, 6, 7], "y2019": [8, 9]}
    # the order the files come in does not matter
    assert volume_runs([], list(reversed(new))) == runs


def test_classic_volumes_stay_one_run():
    """v01 2012, v02 2015, no number repeated: nothing splits (the 0.2x rule for Classic volumes)."""
    assert volume_runs([], [(1, 1.0, 2012, "A"), (2, 2.0, 2015, "B"), (3, 3.0, 2016, "C")]) == {}
    assert volume_runs([], [(1, 1.0, 2012, None), (2, 1.0, 2012, None)]) == {}  # the same book twice
    # two scans of one book (no titles, or the same title) in other years: still one book, no other run
    assert volume_runs([], [(1, 1.0, 2019, None), (2, 1.0, 2021, None)]) == {}
    assert volume_runs([], [(1, 1.0, 2019, "v01 - Saga"), (2, 1.0, 2021, "Saga")]) == {}


def test_a_volume_joins_a_library_run_that_misses_it():
    fixed = [("run7", 2.0, 2009, "Cold Echoes"), ("run7", 3.0, 2010, "Still Waiting"), ("run8", 1.0, 2014, "Sharp")]
    assert volume_runs(fixed, [(1, 1.0, 2009, "Wings")]) == {1: "run7"}  # the v01 its run lacks
    assert volume_runs(fixed, [(2, 2.0, 2015, "Seek")]) == {2: "run8"}  # after v01 2014, no v02 there yet
    assert volume_runs(fixed, [(3, 1.0, 2019, "Debts")]) == {3: "y2019"}  # v01 again: a new run


def _comics_lib(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


def _library_issues(db, name: str, specs) -> list[Comic]:
    """Library single issues: (number, year, format). The file is named after another series ("single" instead of
    "issue", which is a word before the number, not a part of a name), so it joins ``name`` only here."""
    lib = _comics_lib(db)
    out = []
    for number, year, fmt in specs:
        word = "single" if fmt == "issue" else fmt
        path = make_cbz(Path(lib.path) / name / f"{name} {word} {number} ({year}).cbz")
        comic = import_file(db, path)
        comic.series_name, comic.format, comic.number, comic.year, comic.volume = name, fmt, number, year, None
        comic.number_value, comic.language = float(number), "en"
        assign_series(db, comic, lib)
        db.flush()
        out.append(comic)
    return out


def _dump_tpbs(db, libs, name: str, specs) -> list[Comic]:  # noqa: F811
    out = []
    for title, number, year in specs:
        comic = import_file(db, make_cbz(libs / "Dump" / f"{name} {title}.cbz"))
        comic.series_name, comic.format, comic.year, comic.volume, comic.language = name, "tpb", year, None, "en"
        comic.title = title.strip(" -")
        comic.number, comic.number_value = number, float(number) if number else None
        out.append(comic)
    for comic in out:
        organizer.propose(db, comic)
    db.flush()
    return out


def _groups(db, comics) -> dict[int, str]:
    rows = [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)), c) for c in comics]
    return organizer.dump_group_keys(db, rows)


def test_a_frame_of_several_runs_splits_into_runs_and_accept_files_them_apart(libs):  # noqa: F811
    with session_scope() as db:
        issues = _library_issues(db, "Xfrc", [("1", 1991, "issue"), ("2", 1991, "issue"), ("8", 1992, "issue")])
        old = db.get(Series, issues[0].series_id)
        tpbs = _dump_tpbs(db, libs, "Xfrc", FRAME_TPBS)
        g = _groups(db, tpbs)
        runs = {}
        for comic, (title, number, year) in zip(tpbs, FRAME_TPBS):
            runs.setdefault(organizer.run_label(g[comic.id]), []).append(title)
        # a new run of TPBs is a series of its own ("o"): never the issues' series of that year by the year alone
        assert set(runs) == {"", "o2002", "o2009", "o2014", "o2019"}
        # the 1991 collections (unnumbered) stay with the series as a whole: left for the AI
        assert sorted(runs[""]) == sorted(t for t, n, _ in FRAME_TPBS if not n)
        assert len(runs["o2009"]) == 3 and len(runs["o2014"]) == 3
        listed = organizer.existing_series(db, db.scalar(select(OrganizeItem).where(
            OrganizeItem.comic_id == tpbs[2].id)), tpbs[2], target=organizer.label_target("o2009"))
        assert listed is None  # a new series, not the 1991 issues' series
        ids = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
        old_id = old.id
    # accept every numbered TPB, one at a time and in a mixed order
    numbered = [i for i, (_, n, _) in zip(ids, FRAME_TPBS) if n]
    for item_id in [numbered[4], numbered[0], numbered[7], numbered[2], numbered[9], numbered[1], numbered[3],
                    numbered[5], numbered[6], numbered[8]]:
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))
    with session_scope() as db:
        lib = _comics_lib(db)
        series = {s.key: s for s in db.scalars(select(Series).where(Series.library_id == lib.id,
                                                                    Series.key.like("xfrc%")))}
        assert set(series) == {"xfrc", "xfrc@2002", "xfrc@2009", "xfrc@2014", "xfrc@2019"}
        assert series["xfrc"].id == old_id
        assert db.scalar(select(Comic.id).where(Comic.series_id == old_id, Comic.format == "tpb")) is None
        for key, count, year in (("xfrc@2009", 3, 2009), ("xfrc@2014", 3, 2014), ("xfrc@2002", 2, 2002),
                                 ("xfrc@2019", 2, 2019)):
            assert len(list(db.scalars(select(Comic).where(Comic.series_id == series[key].id)))) == count
            assert series[key].year == year


def test_classic_volumes_in_the_library_stay_one_series(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        made = []
        for n, y in ((2, 2015), (1, 2012), (3, 2016)):
            comic = import_file(db, make_cbz(Path(lib.path) / "Grimc" / f"Grimc Classic v0{n} ({y}).cbz"))
            comic.series_name, comic.format, comic.year, comic.number, comic.number_value = \
                "Grimc Classic", "tpb", y, str(n), float(n)
            comic.language, comic.volume = "en", y  # ComicInfo <Volume> differs per book
            comic.series_id = None  # placed as a new file with these values (0.45: a rescan keeps its run)
            assign_series(db, comic, lib)
            db.flush()
            made.append(comic)
        assert len({c.series_id for c in made}) == 1


def test_a_pinned_series_keeps_its_runs(libs):  # noqa: F811
    """A user merged (pinned) two runs' TPBs into one series: a rescan never splits them again."""
    with session_scope() as db:
        lib = _comics_lib(db)
        a = import_file(db, make_cbz(Path(lib.path) / "Pinx" / "Pinx v01 (2002).cbz"))
        b = import_file(db, make_cbz(Path(lib.path) / "Pinx" / "Pinx v01 (2009).cbz"))
        for comic, year in ((a, 2002), (b, 2009)):
            comic.series_name, comic.format, comic.year, comic.number, comic.number_value = "Pinx", "tpb", year, "1", 1.0
            comic.language, comic.title = "en", f"Book of {year}"
            assign_series(db, comic, lib)
            db.flush()
        assert a.series_id != b.series_id  # the rule split them
        pinned = db.get(Series, a.series_id)
        pinned.name_locked = True
        b.series_id = pinned.id  # a manual merge (series_merge moves by series_id)
        db.flush()
        for comic in (a, b):
            assign_series(db, comic, lib)  # a rescan
        assert a.series_id == b.series_id == pinned.id


def test_issues_never_cross_a_start_year(libs):  # noqa: F811
    """A long-lived name: 1991 issues and annuals, a 2019 run #1-10, a 2014 run #8-15, TPBs of other years."""
    with session_scope() as db:
        lib = _comics_lib(db)
        old = _library_issues(db, "Xyrun", [(str(n), 1991 + (n - 1) // 12, "issue") for n in range(1, 20)])
        annual = _library_issues(db, "Xyrun", [("1", 1992, "annual")])[0]
        old_id = old[0].series_id
        assert annual.series_id == old_id

        def place(number, year, fmt="issue"):
            path = make_cbz(Path(lib.path) / "Xyrun" / f"new {fmt} {number} {year}.cbz")
            comic = import_file(db, path)
            comic.series_name, comic.format, comic.number, comic.year, comic.volume = "Xyrun", fmt, number, year, None
            comic.number_value, comic.language, comic.title = float(number), "en", f"Story {number}-{year}"
            assign_series(db, comic, lib)
            db.flush()
            return comic

        late = [place(str(n), 2019) for n in range(1, 11)]  # 2019 #1-10
        assert old_id not in {c.series_id for c in late} and len({c.series_id for c in late}) == 1
        new_run = db.get(Series, late[0].series_id)
        assert new_run.year == 2019 and new_run.key == "xyrun@2019"
        mid = [place(str(n), 2014) for n in range(8, 16)]  # 2014 #8-15
        assert len({c.series_id for c in mid}) == 1 and mid[0].series_id not in (old_id, new_run.id)
        late_annual = place("1", 1992, "annual")  # a 1992 annual: the 1991 run, never 2019
        assert late_annual.series_id in (old_id, annual.series_id)
        assert place("20", 1992).series_id == old_id  # a 1992 issue the old run misses: joins it
        # a TPB never joins a run that holds only single issues once its volume number repeats
        tpbs = []
        for n, y in ((1, 2009), (1, 2014), (1, 2019), (2, 2019)):
            tpbs.append(place(str(n), y, "tpb"))
        assert old_id not in {c.series_id for c in tpbs[1:]}
        assert tpbs[2].series_id == tpbs[3].series_id != tpbs[1].series_id


def test_tpbs_of_a_run_and_issues_of_that_year_stay_apart_without_evidence(libs):  # noqa: F811
    """A TPB joins the series of its single issues only when verifiably the same run. The 2014 TPBs split
    off by the rule and 2014 single issues are two series; nothing puts issues into the TPBs' own series."""
    with session_scope() as db:
        _library_issues(db, "Xtwin", [("1", 1991, "issue"), ("8", 1992, "issue")])
        tpbs = _dump_tpbs(db, libs, "Xtwin", [("v01 - Old (2002)", "1", 2002), ("v01 - Dirty (2014)", "1", 2014)])
        ids = [db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == c.id)) for c in tpbs]
    for item_id in ids:
        with session_scope() as db:
            organizer.apply_item(db, db.get(OrganizeItem, item_id))
    with session_scope() as db:
        lib = _comics_lib(db)
        own = db.scalar(select(Series).where(Series.key == "xtwin@2014"))
        assert own is not None and own.year_locked
        issue = import_file(db, make_cbz(Path(lib.path) / "Xtwin" / "Xtwin 008 (2014).cbz"))
        issue.series_name, issue.format, issue.number, issue.number_value = "Xtwin", "issue", "8", 8.0
        issue.year, issue.volume, issue.language = 2014, None, "en"
        assign_series(db, issue, lib)
        db.flush()
        assert issue.series_id != own.id and db.get(Series, issue.series_id).key == "xtwin@2014-2"
