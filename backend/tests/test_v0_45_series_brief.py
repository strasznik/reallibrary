"""0.45: series shown to be picked or merged carry "Name (start year) · #id · N comics", the main
author(s) (the 1-2 most frequent writers, else artists) and marks, from stored data in a fixed number of queries."""

import json

from sqlalchemy import event, select

from app.db import get_engine, session_scope
from app.models import Comic, Library, OrganizeItem, Series
from app.services import ai_frames, organizer, series_brief
from app.services.library import main_authors
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.query_threads import foreground


def _series(db, libs, name: str, n_series: int, writers=("Mark Fennimore",)):  # noqa: F811
    lib = db.scalar(select(Library).where(Library.name == "Comics"))
    made = []
    for k in range(n_series):
        s = Series(library_id=lib.id, key=f"{name.lower()}@{2000 + k}" if k else name.lower(), name=name, year=2000 + k)
        db.add(s)
        db.flush()
        for n in (1, 2):
            c = import_file(db, make_cbz(libs / "Comics" / name / f"{name} {k} v{n:02d}.cbz"))
            c.format, c.series_id, c.number, c.number_value = "tpb", s.id, str(n), float(n)
            c.creators_json = json.dumps({"writer": list(writers) if n == 1 else [writers[0]], "artist": ["Silvio Larrabee"]})
        made.append(s)
    db.flush()
    from app.services.library import cleanup_empty_series

    cleanup_empty_series(db)
    db.flush()
    return made


def test_main_authors_writers_first_then_artists():
    texts = [json.dumps({"writer": ["Mark Fennimore"]}), json.dumps({"writer": ["mark  fennimore", "Kieran Galloway"]}),
             json.dumps({"writer": ["Bruno Michael Banfield"], "artist": ["X"]}), None, "not json"]
    main, every = main_authors(texts)
    assert main == ["Mark Fennimore", "Bruno Michael Banfield"] and every == ["Mark Fennimore", "Bruno Michael Banfield", "Kieran Galloway"]
    assert main_authors([json.dumps({"penciller": ["Silvio Larrabee"], "cover": ["Z"]})]) == (["Silvio Larrabee"], ["Silvio Larrabee"])
    assert main_authors([json.dumps({"author": ["Odilia K. Le Vorn"]})])[0] == ["Odilia K. Le Vorn"]  # books
    assert main_authors([]) == ([], [])


def _count_queries(work) -> int:
    seen = []

    def count(conn, cursor, statement, *args):
        if foreground():
            seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", count)
    try:
        work()
    finally:
        event.remove(engine, "before_cursor_execute", count)
    return len([s for s in seen if s.lstrip().upper().startswith("SELECT")])


def test_merge_targets_carry_ids_counts_and_authors_in_a_fixed_number_of_queries(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        few = _series(db, libs, "Briefew", 2, writers=("Mark Fennimore", "Kieran Galloway"))
        many = _series(db, libs, "Briefmany", 12)
        few_id, many_id = few[0].id, many[0].id
        db.get(Series, few[1].id).cv_volume_id, db.get(Series, few[1].id).year_locked = 4321, True
        db.get(Series, few[1].id).year_locked_by = "rule"
    admin = _client(app, "brief-admin", admin=True)
    try:
        rows = admin.get(f"/api/series/{few_id}/merge-targets?self=1", headers=H).json()
        assert [r["id"] for r in rows] == [few_id, few[1].id]
        other = rows[1]
        assert other["comics"] == 2 and other["year"] == 2001 and other["cv_volume_id"] == 4321
        assert other["year_locked"] and other["year_locked_by"] == "rule" and not other["name_locked"]
        assert other["authors"] == ["Mark Fennimore", "Kieran Galloway"]
        assert other["authors_all"] == ["Mark Fennimore", "Kieran Galloway"]
        n_few = _count_queries(lambda: admin.get(f"/api/series/{few_id}/merge-targets?self=1", headers=H))
        n_many = _count_queries(lambda: admin.get(f"/api/series/{many_id}/merge-targets?self=1", headers=H))
        assert len(admin.get(f"/api/series/{many_id}/merge-targets?self=1", headers=H).json()) == 12
        assert n_many == n_few  # no query per listed series
        detail = admin.get(f"/api/series/{few_id}", headers=H).json()
        assert detail["brief"]["id"] == few_id and detail["brief"]["comics"] == 2
        assert detail["brief"]["authors"] == ["Mark Fennimore", "Kieran Galloway"]
        with session_scope() as db:
            comic_id = db.scalar(select(Comic.id).where(Comic.series_id == few_id))
        comic = admin.get(f"/api/comics/{comic_id}", headers=H).json()
        assert comic["series_brief"]["id"] == few_id and comic["series_brief"]["comics"] == 2
        assert comic["series_brief"]["authors"][0] == "Mark Fennimore"
    finally:
        admin.__exit__(None, None, None)


def test_briefs_fall_back_to_artists_and_attach_keeps_fields(libs):  # noqa: F811
    with session_scope() as db:
        made = _series(db, libs, "Briefart", 1)
        for c in db.scalars(select(Comic).where(Comic.series_id == made[0].id)):
            c.creators_json = json.dumps({"penciller": ["Silvio Larrabee"]})
        db.flush()
        cached = {"id": made[0].id, "name": "Shown name", "count": 9, "joins": True}
        entries = [cached, None]
        series_brief.attach(db, entries)
        assert entries[0]["authors"] == ["Silvio Larrabee"] and entries[0]["name"] == "Shown name"
        assert entries[0]["count"] == 9 and entries[0]["comics"] == 2 and entries[0]["joins"]
        assert "authors" not in cached  # a cached dict is never changed
        payload = {"runs": [{"name": "Briefart", "join": {"id": made[0].id, "name": "Briefart", "year": 2000},
                             "claimed": None}]}
        answers = [{"payload": payload}]
        ai_frames._run_series_briefs(db, answers)
        assert answers[0]["payload"]["runs"][0]["join"]["comics"] == 2


def test_dump_line_and_run_split_preview_name_their_series(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client
    from tests.test_v0_44_runs import FRAME_TPBS, _dump_tpbs

    with session_scope() as db:
        made = _series(db, libs, "Briefdump", 1)
        tpbs = _dump_tpbs(db, libs, "Briefdump", [("v03 - Third (2001)", "3", 2001)])
        target_id = made[0].id
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        mixed = Series(library_id=lib.id, key="briefmix", name="Briefmix", year=2002)
        db.add(mixed)
        db.flush()
        for t, n, y in FRAME_TPBS[:4]:
            c = import_file(db, make_cbz(libs / "Comics" / "Briefmix" / f"Briefmix {t}.cbz"))
            c.format, c.series_id, c.number, c.number_value, c.year, c.title = "tpb", mixed.id, n, float(n), y, t
            c.creators_json = json.dumps({"writer": ["Craig Kettle"]})
        db.flush()
        from app.services.library import cleanup_empty_series

        cleanup_empty_series(db)
        mixed_id = mixed.id
        assert db.scalar(select(OrganizeItem.id).where(OrganizeItem.comic_id == tpbs[0].id))
    admin = _client(app, "brief-dump-admin", admin=True)
    try:
        items = admin.get("/api/dump", headers=H).json()["items"]
        mine = next(i for i in items if i["comic"]["id"] == tpbs[0].id)
        assert mine["existing_series"]["id"] == target_id
        assert mine["existing_series"]["comics"] == 2 and mine["existing_series"]["authors"] == ["Mark Fennimore"]
        preview = admin.get(f"/api/series/{mixed_id}/run-split", headers=H).json()
        assert preview["mixed"]
        stays = next(g for g in preview["groups"] if g["stays"])
        assert stays["target"]["id"] == mixed_id and stays["target"]["comics"] == 4
        assert all(g["authors"] == ["Craig Kettle"] for g in preview["groups"])
        assert all(g["target"] is None for g in preview["groups"] if not g["stays"])  # a new series
    finally:
        admin.__exit__(None, None, None)
