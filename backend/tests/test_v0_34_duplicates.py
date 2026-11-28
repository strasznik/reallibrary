"""0.34 Duplicates page: the largest file first (groups and their members), library copies
marked (library id/name, is_dump per member), and deleting every copy of a file only when the admin chose
"Delete all" (``allow_remove_all``); without it a group's last copy always stays. Trash only, restorable."""

from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Comic, DuplicateGroup, Library, TrashItem
from app.services import trash
from tests.test_duplicates_bulk import H, _client, _group
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


def _sized(db, libs, name, sizes):  # noqa: F811
    gid, ids = _group(db, libs, name, n=len(sizes))
    for cid, size in zip(ids, sizes):
        db.get(Comic, cid).file_size = size
    db.commit()
    return gid, ids


def test_groups_and_members_largest_first_with_library_info(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        small, _ = _sized(db, libs, "Sizesmall", [10, 30])
        big, big_ids = _sized(db, libs, "Sizebig", [500, 9000, 70])
        mid, _ = _sized(db, libs, "Sizemid", [800, 20])
    admin = _client(app, "dupsize-admin", admin=True)
    try:
        groups = admin.get("/api/duplicates").json()
    finally:
        admin.__exit__(None, None, None)
    sizes = [g["size"] for g in groups]
    assert sizes == sorted(sizes, reverse=True)
    order = [g["id"] for g in groups if g["id"] in (small, big, mid)]
    assert order == [big, mid, small]
    for g in groups:
        if g["reason"].startswith("book_"):
            continue  # 0.56: books rank by format, files of the book and metadata (services/book_duplicates.py)
        members = [m["file_size"] for m in g["members"]]
        assert members == sorted(members, reverse=True) and g["size"] == members[0]
    first = next(g for g in groups if g["id"] == big)
    assert [m["id"] for m in first["members"]] == [big_ids[1], big_ids[0], big_ids[2]]
    with session_scope() as db:
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))
    m = first["members"][0]
    assert m["library_id"] == comics_lib.id and m["library_name"] == "Comics" and m["is_dump"] is False


def test_last_copy_stays_without_the_flag_and_goes_with_it(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        g_keep, keep_ids = _group(db, libs, "Allkeep")
        g_all, all_ids = _group(db, libs, "Allgone")
        g_one, one_ids = _group(db, libs, "Allone")
    admin = _client(app, "dupall-admin", admin=True)
    guest = _client(app, "dupall-guest", admin=False)
    try:
        flagged = {"groups": [{"group_id": g_all, "comic_ids": all_ids, "allow_remove_all": True}]}
        assert guest.post("/api/duplicates/trash-selected", json=flagged, headers=H).status_code == 403
        assert guest.post(f"/api/duplicates/{g_one}/resolve", json={"trash": one_ids, "allow_remove_all": True},
                          headers=H).status_code == 403
        # without the flag: every copy ticked, none goes
        out = admin.post("/api/duplicates/trash-selected",
                         json={"groups": [{"group_id": g_keep, "comic_ids": keep_ids}]}, headers=H).json()
        assert out["trashed"] == 0 and {s["reason"] for s in out["skipped"]} == {"Keep at least one copy"}
        assert admin.post(f"/api/duplicates/{g_one}/resolve", json={"trash": one_ids}, headers=H).status_code == 400
        # a flag that is not exactly true counts as absent
        out = admin.post("/api/duplicates/trash-selected", json={"groups": [
            {"group_id": g_keep, "comic_ids": keep_ids, "allow_remove_all": "yes"}]}, headers=H).json()
        assert out["trashed"] == 0
        # with it: every copy to the trash
        out = admin.post("/api/duplicates/trash-selected", json=flagged, headers=H).json()
        assert out["trashed"] == 2 and out["skipped"] == [] and out["groups"] == 1
        res = admin.post(f"/api/duplicates/{g_one}/resolve", json={"trash": one_ids, "allow_remove_all": True},
                         headers=H)
        assert res.status_code == 200 and res.json()["trashed"] == 2
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)
    with session_scope() as db:
        assert not any(db.get(Comic, i).trashed for i in keep_ids)
        assert all(db.get(Comic, i).trashed for i in (*all_ids, *one_ids))
        assert db.get(DuplicateGroup, g_all).status == "resolved"
        for cid in all_ids:  # restorable
            item = db.scalar(select(TrashItem).where(TrashItem.comic_id == cid))
            assert item.reason == "duplicate" and Path(item.trash_path).exists()
            restored = trash.restore_item(db, item)
            assert Path(restored.path).exists() and not restored.trashed


def test_delete_all_still_keeps_protected_files(libs):  # noqa: F811
    from app.services.duplicates import trash_selected

    with session_scope() as db:
        g_lang, (en, pl) = _group(db, libs, "Allang")
        db.get(Comic, en).language, db.get(Comic, pl).language = "en", "pl"
        g_book, (book, fmt) = _group(db, libs, "Allbook")
        db.get(Comic, fmt).book_id = book
        db.commit()
        out = trash_selected(db, [{"group_id": g_lang, "comic_ids": [en, pl], "allow_remove_all": True},
                                  {"group_id": g_book, "comic_ids": [book, fmt], "allow_remove_all": True}])
        reasons = {(s["comic_id"], s["reason"]) for s in out["skipped"]}
        assert (en, "Another language") in reasons and (pl, "Another language") in reasons
        assert (fmt, "Another format of a book") in reasons
        assert not db.get(Comic, en).trashed and not db.get(Comic, fmt).trashed
