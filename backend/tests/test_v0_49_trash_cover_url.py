"""0.49: the Trash page showed covers of OTHER comics. ``trash_items.id`` comes back after the trash is
emptied (SQLite hands out the highest free id again), the cover address was ``/api/trash/{id}/cover`` cached for a
day, so the browser showed the cached cover of an older item with the same id. The address now names the item
(``?v=`` trashed-at and its comic), is cached for good only then, and the route answers with an ETag; an item without
a cover never inherits a stale file under its id. Comic covers in the admin CBR list and OPDS carry the versioned
address too. Made-up names only."""

from sqlalchemy import select

from app.db import session_scope
from app.models import TrashItem
from app.services import pages, trash
from tests.test_duplicates_bulk import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _trash_new(libs, name: str, *, with_cover: bool = True) -> tuple[int, int]:  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / name / f"{name} 001 (2020).cbz"))
        if with_cover:
            pages.cover_bytes(comic)  # the cover thumbnail the trash keeps
        else:
            pages.cover_path(comic).unlink(missing_ok=True)
        item = trash.move_to_trash(db, comic)
        db.commit()
        return item.id, comic.id


def _listed(client, item_id: int) -> dict:
    res = client.get("/api/trash")
    assert res.status_code == 200, res.text
    return next(i for i in res.json()["items"] if i["id"] == item_id)


def test_a_reused_trash_id_gets_another_cover_address(libs):  # noqa: F811
    from app.main import app

    admin = _client(app, "trashcover-admin", admin=True)
    try:
        with session_scope() as db:
            trash.empty(db)
        first_id, first_comic = _trash_new(libs, "Coverbin Alpha")
        first = _listed(admin, first_id)
        assert first["cover_url"].startswith(f"/api/trash/{first_id}/cover?v=")
        assert f"-{first_comic}-0" in first["cover_url"]
        with session_scope() as db:
            trash.empty(db)
            assert db.scalar(select(TrashItem.id)) is None
        second_id, second_comic = _trash_new(libs, "Coverbin Beta")
        assert second_id == first_id  # SQLite gave the id out again: the reason for the bug
        second = _listed(admin, second_id)
        assert second["cover_url"] != first["cover_url"]
        assert f"-{second_comic}-0" in second["cover_url"]

        # the versioned address is cached for good and carries an ETag; If-None-Match answers 304
        res = admin.get(second["cover_url"])
        assert res.status_code == 200 and res.headers["content-type"] == "image/webp"
        assert "immutable" in res.headers["cache-control"]
        etag = res.headers["etag"]
        again = admin.get(second["cover_url"], headers={"If-None-Match": etag})
        assert again.status_code == 304 and again.headers["etag"] == etag
        # an address without ?v= (a page loaded before 0.49) is checked again every time
        bare = admin.get(f"/api/trash/{second_id}/cover")
        assert bare.status_code == 200 and bare.headers["cache-control"] == "private, no-cache"
    finally:
        admin.__exit__(None, None, None)


def test_an_item_without_a_cover_never_shows_a_stale_file_of_its_id(libs):  # noqa: F811
    from app.main import app

    admin = _client(app, "trashcover-stale", admin=True)
    try:
        with session_scope() as db:
            trash.empty(db)
            next_id = (db.scalar(select(TrashItem.id).order_by(TrashItem.id.desc())) or 0) + 1
        # an orphan cover left under the id the next item gets (an older item removed without its cover)
        stale = trash.cover_file(next_id)
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"not this item's cover")
        item_id, _ = _trash_new(libs, "Coverbin Gamma", with_cover=False)
        assert item_id == next_id
        assert not stale.exists()
        assert _listed(admin, item_id)["cover_url"] is None
        assert admin.get(f"/api/trash/{item_id}/cover").status_code == 404
    finally:
        admin.__exit__(None, None, None)


def test_comic_covers_in_the_cbr_list_and_opds_are_versioned(libs):  # noqa: F811
    from app.api.common import cover_url
    from app.api.opds import _comic_entry
    from app.main import app

    path = make_cbz(libs / "Comics" / "Coverbin Delta" / "Coverbin Delta 001 (2020).cbz")
    path = path.rename(path.with_suffix(".cbr"))  # the CBR -> CBZ list holds .cbr files
    with session_scope() as db:
        comic = import_file(db, path)
        db.commit()
        admin = _client(app, "trashcover-cbr", admin=True)
        try:
            rows = admin.get("/api/admin/convertible").json()
            row = next(r for r in rows if r["id"] == comic.id)
            assert row["cover_url"] == cover_url(comic)
        finally:
            admin.__exit__(None, None, None)
        assert "?v=" in cover_url(comic)
        text = _comic_entry(comic, "/opds/k", None)
        assert f"/comics/{comic.id}/cover.jpg?v={comic.cover_page}-{int(comic.file_mtime)}" in text
        assert f"/comics/{comic.id}/thumb.jpg?v=" in text
