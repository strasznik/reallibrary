"""0.45: "Merge into..." takes several source series at once (``POST /api/series/merge``): one merge row,
one transaction and one undo per source; a source that cannot be merged is reported, the others go on."""

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series, SeriesMerge
from app.services.library import cleanup_empty_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _four_runs(db, libs, name: str) -> dict[int, Series]:  # noqa: F811
    """A run of TPBs split into ``key@2008`` .. ``key@2011`` (the 0.44 shape, made-up name)."""
    lib = db.scalar(select(Library).where(Library.name == "Comics"))
    key = name.lower()
    out = {}
    for year, numbers, locked in ((2008, (1, 5), True), (2009, (2,), True), (2010, (3,), True), (2011, (4, 6, 7), False)):
        s = Series(library_id=lib.id, key=f"{key}@{year}", name=name, year=year, year_locked=locked,
                   year_locked_by="rule" if locked else None)
        db.add(s)
        db.flush()
        for n in numbers:
            c = import_file(db, make_cbz(libs / "Comics" / name / f"{name} v{n:02d} ({year}).cbz"))
            c.format, c.series_id, c.series_name, c.number, c.number_value, c.year = "tpb", s.id, name, str(n), float(n), year
        out[year] = s
    db.flush()
    cleanup_empty_series(db)  # the series the scan made for the files
    db.flush()
    return out


def test_merge_several_series_at_once_with_one_undo_each(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.main import app
    from tests.test_delete_tag import H, _client

    queued: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: queued.append(sorted(ids)))
    with session_scope() as db:
        runs = _four_runs(db, libs, "Mergemany")
        ids = {y: s.id for y, s in runs.items()}
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        stray = Series(library_id=dump.id, key="mergemany", name="Mergemany")
        db.add(stray)
        db.flush()
        import_file(db, make_cbz(libs / "Dump" / "Mergemany stray.cbz")).series_id = stray.id
        db.flush()
        stray_id = stray.id
    admin = _client(app, "merge-many-admin", admin=True)
    guest = _client(app, "merge-many-guest", admin=False)
    try:
        body = {"target_id": ids[2008], "source_ids": [ids[2009], ids[2010], ids[2011], stray_id, ids[2008]]}
        assert guest.post("/api/series/merge", json=body, headers=H).status_code == 403
        assert admin.post("/api/series/merge", json={"target_id": ids[2008], "source_ids": [ids[2008]]},
                          headers=H).status_code == 400
        assert admin.post("/api/series/merge", json={"target_id": 999999, "source_ids": [ids[2009]]},
                          headers=H).status_code == 404
        listed = admin.get(f"/api/series/{ids[2009]}/merge-targets?self=1", headers=H).json()
        assert listed[0]["id"] == ids[2009] and listed[0]["self"] and listed[0]["same_name"]
        assert {r["id"] for r in listed} == set(ids.values())
        res = admin.post("/api/series/merge", json=body, headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert [m["source_id"] for m in out["merges"]] == [ids[2009], ids[2010], ids[2011]]
        assert [m["moved"] for m in out["merges"]] == [1, 1, 3] and out["moved"] == 5
        assert [f["source_id"] for f in out["failed"]] == [stray_id]  # another library: reported, not merged
        assert "different libraries" in out["failed"][0]["error"]
        assert sorted(sum(queued, [])) == sorted(queued[-1])
        with session_scope() as db:
            assert len(list(db.scalars(select(Comic).where(Comic.series_id == ids[2008])))) == 7
            assert all(db.get(Series, ids[y]) is None for y in (2009, 2010, 2011))
            assert db.get(Series, stray_id) is not None
            assert len(list(db.scalars(select(SeriesMerge).where(SeriesMerge.target_id == ids[2008])))) == 3
        # each source has its own undo: take back only the 2010 one
        undo = admin.post(f"/api/series-merges/{out['merges'][1]['merge_id']}/undo", headers=H)
        assert undo.status_code == 200, undo.text
        with session_scope() as db:
            assert db.get(Series, ids[2010]) is not None and db.get(Series, ids[2009]) is None
            assert len(list(db.scalars(select(Comic).where(Comic.series_id == ids[2008])))) == 6
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
