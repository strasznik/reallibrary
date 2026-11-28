"""0.46: the series page's coverage carries per-number markers (single issue / TPB / omnibus with the files),
per edition "overlaps with" / "fully contained in", and the series stats (numbers owned more than once, editions
fully contained in another); from the loaded rows only (no query per edition, no file read). Made-up names only."""

import json

from sqlalchemy import select

from app import iostats
from app.db import session_scope
from app.models import Library, Series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_45_series_brief import _count_queries


def _make(db, libs, name: str, editions: int) -> int:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.name == "Comics"))
    s = Series(library_id=lib.id, key=name.lower(), name=name, year=2012)
    db.add(s)
    db.flush()

    def add(file: str, fmt: str, number: str, collected=None, language="en"):
        c = import_file(db, make_cbz(libs / "Comics" / name / file))
        c.format, c.series_id, c.number, c.number_value = fmt, s.id, number, float(number)
        c.language = language
        c.collected_json = json.dumps(collected or [])
        c.collected_status = "found" if collected else "na"

    def r(a, b):
        return {"title": name, "start": str(a), "end": str(b), "label": f"{name} #{a}-{b}"}

    add(f"{name} 001.cbz", "issue", "1")
    add(f"{name} 001 (Polish).cbz", "issue", "1", language="pl")
    add(f"{name} Omnibus v01.cbz", "omnibus", "1", [r(1, 6 * editions)])
    for k in range(editions):
        add(f"{name} v{k + 1:02d}.cbz", "tpb", str(k + 1), [r(6 * k + 1, 6 * k + 6)])
    db.flush()
    return s.id


def test_series_page_coverage_shape_and_a_fixed_number_of_queries(libs, monkeypatch):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        few = _make(db, libs, "Covfew", 2)
        many = _make(db, libs, "Covmany", 8)
    opened = []
    monkeypatch.setattr(iostats, "record", lambda *a, **k: opened.append(a))  # every library-disk access
    admin = _client(app, "cov-admin", admin=True)
    try:
        cov = admin.get(f"/api/series/{few}", headers=H).json()["coverage"]
        one = cov["numbers"][0]
        assert one["n"] == "1" and one["marks"] == {"issue": 2, "tpb": 1, "omnibus": 1} and one["repeat"] is True
        assert {(f["kind"], f["language"]) for f in one["files"]} == {
            ("issue", "en"), ("issue", "pl"), ("tpb", "en"), ("omnibus", "en")}
        assert {f["label"] for f in one["files"]} >= {"Covfew 001.cbz", "TPB Vol. 1", "Omnibus Vol. 1"}
        assert cov["stats"]["repeated"] == 12 and cov["stats"]["contained"] == 2
        assert "also_in" not in cov
        ed = {e["format"] + (e["number"] or ""): e for e in cov["editions"]}
        omni_id = ed["omnibus1"]["comic_id"]
        assert ed["tpb1"]["contained_in"] == [omni_id] and ed["tpb1"]["overlap"] == ["1"]  # the en issue only
        assert ed["tpb1"]["overlaps"][0] == {"comic_id": omni_id, "label": "Omnibus Vol. 1", "ranges": ["1-6"],
                                             "count": 6, "full": True, "same": False}
        assert [o["ranges"] for o in ed["omnibus1"]["overlaps"]] == [["1-6"], ["7-12"]]
        # the issue card's "also in" names the editions of its own language only
        comics = {c["file_name"]: c for c in admin.get(f"/api/series/{few}", headers=H).json()["comics"]}
        assert sorted(comics["Covfew 001.cbz"]["also_in"]) == ["Omnibus Vol. 1", "TPB Vol. 1"]
        assert comics["Covfew 001 (Polish).cbz"]["also_in"] == []
        n_few = _count_queries(lambda: admin.get(f"/api/series/{few}", headers=H))
        n_many = _count_queries(lambda: admin.get(f"/api/series/{many}", headers=H))
        assert n_many == n_few  # no query per edition or per number
        assert opened == []     # the library disk is not touched
    finally:
        admin.__exit__(None, None, None)
