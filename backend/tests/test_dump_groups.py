"""Dump groups come from the current proposals, computed on every list: the files of one series (one target
library, one language) are one frame whatever their file names say, and a file the analysis finishes later
(or a ComicVine / AI match renames) joins its series on the next list. Different series and other-language
copies stay apart; grouping never changes or removes a file."""

from pathlib import Path

from sqlalchemy import select

from app.api import manage
from app.db import session_scope
from app.models import Library, OrganizeItem
from app.services import dump_cache, organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _listed(ids, monkeypatch) -> dict[int, dict]:
    """GET /api/dump, the handler itself, over this test's files only: the list proposes for every file without a
    proposal, and files other test modules leave in the shared Dump must stay as those modules expect them."""
    pending = organizer.pending_dump_comics
    with monkeypatch.context() as m:
        m.setattr(organizer, "pending_dump_comics", lambda db: [c for c in pending(db) if c.id in ids])
        dump_cache.invalidate("test: only this test's files")
        with session_scope() as db:
            listed = {i["comic"]["id"]: i for i in manage.get_dump(db=db, user=None)["items"]}
    dump_cache.invalidate("test: whole Dump again")
    return listed


def _groups(db, comics) -> dict[int, str]:
    rows = [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id)), c) for c in comics]
    return organizer.dump_group_keys(db, rows)


def test_one_series_is_one_group_whatever_the_file_names_say(libs, monkeypatch):  # noqa: F811
    """0.18: four volumes of one Epic Collection with other subtitles, years and scan groups in their
    names were four single cards: the group was the file name with the digits masked, so another subtitle or scan
    group made another group."""
    dump = libs / "Dump"
    names = ["Grouptest Epic Collection v02 - Lethal Thing (2022) (Digital-SD) (Scanner A).cbz",
             "Grouptest Epic Collection v05 - Other Thing (2022) (Digital) (Scanner B).cbz",
             "Grouptest Epic Collection v08 (2026) - Third Thing (digital) (Scanner C).cbz"]
    with session_scope() as db:
        comics = [import_file(db, make_cbz(dump / n)) for n in names]
        comics.append(import_file(db, make_cbz(dump / "sub folder" / "GROUPTEST EPIC COLLECTION v09 (2027).cbz")))
        for c in comics:
            organizer.propose(db, c)
        assert len({organizer.group_key(c) for c in comics}) == 4  # the old key: four single cards
        assert len(set(_groups(db, comics).values())) == 1
        ids = {c.id for c in comics}

    listed = _listed(ids, monkeypatch)
    assert len(listed) == 4 and len({i["group"] for i in listed.values()}) == 1


def test_a_file_analysed_later_joins_its_series(libs):  # noqa: F811
    """The series of a file is known only after its analysis (a ComicVine or AI match): the next list puts it
    into the group of its series, nothing stored from an earlier list keeps it out."""
    dump = libs / "Dump"
    with session_scope() as db:
        first = import_file(db, make_cbz(dump / "Latejoin Saga v01 (2020).cbz"))
        second = import_file(db, make_cbz(dump / "Latejoin Saga v02 (2021).cbz"))
        odd = import_file(db, make_cbz(dump / "scan_00417_final.cbz"))  # nothing in the name says which series
        for c in (first, second, odd):
            organizer.propose(db, c)
        before = _groups(db, [first, second, odd])
        assert before[first.id] == before[second.id] != before[odd.id]

        odd.series_name, odd.number = "Latejoin Saga", "3"  # what a ComicVine match finds (api/comics.py: propose)
        item = organizer.propose(db, odd)
        assert item.series == "Latejoin Saga"
        after = _groups(db, [first, second, odd])
        assert after[odd.id] == after[first.id] == after[second.id]


def test_an_edited_series_name_joins_the_group_in_the_answer(libs, monkeypatch):  # noqa: F811
    dump = libs / "Dump"
    with session_scope() as db:
        a = import_file(db, make_cbz(dump / "Editjoin Tales 001 (2019).cbz"))
        b = import_file(db, make_cbz(dump / "Editjoin Tales 002 (2019).cbz"))
        c = import_file(db, make_cbz(dump / "Something Else Entirely 003.cbz"))
        items = [organizer.propose(db, x) for x in (a, b, c)]
        item_id, ids = items[2].id, {a.id, b.id, c.id}
    assert len({i["group"] for i in _listed(ids, monkeypatch).values()}) == 2
    with session_scope() as db:  # PATCH /api/dump/items/{id}?alone=true
        answer = manage.edit_item(item_id, manage.ItemEdit(series="editjoin tales"), alone=True, db=db, user=None)
    listed = _listed(ids, monkeypatch)
    assert answer["group"] == listed[a.id]["group"] == listed[b.id]["group"] == listed[c.id]["group"]


def test_other_series_other_language_and_other_library_stay_apart(libs):  # noqa: F811
    dump = libs / "Dump"
    with session_scope() as db:
        epic = import_file(db, make_cbz(dump / "Apartcase Epic Collection v01 (2020).cbz"))
        modern = import_file(db, make_cbz(dump / "Apartcase Modern Era Epic Collection v01 (2021).cbz"))
        en = import_file(db, make_cbz(dump / "Langcase v01 (2020).cbz"))
        pl = import_file(db, make_cbz(dump / "Langcase v01 (2020) (PL).cbz"))
        unknown = import_file(db, make_cbz(dump / "Langcase v02 (2021).cbz"))
        other_lib = import_file(db, make_cbz(dump / "Langcase v03 (2022).cbz"))
        everyone = [epic, modern, en, pl, unknown, other_lib]
        for c in everyone:
            c.language = None
        en.language, pl.language, other_lib.language = "en", "pl", "en"
        items = {c.id: organizer.propose(db, c) for c in everyone}
        manga = db.scalar(select(Library).where(Library.kind == "manga"))
        if manga is None:
            manga = Library(name="Manga", path=str(libs / "Manga"), kind="manga", sort_order=1)
            db.add(manga)
            db.flush()
        organizer.update_item(db, items[other_lib.id], {"library_id": manga.id}, propagate=False)
        g = _groups(db, everyone)
        assert g[epic.id] != g[modern.id]  # different series on purpose
        assert g[en.id] != g[pl.id]  # one file = one language: the Polish copy is its own group
        # en and pl both known for this series: an unknown-language file cannot pick one, it stays apart from both
        assert g[unknown.id] not in (g[en.id], g[pl.id])
        assert g[other_lib.id] != g[en.id]  # another target library

        pl.language = "en"  # only one language known now: the unknown one joins it
        g = _groups(db, everyone)
        assert g[unknown.id] == g[en.id] == g[pl.id]
        for c in everyone:
            assert Path(c.path).exists() and c.library.is_dump  # grouping moves nothing


def _issues(db, dump: Path, specs) -> list:
    """Single issues in Dump: (file name, ComicInfo volume, year, number)."""
    out = []
    for name, volume, year, number in specs:
        comic = import_file(db, make_cbz(dump / name))
        comic.format, comic.volume, comic.year, comic.number, comic.language = "issue", volume, year, number, "en"
        comic.number_value = float(number) if number else None
        out.append(comic)
    for comic in out:
        organizer.propose(db, comic)
    return out


def test_two_runs_of_one_name_are_two_groups(libs, monkeypatch):  # noqa: F811
    """Two runs: "Rider 001 (2001)" and "Rider 001 (2019)" are separate frames, filed the way the
    accept files them (library.run_start_year, the latest run begun by a file's own year)."""
    dump = libs / "Dump"
    with session_scope() as db:
        old1, old2, new1, new2, year_only = _issues(db, dump, [
            ("Runsplit 001 (2001) (Scanner D).cbz", 2001, 2001, "1"),
            ("Runsplit 002 (2001) (Scanner D).cbz", 2001, 2001, "2"),
            ("Runsplit 001 (2019) (Scanner E).cbz", 2019, 2019, "1"),
            ("Runsplit 002 (2020) (Scanner E).cbz", 2019, 2020, "2"),  # the run began in 2019 (ComicInfo volume)
            ("Runsplit 006 (2002).cbz", None, 2002, "6"),  # only its own year: the 2001 run, begun by then
        ])
        no_year, = _issues(db, dump, [("Runsplit 0.5 (Wizard).cbz", None, None, "0.5")])
        g = _groups(db, [old1, old2, new1, new2, year_only, no_year])
        assert g[old1.id] == g[old2.id] == g[year_only.id]
        assert g[new1.id] == g[new2.id] != g[old1.id]
        assert g[no_year.id] not in (g[old1.id], g[new1.id])  # two runs: stays with the series as a whole
        ids = {c.id for c in (old1, old2, new1, new2, year_only, no_year)}
    listed = _listed(ids, monkeypatch)
    assert len({i["group"] for i in listed.values()}) == 3


def test_a_file_without_a_year_joins_the_only_run(libs):  # noqa: F811
    dump = libs / "Dump"
    with session_scope() as db:
        a, b = _issues(db, dump, [("Onerun 001 (2019).cbz", 2019, 2019, "1"), ("Onerun 002 (2020).cbz", 2019, 2020, "2")])
        loose, = _issues(db, dump, [("Onerun 0.5 (Wizard).cbz", None, None, "0.5")])
        g = _groups(db, [a, b, loose])
        assert g[a.id] == g[b.id] == g[loose.id]


def test_collected_editions_and_runs_in_the_library(libs):  # noqa: F811
    """TPBs of one name never split into runs (as on accept); an issue whose run is already in the library joins
    the run library._pick_run picks, another run's issue is its own group."""
    from app.services.library import assign_series

    dump = libs / "Dump"
    with session_scope() as db:
        tpbs = [import_file(db, make_cbz(dump / f"Tpbonly Classic v0{n} ({y}).cbz")) for n, y in ((1, 2012), (2, 2015))]
        for comic, year in zip(tpbs, (2012, 2015)):
            comic.format, comic.volume, comic.year, comic.language = "tpb", year, year, "en"
        for comic in tpbs:
            organizer.propose(db, comic)
        g = _groups(db, tpbs)
        assert g[tpbs[0].id] == g[tpbs[1].id]

        comics_lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        in_lib = import_file(db, make_cbz(Path(comics_lib.path) / "Runlib" / "Runlib 005 (1990).cbz"))
        in_lib.format, in_lib.volume, in_lib.year, in_lib.language = "issue", 1990, 1990, "en"
        assign_series(db, in_lib, comics_lib)
        db.flush()
        joins, other = _issues(db, dump, [("Runlib 006 (1991).cbz", None, 1991, "6"),
                                          ("Runlib 001 (2015).cbz", 2015, 2015, "1")])
        g = _groups(db, [joins, other])
        assert g[joins.id].endswith(f"|run{in_lib.series_id}") and g[other.id] != g[joins.id]
