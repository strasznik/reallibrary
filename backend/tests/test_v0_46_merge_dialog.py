"""0.46: the Merge dialog finds series by a writer or artist of their comics (a series
"X (2023)" may need a merge with "X by <Writer>", which has another key, so it is not among the runs of
the name), in a fixed number of queries; the dialog says what it is
(``kind`` "merge" pins, "join" does not), and the undo of a merge leaves no pin when only a join stays active."""

import json

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, Series, SeriesMerge
from app.services import series_merge
from app.services.library import cleanup_empty_series
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_45_merge import _four_runs
from tests.test_v0_45_series_brief import _count_queries


def _tin_rider(db, libs):  # noqa: F811
    lib = db.scalar(select(Library).where(Library.name == "Comics"))
    made = {}
    for key, name, year, files, writer in (
            ("bravetinrider@2023", "Brave Tin Rider", 2023, ("Brave Tin Rider (2023) 001",), "Gary Doughan"),
            ("bravetinriderbygarydoughan", "Brave Tin Rider by Gary Doughan", 2023,
             ("Brave Tin Rider by Gary Doughan v01", "Brave Tin Rider by Gary Doughan v02"), "Gary Doughan"),
            ("tinriderother", "Tin Rider Other", 2010, ("Tin Rider Other 001",), "Mark Fennimore")):
        s = Series(library_id=lib.id, key=key, name=name, year=year)
        db.add(s)
        db.flush()
        for f in files:
            c = import_file(db, make_cbz(libs / "Comics" / name / f"{f}.cbz"))
            c.series_id, c.series_name = s.id, name
            c.creators_json = json.dumps({"writer": [writer], "artist": ["Juan Fregoli"], "editor": ["Doughan Editor"]})
        made[key] = s
    db.flush()
    cleanup_empty_series(db)
    db.flush()
    return {k: s.id for k, s in made.items()}


def test_search_by_author_finds_the_series_of_another_name(libs):  # noqa: F811
    from app.main import app
    from tests.test_delete_tag import H, _client

    with session_scope() as db:
        ids = _tin_rider(db, libs)
    current, by_writer, other = ids["bravetinrider@2023"], ids["bravetinriderbygarydoughan"], ids["tinriderother"]
    admin = _client(app, "merge-author-admin", admin=True)
    try:
        def search(q):
            res = admin.get(f"/api/series/{current}/merge-targets?self=1&q={q}", headers=H)
            assert res.status_code == 200, res.text
            return res.json()

        plain = search("")
        assert [r["id"] for r in plain] == [current]  # the other series has another key: not a run of this name
        rows = search("Doughan")
        assert [r["id"] for r in rows][0] == current
        hit = next(r for r in rows if r["id"] == by_writer)
        assert not hit["same_name"] and hit["comics"] == 2 and hit["authors"] == ["Gary Doughan"]
        assert other not in [r["id"] for r in rows]
        # the name finds it too ("by Gary Doughan" is in it), but listed once
        assert [r["id"] for r in rows].count(by_writer) == 1
        # an author only: a prefix of the name's words, any case and diacritics, the artist too
        assert by_writer in [r["id"] for r in search("gary dou")]
        assert {by_writer, other} <= {r["id"] for r in search("Frególi")}
        assert next(r for r in search("fregoli") if r["id"] == other)["author"] == "Juan Fregoli"
        # roles the brief does not show (an editor) and partial words inside a name do not count
        assert other not in [r["id"] for r in search("Editor")]
        assert search("rigeri") == plain
        # a fixed number of queries, whatever the number of hits
        n_one = _count_queries(lambda: search("Fennimore"))
        n_two = _count_queries(lambda: search("Fregoli"))
        assert n_one == n_two
    finally:
        admin.__exit__(None, None, None)


def test_merge_and_join_both_pin_and_kind_names_what_it_was(libs, monkeypatch):  # noqa: F811
    """A merge and a join both pin the target; ``kind`` only records which it was (JOIN)."""
    from app import jobs
    from app.main import app
    from tests.test_delete_tag import H, _client

    monkeypatch.setattr(jobs, "queue_comicinfo", lambda ids, **kw: None)
    admin = _client(app, "merge-kind-admin", admin=True)

    def joins(target_id):
        with session_scope() as db:
            return [bool(json.loads(m.source_json).get(series_merge.JOIN))
                    for m in db.scalars(select(SeriesMerge).where(SeriesMerge.target_id == target_id))]

    try:
        for name, kind, joined in (("Kindmerge", "merge", False), ("Kindjoin", "join", True)):
            with session_scope() as db:
                runs = _four_runs(db, libs, name)
                ids = {y: s.id for y, s in runs.items()}
            body = {"target_id": ids[2008], "source_ids": [ids[2009], ids[2010]], "kind": kind}
            assert admin.post("/api/series/merge", json=body, headers=H).status_code == 200
            with session_scope() as db:
                assert db.get(Series, ids[2008]).name_locked_by == "merge", kind
            assert joins(ids[2008]) == [joined, joined]
        assert admin.post("/api/series/merge", json={**body, "kind": "bogus"}, headers=H).status_code == 400
        with session_scope() as db:
            runs = _four_runs(db, libs, "Kindwrong")
            ids = {y: s.id for y, s in runs.items()}
        # "join" with another target than the one Join runs offers: recorded as a merge
        body = {"target_id": ids[2011], "source_ids": [ids[2009]], "kind": "join"}
        assert admin.post("/api/series/merge", json=body, headers=H).status_code == 200
        assert joins(ids[2011]) == [False]
    finally:
        admin.__exit__(None, None, None)


def test_undo_unpins_only_when_no_other_merge_or_join_into_the_target_remains(libs):  # noqa: F811
    with session_scope() as db:
        runs = _four_runs(db, libs, "Undojoin")
        target_id = runs[2008].id
        join = series_merge.merge_many(db, runs[2008], [runs[2009].id], kind="join")
        assert db.get(Series, target_id).name_locked_by == "merge"
        lib = db.get(Series, target_id).library_id
        other = Series(library_id=lib, key="undojoinother", name="Undojoin other")
        db.add(other)
        db.flush()
        c = import_file(db, make_cbz(libs / "Comics" / "Undojoin other" / "Undojoin other 001.cbz"))
        c.series_id = other.id
        db.commit()
        merged = series_merge.merge_many(db, db.get(Series, target_id), [other.id], kind="merge")
        series_merge.undo(db, merged["merges"][0]["merge_id"])
        db.commit()
        assert db.get(Series, target_id).name_locked_by == "merge"  # the join is still active
        series_merge.undo(db, join["merges"][0]["merge_id"])
        db.commit()
        target = db.get(Series, target_id)
        assert not target.name_locked and target.name_locked_by is None
        assert db.scalar(select(Comic.series_id).where(Comic.id == c.id)) != target_id
