"""Tidy-up: folders left empty, leftovers of interrupted rewrites, names from files and
ComicVine, e-book names, and moving files into the folder template's place."""

from pathlib import Path

from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, Series
from app.services.books import fix_mojibake, parse_book_name
from app.services.comicinfo_writer import clean_stale_temps, stale_temps
from app.services.filename_parser import clean_cv_series, parse_filename
from app.services.folders import prune_empty
from app.services.library import assign_series, save_sidecar
from app.services.reorganize import apply, plan
from app.services.sidecar import sidecar_path
from app.services.trash import move_to_trash
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def test_prune_empty_stops_at_content_and_root(tmp_path):
    root = tmp_path / "lib"
    (root / "Pub" / "Series").mkdir(parents=True)
    (root / "Pub" / "Series" / ".DS_Store").write_bytes(b"x")
    (root / "Pub" / "Other").mkdir()
    (root / "Pub" / "Other" / "keep.cbz").write_bytes(b"PK")
    prune_empty(root / "Pub" / "Series", root)
    assert not (root / "Pub" / "Series").exists() and (root / "Pub").exists()  # Pub still holds Other
    prune_empty(root / "Pub" / "Other", root)
    assert (root / "Pub" / "Other" / "keep.cbz").exists() and root.exists()


def test_trashing_the_last_file_removes_its_series_folder(libs):  # noqa: F811
    folder = libs / "Comics" / "Lonely Pub" / "Lonely Series"
    with session_scope() as db:
        c = import_file(db, make_cbz(folder / "Lonely Series 001.cbz"))
        move_to_trash(db, c)
    assert not folder.exists() and not (libs / "Comics" / "Lonely Pub").exists()


def test_names_from_files_and_comicvine():
    assert parse_filename("Ghost Riders - Heaven_s on Fire (2014).cbz").series == "Ghost Riders - Heaven's on Fire"
    assert parse_filename("Batman_ Year One (1987).cbz").series == "Batman: Year One"
    assert parse_filename("The_Walking_Dead_001.cbz").series == "The Walking Dead"
    assert clean_cv_series("Night Courier:The Long Road") == "Night Courier: The Long Road"
    assert clean_cv_series("Ghost Rider: Return Of Vengeance (2020)") == "Ghost Rider: Return Of Vengeance"
    assert clean_cv_series("Absolute Power Omnibus") == "Absolute Power"


def test_book_names():
    assert parse_book_name("The quiet art of Kowalczewski -- Kowalczewski, Wacław, 1931-2007 -- 1998 -- "
                           "abcdefabcdefabcdefabcdefabcdefab -- Anna’s Archive") == (
        "Wacław Kowalczewski", "The quiet art of Kowalczewski", 1998)
    assert parse_book_name("Janek Bernacki _ portret prawdziwy -- Zaremba, Marian (1958- ) -- 2005 -- W -- "
                           "0123456789abcdef0123456789abcdef -- Anna’s Archive") == (
        "Marian Zaremba", "Janek Bernacki: portret prawdziwy", 2005)
    assert parse_book_name("Alicja [KSIĄŻKA]")[1] == "Alicja"
    assert fix_mojibake("WacĹ‚aw WojciĹ„ski") == "Wacław Wojciński"
    assert fix_mojibake("Wacław") == "Wacław"
    # 0.29: "Author - Series NN - Title": the series and its number are read apart (parse_book_filename)
    assert parse_book_name("Ćwiklewski Adam - Mglista przystań 02 - Taki chłód cichy") == (
        "Adam Ćwiklewski", "Taki chłód cichy", None)  # surname first: given name first (0.29)


def test_a_restart_cleans_what_an_interrupted_rewrite_left(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Rewrite" / "Rewrite Saga 001.cbz"))
        db.commit()
        tmp, work, conv = stale_temps(c)
        tmp.write_bytes(b"half a copy")
        work.mkdir()
        (work / "001.jpg").write_bytes(b"x")
        assert clean_stale_temps(db, [c.id]) == 2
        assert not tmp.exists() and not work.exists() and Path(c.path).exists()
        tmp.write_bytes(b"half a copy again")
        db.add(Job(type="write_comicinfo", status="running", params_json=f'{{"comic_ids": [{c.id}]}}'))
        db.commit()
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 1)
    jobs._recover()
    assert not tmp.exists()


def test_tidy_up_moves_files_into_the_template_folder(libs):  # noqa: F811
    with session_scope() as db:
        c = import_file(db, make_cbz(libs / "Comics" / "Unknown Publisher" / "Tidy Saga" / "Tidy Saga 001.cbz"))
        c.publisher_name = "Tidy Comics"
        assign_series(db, c, c.library)
        db.flush()
        save_sidecar(db, c)
        db.commit()
        cid, old = c.id, Path(c.path)
        items = [i for i in plan(db) if i["comic_id"] == cid]
        assert items and items[0]["to"] == "Tidy Comics/Tidy Saga/Tidy Saga 001.cbz"
        out = apply(db)
        assert out["moved"] >= 1 and out["failed"] == 0
        c = db.get(Comic, cid)
        assert Path(c.path) == libs / "Comics" / "Tidy Comics" / "Tidy Saga" / "Tidy Saga 001.cbz" and Path(c.path).exists()
        assert sidecar_path(Path(c.path)).exists() and not old.exists()
        assert not (libs / "Comics" / "Unknown Publisher" / "Tidy Saga").exists()
        assert not [i for i in plan(db) if i["comic_id"] == cid]  # nothing left to do for it


def test_tidy_up_keeps_a_series_in_one_folder(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, make_cbz(libs / "Comics" / "Pub A" / "Mixed Saga" / "Mixed Saga 001.cbz"))
        b = import_file(db, make_cbz(libs / "Comics" / "Pub B" / "Mixed Saga" / "Mixed Saga 002.cbz"))
        a.publisher_name, b.publisher_name = "Pub A", "Pub B"
        assign_series(db, a, a.library)
        assign_series(db, b, b.library)
        db.flush()
        assert a.series_id == b.series_id
        db.commit()
        targets = {i["comic_id"]: i["to"].split("/")[0] for i in plan(db) if i["comic_id"] in (a.id, b.id)}
        s = db.get(Series, a.series_id)
        expected = s.publisher.name
        assert all(t == expected for t in targets.values())  # both go to the series' publisher folder
