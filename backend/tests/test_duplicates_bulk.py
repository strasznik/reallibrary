"""Duplicates page "Delete selected" over several groups: files go to the trash (restorable), every group keeps a
copy, and the safety rules hold even when the request asks otherwise: another format of a book, an attachment
and the same volume in another language are never trashed. Made-up names only."""

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, DuplicateGroup, DuplicateMember, TrashItem, User
from app.services import duplicates, trash
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


def _group(db, libs, name: str, n: int = 2, reason: str = "same_issue") -> tuple[int, list[int]]:
    comics = [import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001 ({i}).cbz")) for i in range(n)]
    g = DuplicateGroup(reason=reason, signature=f"{reason}:{name}")
    g.members = [DuplicateMember(comic_id=c.id) for c in comics]
    db.add(g)
    db.commit()
    return g.id, [c.id for c in comics]


def _client(app, username: str, admin: bool) -> TestClient:
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == username)) is None:
            db.add(User(username=username, password_hash=hash_password(f"{username}-pass-1"), is_admin=admin))
    client = TestClient(app)
    client.__enter__()
    res = client.post("/api/auth/login", json={"username": username, "password": f"{username}-pass-1"}, headers=H)
    assert res.status_code == 200
    return client


def test_bulk_delete_trashes_restorably_and_keeps_a_copy(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        g1, (a1, b1) = _group(db, libs, "Bulkfrog")
        g2, (a2, b2, c2) = _group(db, libs, "Bulktoad", n=3)
        g3, (a3, b3) = _group(db, libs, "Bulknewt")
    admin = _client(app, "dupbulk-admin", admin=True)
    guest = _client(app, "dupbulk-guest", admin=False)
    try:
        body = {"groups": [{"group_id": g1, "comic_ids": [b1]}, {"group_id": g2, "comic_ids": [b2, c2]},
                           {"group_id": g3, "comic_ids": [a3, b3]}]}  # g3: every copy -> refused
        assert guest.post("/api/duplicates/trash-selected", json=body, headers=H).status_code == 403
        assert admin.post("/api/duplicates/trash-selected", json={"groups": []}, headers=H).status_code == 400
        res = admin.post("/api/duplicates/trash-selected", json=body, headers=H)
        assert res.status_code == 200, res.text
        out = res.json()
        assert out["trashed"] == 3 and out["groups"] == 2
        assert {(s["comic_id"], s["reason"]) for s in out["skipped"]} == {(a3, "Keep at least one copy"),
                                                                          (b3, "Keep at least one copy")}
        pending = {g["id"] for g in admin.get("/api/duplicates").json()}
        assert g3 in pending and g1 not in pending and g2 not in pending
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
    with session_scope() as db:
        assert not db.get(Comic, a1).trashed and not db.get(Comic, a2).trashed  # the survivors
        assert all(db.get(Comic, i).trashed for i in (b1, b2, c2))
        assert db.get(DuplicateGroup, g1).status == "resolved"
        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == b1))
        assert item.reason == "duplicate" and Path(item.trash_path).exists()
        restored = trash.restore_item(db, item)
        assert Path(restored.path).exists() and not restored.trashed


def test_protected_files_are_skipped_even_when_sent(libs):  # noqa: F811
    with session_scope() as db:
        gf, (book, fmt) = _group(db, libs, "Protbook")
        db.get(Comic, fmt).book_id = book  # the PDF of the same book
        ga, (main, att) = _group(db, libs, "Protatt")
        db.get(Comic, att).format = "attachment"
        gl, (en, pl) = _group(db, libs, "Protlang")
        db.get(Comic, en).language, db.get(Comic, pl).language = "en", "pl"
        gu, (unknown, known) = _group(db, libs, "Protunknown")
        db.get(Comic, known).language = "pl"  # the kept copy's language is unknown: not proof of the same book
        gb, (book2, fmt2) = _group(db, libs, "Protmain")
        db.get(Comic, fmt2).book_id = book2  # trashing the book itself while its format stays
        db.commit()
        out = duplicates.trash_selected(db, [
            {"group_id": gf, "comic_ids": [fmt]}, {"group_id": ga, "comic_ids": [att]},
            {"group_id": gl, "comic_ids": [pl]}, {"group_id": gb, "comic_ids": [book2]},
            {"group_id": gu, "comic_ids": [known]},
            {"group_id": gl, "comic_ids": [999999]},
        ])
        reasons = {s["comic_id"]: s["reason"] for s in out["skipped"]}
        assert out["trashed"] == 0
        assert reasons == {fmt: "Another format of a book", att: "An attachment of a book", pl: "Another language",
                           known: "Another language",
                           book2: "Another format of a book", 999999: "Not a file of this group (or already gone)"}
        assert not any(db.get(Comic, i).trashed for i in (fmt, att, pl, book2))
        assert all(db.get(DuplicateGroup, g).status == "pending" for g in (gf, ga, gl, gb))


def test_a_group_with_a_refused_file_waits_on_with_what_is_left(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        group, (keep, copy, polish) = _group(db, libs, "Partfrog", n=3)
        db.get(Comic, keep).language = db.get(Comic, copy).language = "en"
        db.get(Comic, polish).language = "pl"
        db.commit()
    admin = _client(app, "dupbulk-admin", admin=True)
    try:
        res = admin.post(f"/api/duplicates/{group}/resolve", json={"trash": [copy, polish]}, headers=H)
        assert res.status_code == 200, res.text
        assert res.json()["trashed"] == 1
        assert [(s["comic_id"], s["reason"]) for s in res.json()["skipped"]] == [(polish, "Another language")]
        listed = {g["id"]: {m["id"] for m in g["members"]} for g in admin.get("/api/duplicates").json()}
        assert listed[group] == {keep, polish}
        with session_scope() as db:  # the next detection knows this group: the two files are not listed twice
            assert db.get(DuplicateGroup, group).signature == f"same_issue:{keep},{polish}"
        # leaving it as it is still closes it
        assert admin.post(f"/api/duplicates/{group}/resolve", json={"trash": []}, headers=H).status_code == 200
        assert group not in {g["id"] for g in admin.get("/api/duplicates").json()}
    finally:
        admin.__exit__(None, None, None)


def test_a_group_with_one_file_left_is_closed(libs, monkeypatch):  # noqa: F811
    real = trash.move_to_trash
    with session_scope() as db:
        alone, (a1, b1) = _group(db, libs, "Partnewt")
        two, (a2, b2, c2) = _group(db, libs, "Parttoad", n=3)

        def move(session, comic, **kw):
            if comic.id in (b1, b2):
                raise OSError("no space left")
            return real(session, comic, **kw)

        monkeypatch.setattr(trash, "move_to_trash", move)
        out = duplicates.trash_selected(db, [{"group_id": alone, "comic_ids": [a1, b1], "allow_remove_all": True},
                                             {"group_id": two, "comic_ids": [b2, c2]}])
        assert out["trashed"] == 2 and out["groups"] == 1
        assert {s["comic_id"] for s in out["skipped"]} == {b1, b2}
        assert db.get(DuplicateGroup, alone).status == "resolved"  # one file left: nothing to compare
        assert db.get(DuplicateGroup, two).status == "pending"
        assert {m.comic_id for m in db.get(DuplicateGroup, two).members} == {a2, b2}


def test_listing_marks_what_select_all_must_leave(libs):  # noqa: F811
    from app.api.manage import list_duplicates

    with session_scope() as db:
        gl, (en, pl) = _group(db, libs, "Marklang")
        db.get(Comic, en).language, db.get(Comic, pl).language = "en", "pl"
        db.commit()
        groups = {g["id"]: g for g in list_duplicates("pending", db, db.scalar(select(User)))}
        g = groups[gl]
        protected = {m["id"]: m["protected"] for m in g["members"]}
        assert protected[g["best_id"]] is None  # the kept copy itself is never ticked by select-all
        other = next(i for i in protected if i != g["best_id"])
        assert protected[other] == "Another language"
        # only pending groups are listed under "To decide": select-all works on that list alone
        assert all(x["status"] == "pending" for x in groups.values())


def test_many_files_run_as_a_job(libs, monkeypatch):  # noqa: F811
    from app.api.manage import TrashSelectedIn, trash_selected_duplicates

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or 77)
    picks = [{"group_id": 1, "comic_ids": list(range(i * 3, i * 3 + 3))} for i in range(8)]  # 24 files
    with session_scope() as db:
        out = trash_selected_duplicates(TrashSelectedIn(groups=picks), db, db.scalar(select(User)))
    assert out == {"job_id": 77, "queued": 24} and queued[0][0] == "trash_duplicates"
    assert "trash_duplicates" in jobs.JOB_LABELS and "trash_duplicates" not in jobs.AUTO_RESUME
