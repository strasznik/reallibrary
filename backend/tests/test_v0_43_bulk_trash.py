"""0.43: "Move to trash" for selected comics (POST /api/comics/trash, services/bulk_trash.py): each comic exactly as
the single button does it (a book with its formats and attachments), restorable, admins only; comics gone or
already in the trash are skipped with the reason; a large selection runs as the trash_comics job (a file-changing
job, tier 1). Made-up names only."""

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, TrashItem
from app.services import bulk_trash, trash
from tests.test_book_files import _books, _pdf, _scan, bookfiles
from tests.test_duplicates_bulk import H, _client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture
def clients():
    from app.main import app

    admin = _client(app, "bulktrash-admin", admin=True)
    guest = _client(app, "bulktrash-guest", admin=False)
    yield admin, guest
    for c in (admin, guest):
        c.__exit__(None, None, None)


def _comics(libs, name: str, n: int) -> list[int]:  # noqa: F811
    with session_scope() as db:
        return [import_file(db, make_cbz(libs / "Comics" / name / f"{name} {i:03d} (2020).cbz")).id
                for i in range(1, n + 1)]


def test_selected_comics_go_to_the_trash_restorably_and_only_for_admins(libs, clients):  # noqa: F811
    admin, guest = clients
    ids = _comics(libs, "Bulkbin Saga", 3)
    with session_scope() as db:
        paths = {c.id: c.path for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))}
    assert guest.post("/api/comics/trash", json={"comic_ids": ids}, headers=H).status_code == 403
    assert admin.post("/api/comics/trash", json={"comic_ids": []}, headers=H).status_code == 400
    res = admin.post("/api/comics/trash", json={"comic_ids": ids[:2] + [ids[0]]}, headers=H)  # a double id: once
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["trashed"] == 2 and out["queued"] == 0 and out["skipped"] == [] and len(out["series_ids"]) == 1
    # the second time: already in the trash, skipped with the reason; an unknown id: gone
    out = admin.post("/api/comics/trash", json={"comic_ids": [ids[0], 987654321, ids[2]]}, headers=H).json()
    assert out["trashed"] == 1
    assert {(s["comic_id"], s["reason"]) for s in out["skipped"]} == {(ids[0], bulk_trash.ALREADY),
                                                                      (987654321, bulk_trash.GONE)}
    with session_scope() as db:
        for cid in ids:
            comic = db.get(Comic, cid)
            assert comic.trashed
            item = db.scalar(select(TrashItem).where(TrashItem.comic_id == cid))
            assert item is not None
        restored = trash.restore_item(db, db.scalar(select(TrashItem).where(TrashItem.comic_id == ids[1])))
        assert restored.path == paths[ids[1]] and not restored.trashed


def test_a_missing_file_is_skipped(libs, clients):  # noqa: F811
    admin, _ = clients
    ids = _comics(libs, "Bulkgone Saga", 2)
    with session_scope() as db:
        db.get(Comic, ids[0]).missing = True
    out = admin.post("/api/comics/trash", json={"comic_ids": ids}, headers=H).json()
    assert out["trashed"] == 1 and out["skipped"] == [{"comic_id": ids[0], "reason": bulk_trash.MISSING}]


def test_a_book_goes_with_its_formats_like_the_single_button(libs, clients):  # noqa: F811
    admin, _ = clients
    root = libs / "Books" / "Bulk Author"
    epub = bookfiles.make_epub(root / "Bulk Book.epub", "Bulk Book", ["Bulk Author"])
    pdf = _pdf(root / "Bulk Book.pdf", "Bulk Book")
    with session_scope() as db:
        lib = _books(db, libs)
        book, fmt = _scan(db, lib, epub, pdf)
        db.refresh(fmt)
        assert fmt.book_id == book.id
        book_id, fmt_id = book.id, fmt.id
    out = admin.post("/api/comics/trash", json={"comic_ids": [book_id]}, headers=H).json()
    assert out["trashed"] == 1 and not out["skipped"]
    with session_scope() as db:
        assert db.get(Comic, book_id).trashed and db.get(Comic, fmt_id).trashed  # the PDF went with its book
        assert db.scalar(select(TrashItem).where(TrashItem.comic_id == fmt_id)) is not None
    assert not epub.exists() and not pdf.exists()


def test_a_large_selection_runs_as_a_file_job(libs, clients, monkeypatch):  # noqa: F811
    admin, _ = clients
    monkeypatch.setattr(bulk_trash, "INLINE_MAX", 2)
    ids = _comics(libs, "Bulkjob Saga", 3)
    res = admin.post("/api/comics/trash", json={"comic_ids": ids}, headers=H)
    assert res.status_code == 200
    job_id = res.json()["job_id"]
    assert res.json()["queued_files"] == 3
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.type == "trash_comics" and job.priority == jobs.TIER_FILES
    assert "trash_comics" in jobs.FILE_CHANGING and "trash_comics" not in jobs.AUTO_RESUME
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == "done" and job.message.startswith("Moved 3 comic(s)"), job.message
        assert all(db.get(Comic, i).trashed for i in ids)
