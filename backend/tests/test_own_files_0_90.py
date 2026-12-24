"""0.90 fixes of the own notes and files ("Moje", services/own_files.py): a series' notes follow a
merge (and its undo) and an emptied series, deleted entities orphan their places, a trashed own file comes back to
where its entity's files are now, notes of renamed lessons stay visible, refused uploads leave no folders, and a note
the editor cannot read whole opens read only."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, Library, OwnPlace, Series, VideoCourse
from app.services import own_files
from app.services.library import cleanup_empty_series
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_29 import _series_with
from tests.test_videos import _admin

# the Polish install language: the folder names these tests check ("Moje", "Notatka.md", ...)
pytestmark = pytest.mark.usefixtures("polish_install")


def _note(client, kind, eid, text, base, **params):
    return client.put(f"/api/own/{kind}/{eid}/note", params=params, json={"text": text, "base": base}, headers=H)


def _place(db, kind, eid):
    return db.scalar(select(OwnPlace).where(OwnPlace.kind == kind, OwnPlace.entity_id == eid))


# --- a series' notes follow merges, undo and emptied series ------------------------------------------------

def test_merge_hands_the_notes_to_the_target_and_undo_gives_them_back(libs):  # noqa: F811
    a_id, _a_ids, a_folder = _series_with(libs, "Ztest Own Merge Alpha", numbers=(1,))
    b_id, _b_ids, _b_folder = _series_with(libs, "Ztest Own Merge Beta", numbers=(2,))  # no number twice after the merge
    admin = _admin()
    assert _note(admin, "series", a_id, "alpha note", "").status_code == 200
    res = admin.post(f"/api/series/{a_id}/merge", json={"target_id": b_id}, headers=H)
    assert res.status_code == 200, res.text
    assert admin.get(f"/api/own/series/{b_id}").json()["text"] == "alpha note"
    with session_scope() as db:
        assert db.get(Series, a_id) is None
        assert _place(db, "series", b_id).path == str(a_folder / "Moje")
    assert admin.post(f"/api/series-merges/{res.json()['merge_id']}/undo", headers=H).status_code == 200
    assert admin.get(f"/api/own/series/{a_id}").json()["text"] == "alpha note"
    assert admin.get(f"/api/own/series/{b_id}").json()["text"] == ""


def test_merge_of_two_series_with_notes_joins_both_texts(libs):  # noqa: F811
    a_id, _a, a_folder = _series_with(libs, "Ztest Own Join Alpha", numbers=(1,))
    b_id, _b, _b_folder = _series_with(libs, "Ztest Own Join Beta", numbers=(2,))  # no number twice after the merge
    admin = _admin()
    assert _note(admin, "series", a_id, "alpha text", "").status_code == 200
    assert _note(admin, "series", b_id, "beta text", "").status_code == 200
    up = admin.put(f"/api/own/series/{a_id}/upload", params={"name": "a.pdf"}, content=b"%PDF a", headers=H)
    assert up.status_code == 200
    assert admin.post(f"/api/series/{a_id}/merge", json={"target_id": b_id}, headers=H).status_code == 200
    got = admin.get(f"/api/own/series/{b_id}").json()
    assert "alpha text" in got["text"] and "beta text" in got["text"]
    assert [f["name"] for f in got["files"]] == ["a.pdf"]
    assert not (a_folder / "Moje" / "Notatka.md").exists()
    with session_scope() as db:
        row = _place(db, "series", b_id)
        assert row.pending_json is None
        assert db.scalar(select(OwnPlace).where(OwnPlace.entity_id == a_id, OwnPlace.kind == "series")) is None


def test_pending_join_waits_for_the_next_write_when_the_files_are_busy(libs):  # noqa: F811
    a_id, _a, _fa = _series_with(libs, "Ztest Own Pending Alpha", numbers=(1,))
    b_id, _b, _fb = _series_with(libs, "Ztest Own Pending Beta", numbers=(1,))
    admin = _admin()
    _note(admin, "series", a_id, "first", "")
    _note(admin, "series", b_id, "second", "")
    with session_scope() as db:  # a merge done by a job (database only): the join waits in pending_json
        assert own_files.rehome(db, "series", a_id, b_id) == "joined"
        db.commit()
        assert own_files.pending_of(_place(db, "series", b_id))
    got = admin.get(f"/api/own/series/{b_id}").json()
    assert got["text"] == "second"
    # the next write joins it: the browser's base no longer matches, so it gets the joined text to decide
    res = _note(admin, "series", b_id, "second edited", got["version"])
    assert res.status_code == 409 and "first" in res.json()["text"] and "second" in res.json()["text"]


def test_an_emptied_series_hands_its_notes_to_where_its_comics_went(libs):  # noqa: F811
    a_id, ids, folder = _series_with(libs, "Ztest Own Renamed", numbers=(1, 2))
    admin = _admin()
    assert _note(admin, "series", a_id, "renamed note", "").status_code == 200
    with session_scope() as db:  # a ComicVine rename: every comic to a new series, the old one cleaned up
        lib_id = db.get(Series, a_id).library_id
        new = Series(library_id=lib_id, key="ztest own renamed cv", name="Ztest Own Renamed CV")
        db.add(new)
        db.flush()
        for cid in ids:
            db.get(Comic, cid).series_id = new.id
        db.flush()
        cleanup_empty_series(db)
        db.commit()
        new_id = new.id
        assert db.get(Series, a_id) is None
    assert admin.get(f"/api/own/series/{new_id}").json()["text"] == "renamed note"
    assert (folder / "Moje" / "Notatka.md").is_file()


def test_an_emptied_series_found_by_its_folder_in_another_session(libs):  # noqa: F811
    a_id, ids, _folder = _series_with(libs, "Ztest Own Folderfind", numbers=(1,))
    admin = _admin()
    _note(admin, "series", a_id, "found by folder", "")
    with session_scope() as db:
        lib_id = db.get(Series, a_id).library_id
        new = Series(library_id=lib_id, key="ztest own folderfind 2", name="Ztest Own Folderfind 2")
        db.add(new)
        db.flush()
        db.get(Comic, ids[0]).series_id = new.id
        db.commit()
        new_id = new.id
    with session_scope() as db:  # another session: nothing recorded where they went, the folder tells
        cleanup_empty_series(db)
        db.commit()
    assert admin.get(f"/api/own/series/{new_id}").json()["text"] == "found by folder"


def test_deleted_entities_orphan_their_places_and_a_reused_id_finds_nothing(libs):  # noqa: F811
    s_id, ids, folder = _series_with(libs, "Ztest Own Orphan", numbers=(1, 2))
    admin = _admin()
    assert _note(admin, "comic", ids[1], "issue note", "").status_code == 200
    with session_scope() as db:
        db.delete(db.get(Comic, ids[1]))
        db.commit()
        assert _place(db, "comic", ids[1]) is None
        orphans = list(db.scalars(select(OwnPlace).where(OwnPlace.kind == "orphan-comic")))
        assert any(Path(o.path).name.endswith("002 (2020)") for o in orphans)
        assert all(o.entity_id < 0 for o in orphans)
    # a series emptied with nowhere known to go: orphaned too, its files untouched
    _note(admin, "series", s_id, "series note", "")
    with session_scope() as db:
        db.delete(db.get(Comic, ids[0]))
        db.flush()
        cleanup_empty_series(db)
        db.commit()
        assert _place(db, "series", s_id) is None
        assert db.scalar(select(OwnPlace).where(OwnPlace.kind == "orphan-series",
                                                OwnPlace.path == str(folder / "Moje")))
    assert (folder / "Moje" / "Notatka.md").read_text(encoding="utf-8") == "series note"


# --- a trashed own file comes back to where its entity's files are now ---------------------------------------

def test_restore_after_a_settle_goes_to_the_current_place(libs):  # noqa: F811
    _s, ids, folder = _series_with(libs, "Ztest Own Restore", numbers=(1,))
    admin = _admin()
    assert admin.put(f"/api/own/comic/{ids[0]}/upload", params={"name": "a.pdf"}, content=b"%PDF a",
                     headers=H).status_code == 200
    _note(admin, "comic", ids[0], "kept", "")
    res = admin.post(f"/api/own/comic/{ids[0]}/trash", json={"path": "Pliki/a.pdf"}, headers=H)
    assert res.status_code == 200
    with session_scope() as db:  # the item is renamed, the next write settles its notes under the new name
        c = db.get(Comic, ids[0])
        old = Path(c.path)
        new = old.with_name("Ztest Own Restore 001 (2020) (Renamed).cbz")
        old.rename(new)
        c.path, c.file_name = str(new), new.name
        db.commit()
    got = admin.get(f"/api/own/comic/{ids[0]}").json()
    assert _note(admin, "comic", ids[0], "kept 2", got["version"]).status_code == 200
    assert not (folder / "Moje" / old.stem).exists()
    assert admin.post(f"/api/trash/{res.json()['trash_id']}/restore", headers=H).status_code == 200
    assert (folder / "Moje" / new.stem / "Pliki" / "a.pdf").read_bytes() == b"%PDF a"
    assert not (folder / "Moje" / old.stem).exists()


# --- refused uploads leave no folders, unreadable notes open read only, has_notes from the database --------

def test_a_refused_upload_leaves_no_empty_moje_folders(libs):  # noqa: F811
    _s, ids, folder = _series_with(libs, "Ztest Own Refused", numbers=(1,))
    admin = _admin()
    res = admin.put(f"/api/own/comic/{ids[0]}/upload", params={"name": "a.pdf"}, content=b"", headers=H)
    assert res.status_code == 400
    assert not (folder / "Moje").exists()
    # a lesson-like level below the staging folder: an upload to the item still leaves only what it wrote
    assert admin.put(f"/api/own/comic/{ids[0]}/upload", params={"name": "a.pdf"}, content=b"%PDF",
                     headers=H).status_code == 200
    with session_scope() as db:
        stem = own_files.item_root(db.get(Comic, ids[0])).name
    assert sorted(p.name for p in (folder / "Moje" / stem).iterdir()) == ["Pliki"]


def test_a_note_too_long_or_not_utf8_is_read_only_and_never_overwritten(libs):  # noqa: F811
    _s, ids, folder = _series_with(libs, "Ztest Own Bignote", numbers=(1, 2))
    admin = _admin()
    _note(admin, "comic", ids[0], "x", "")
    _note(admin, "comic", ids[1], "y", "")
    with session_scope() as db:
        big = own_files.item_root(db.get(Comic, ids[0])) / "Notatka.md"
        bad = own_files.item_root(db.get(Comic, ids[1])) / "Notatka.md"
    data = ("a" * (own_files.NOTE_MAX_CHARS * 4 + 10)).encode()
    big.write_bytes(data)
    bad.write_bytes(b"caf\xe9 latin-1")
    for cid, path, original, msg in ((ids[0], big, data, own_files.NOTE_TOO_BIG),
                                     (ids[1], bad, b"caf\xe9 latin-1", own_files.NOTE_NOT_UTF8)):
        got = admin.get(f"/api/own/comic/{cid}").json()
        assert got["problem"] == msg and got["writable"]  # files can still be added; the note is read only
        res = _note(admin, "comic", cid, got["text"][:10], got["version"])
        assert res.status_code == 400 and res.json()["detail"] == msg
        assert path.read_bytes() == original


def test_has_notes_in_the_payloads_from_the_database(libs):  # noqa: F811
    s_id, ids, _folder = _series_with(libs, "Ztest Own Marker", numbers=(1, 2))
    admin = _admin()
    assert admin.get(f"/api/comics/{ids[0]}").json()["has_notes"] is False
    _note(admin, "comic", ids[0], "x", "")
    _note(admin, "series", s_id, "y", "")
    assert admin.get(f"/api/comics/{ids[0]}").json()["has_notes"] is True
    series = admin.get(f"/api/series/{s_id}").json()
    assert series["has_notes"] is True
    assert {c["id"]: c["has_notes"] for c in series["comics"]} == {ids[0]: True, ids[1]: False}
    with session_scope() as db:
        lib_id = db.get(Series, s_id).library_id
    cards = admin.get("/api/series", params={"library_id": lib_id, "limit": 500}).json()
    items = cards["items"] if isinstance(cards, dict) else cards
    assert [c["has_notes"] for c in items if c["id"] == s_id] == [True]


def test_video_course_payloads_carry_has_notes(libs):  # noqa: F811
    from tests.test_own_files import _course_id

    cid, _path = _course_id(libs, "Ztest Own Marker Course")
    admin = _admin()
    assert admin.get(f"/api/videos/{cid}").json()["has_notes"] is False
    _note(admin, "video", cid, "x", "")
    assert admin.get(f"/api/videos/{cid}").json()["has_notes"] is True
    listed = admin.get("/api/videos", params={"limit": 500}).json()["items"]
    assert [c["has_notes"] for c in listed if c["id"] == cid] == [True]


# --- notes of a lesson or chapter that is no longer there stay visible and can be attached -----------------

def test_stray_lesson_and_chapter_notes_are_listed_and_attached(libs):  # noqa: F811
    from app.models import VideoCourse
    from app.services import videos
    from tests.test_own_files import _course_id
    from tests.test_videos import _scan, _video_lib

    cid, path = _course_id(libs, "Ztest Own Stray")
    admin = _admin()
    with session_scope() as db:
        c = db.get(VideoCourse, cid)
        lesson = c.lessons[0].rel_path
        chapter = videos.chapters_of(c)[1]["folder"]
    assert _note(admin, "video", cid, "lesson note", "", lesson=lesson).status_code == 200
    assert _note(admin, "video", cid, "chapter note", "", chapter=chapter).status_code == 200
    assert admin.get(f"/api/own/video/{cid}/stray").json()["items"] == []
    # the lesson file is renamed in the file manager: its notes folder no longer matches
    old = path / lesson
    new = old.with_name("Renamed " + old.name)
    old.rename(new)
    with session_scope() as db:
        _scan(db, _video_lib(db, libs))
    got = admin.get(f"/api/own/video/{cid}/stray").json()
    assert [(x["kind"], x["text"]) for x in got["items"]] == [("lesson", "lesson note")]
    new_rel = new.relative_to(path).as_posix()
    assert new_rel in [x["rel_path"] for x in got["lessons"]]
    stray = got["items"][0]["path"]
    # attaching needs one target; a made-up folder is refused
    assert admin.post(f"/api/own/video/{cid}/attach", json={"path": stray}, headers=H).status_code == 400
    assert admin.post(f"/api/own/video/{cid}/attach", json={"path": "Lekcje/nope", "lesson": new_rel},
                      headers=H).status_code == 404
    assert _note(admin, "video", cid, "new lesson note", "", lesson=new_rel).status_code == 200
    res = admin.post(f"/api/own/video/{cid}/attach", json={"path": stray, "lesson": new_rel}, headers=H)
    assert res.status_code == 200, res.text
    text = admin.get(f"/api/own/video/{cid}", params={"lesson": new_rel}).json()["text"]
    assert "lesson note" in text and "new lesson note" in text
    assert admin.get(f"/api/own/video/{cid}/stray").json()["items"] == []
    assert not (path / "Moje" / stray).exists()
    # a renamed chapter folder: its notes listed as a chapter's
    (path / "Moje" / "Rozdziały" / chapter).rename(path / "Moje" / "Rozdziały" / "Old chapter")
    got = admin.get(f"/api/own/video/{cid}/stray").json()["items"]
    assert [(x["kind"], x["name"], x["text"]) for x in got] == [("chapter", "Old chapter", "chapter note")]


# --- the "My notes" page -------------------------------------------------------------------------------------------

def test_the_notes_of_a_removed_library_are_not_found_by_the_next_course_with_the_id(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Ztest Own Removed", path=str(libs / "Ztest Own Removed"), kind="video")
        db.add(lib)
        db.flush()
        rows = [VideoCourse(library_id=lib.id, path=f"{lib.path}/Course", title="Course"),
                Comic(library_id=lib.id, path=f"{lib.path}/1.cbz", file_name="1.cbz", file_ext=".cbz", title="One")]
        db.add_all(rows)
        db.flush()
        places = [OwnPlace(kind=kind, entity_id=row.id, path=f"{row.path} notes")
                  for kind, row in zip(("video", "comic"), rows)]
        db.add_all(places)
        db.commit()
        place_ids, row_ids = [p.id for p in places], [r.id for r in rows]
        db.delete(lib)
        db.commit()
        db.expunge_all()  # the database deleted the rows, not the session
        assert db.get(VideoCourse, row_ids[0]) is None and db.get(Comic, row_ids[1]) is None
        for place_id, kind, row_id in zip(place_ids, ("video", "comic"), row_ids):
            assert _place(db, kind, row_id) is None
            place = db.get(OwnPlace, place_id)
            assert place.kind == f"orphan-{kind}" and place.entity_id < 0
            db.delete(place)


def test_notes_page_lists_searches_and_reattaches_orphans(libs):  # noqa: F811
    s_id, ids, folder = _series_with(libs, "Ztest Own Page", numbers=(1, 2))
    admin = _admin()
    _note(admin, "series", s_id, "Zażółć gęślą JAŹŃ series", "")
    _note(admin, "comic", ids[0], "plain issue text", "")
    admin.put(f"/api/own/comic/{ids[0]}/upload", params={"name": "a.pdf"}, content=b"%PDF", headers=H)
    items = admin.get("/api/own-notes").json()["items"]
    mine = {(x["kind"], x["entity_id"]): x for x in items}
    assert mine[("series", s_id)]["name"] == "Ztest Own Page" and mine[("series", s_id)]["has_note"]
    assert mine[("comic", ids[0])]["files"] == 1 and not mine[("comic", ids[0])]["orphan"]
    # search: accents and case ignored, the series' note does not list its items' notes twice
    hits = admin.post("/api/own-notes/search", json={"q": "zazolc gesla jazn"}, headers=H).json()["items"]
    assert [(h["kind"], h["entity_id"]) for h in hits if h["entity_id"] in (s_id, ids[0])] == [("series", s_id)]
    hits = admin.post("/api/own-notes/search", json={"q": "plain ISSUE"}, headers=H).json()["items"]
    assert [(h["kind"], h["entity_id"]) for h in hits if h["entity_id"] in (s_id, ids[0])] == [("comic", ids[0])]
    # the issue goes for good: its notes are an orphan, re-attached to the other issue
    with session_scope() as db:
        db.delete(db.get(Comic, ids[0]))
        db.commit()
    orphan = [x for x in admin.get("/api/own-notes").json()["items"]
              if x["orphan"] and x["path"].endswith("001 (2020)") and "Ztest Own Page" in x["path"]][0]
    assert orphan["base_kind"] == "comic" and orphan["files"] == 1
    bad = admin.post(f"/api/own-notes/orphans/{orphan['id']}/attach", json={"kind": "series", "id": s_id}, headers=H)
    assert bad.status_code == 400
    res = admin.post(f"/api/own-notes/orphans/{orphan['id']}/attach", json={"kind": "comic", "id": ids[1]}, headers=H)
    assert res.status_code == 200, res.text
    got = admin.get(f"/api/own/comic/{ids[1]}").json()
    assert got["text"] == "plain issue text" and [f["name"] for f in got["files"]] == ["a.pdf"]
    # forgetting an orphan drops the row only
    _note(admin, "comic", ids[1], got["text"] + " more", got["version"])
    with session_scope() as db:
        db.delete(db.get(Comic, ids[1]))
        db.commit()
        row = db.scalar(select(OwnPlace).where(OwnPlace.kind == "orphan-comic", OwnPlace.path.like("%002 (2020)%")))
        row_id, path = row.id, Path(row.path)
    assert admin.delete(f"/api/own-notes/orphans/{row_id}", headers=H).status_code == 200
    assert (path / "Notatka.md").is_file()
    assert _admin().get("/api/own-notes").status_code == 200


# --- the level lists its pictures (the panel offers unused ones for the trash) ------------------------------------

def test_level_lists_its_pictures_and_one_goes_to_the_trash(libs):  # noqa: F811
    _s, ids, _folder = _series_with(libs, "Ztest Own Pictures", numbers=(1,))
    admin = _admin()
    up = admin.put(f"/api/own/comic/{ids[0]}/upload", params={"name": "image.png", "image": "true"},
                   content=b"\x89PNG x", headers=H).json()
    got = admin.get(f"/api/own/comic/{ids[0]}").json()
    assert [i["path"] for i in got["images"]] == [up["path"]] and got["files"] == []
    assert admin.post(f"/api/own/comic/{ids[0]}/trash", json={"path": up["path"]}, headers=H).status_code == 200
    assert admin.get(f"/api/own/comic/{ids[0]}").json()["images"] == []
