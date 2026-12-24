"""A disk that drops out while a job reads files: nothing is written down about the files that were not there, so the
same job does them once the disk is back, and the job's message says what was left. A single file that is gone is a
failed item. Made-up names only."""

import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job
from app.services import books, language, library_disk, previews, unreadable
from tests.test_epub_creator_roles import _epub
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

# job -> (the library's kind, the columns that say "done", with the values of "to do")
READERS = {
    "isbn_read": ("book", {"isbn_checked": False}),
    "issn_read": ("magazine", {"issn_checked": False}),
    "content_hashes": ("comic", {"content_hash": None}),
    "cover_sizes": ("comic", {"cover_width": None, "cover_height": None}),
    "page_sizes": ("comic", {"page_width": None, "page_height": None}),
    "page_previews": ("comic", {"preview_json": None}),
    "detect_language": ("comic", {"language": None, "language_source": None}),
    "collected": ("comic", {"collected_status": "pending", "format": "tpb"}),
    "book_quality": ("book", {"quality_stamp": None}),
}


def _fill(s) -> list[int]:  # noqa: ANN001
    if s.kind != "comic":
        for i in range(3):
            folder = s.root / f"Pub {i}"
            folder.mkdir(parents=True)
            _epub(folder / f"Slow Tide 2020-0{i + 1}.epub", "<dc:creator>Ada Zorn</dc:creator>")
        s.scan()
    with session_scope() as db:
        return list(db.scalars(select(Comic.id).where(Comic.library_id == s.id)))


def _run(job: str, ids: list[int]) -> tuple[Job, list[dict]]:
    with session_scope() as db:
        db.execute(delete(Job).where(Job.type == job))
    job_id = jobs.enqueue(job, {"comic_ids": ids}, dedupe=False, by_owner=True)  # never steps aside for others
    jobs._run(job_id)
    with session_scope() as db:
        row = db.get(Job, job_id)
        assert row.status == "done", row.message
        return row, json.loads(row.result_json or "{}").get("failed") or []


@pytest.fixture
def waiting(shelf, monkeypatch):  # noqa: F811
    """A library whose items wait for the job: (the shelf, their ids, are all of them still waiting?)."""
    monkeypatch.setattr(language, "from_page_images", lambda _pages: "en")  # the OCR of made-up pages takes long
    monkeypatch.setattr(previews, "preview_pages", lambda _comic: [1])
    monkeypatch.setattr(jobs, "page_sizes_query", lambda: select(Comic.id).where(
        Comic.library_id == made[0].id, Comic.page_width.is_(None)))
    made = []

    def make(job: str):
        kind, todo = READERS[job]
        s = shelf(f"Drop {job}", kind=kind, files=0 if kind != "comic" else 3)
        s.kind = kind
        made.append(s)
        ids = _fill(s)
        with session_scope() as db:
            for comic in db.scalars(select(Comic).where(Comic.id.in_(ids))):
                for column, value in todo.items():
                    setattr(comic, column, value)

        def still() -> list[bool]:
            with session_scope() as db:
                return [all(getattr(c, column) == value for column, value in todo.items()) and c.read_stamp is None
                        for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))]

        assert len(ids) == 3 and all(still())
        return s, ids, still

    return make


@pytest.mark.parametrize("job", READERS)
def test_the_items_wait_for_the_disk(waiting, job):
    s, ids, still = waiting(job)
    s.unmount()
    row, failed = _run(job, ids)
    assert all(still()) and failed == [] and row.message.endswith(f"{jobs.DISK_AWAY}: Drop {job}")
    s.mount()
    row, failed = _run(job, ids)
    assert not any(still()) and failed == [] and jobs.DISK_AWAY not in row.message


@pytest.mark.parametrize("job", READERS)
def test_a_disk_that_goes_while_a_file_is_read(waiting, monkeypatch, job):
    """The folder is there when the job looks, and gone when the reader opens the file."""
    s, ids, still = waiting(job)
    real, looked = jobs.file_there, []

    def look(*a):
        there = real(*a)
        if not looked and there:
            s.unmount()
        looked.append(there)
        return there

    monkeypatch.setattr(jobs, "file_there", look)
    row, failed = _run(job, ids)
    assert all(still()) and failed == [] and jobs.DISK_AWAY in row.message


def test_nothing_is_queued_again_and_again_while_the_files_are_away(waiting, monkeypatch):
    """The scheduler looks every few minutes; the items are still to do, but no job can do them now."""
    from app.services import book_versions, pages

    s, ids, _still = waiting("cover_sizes")
    queued: list[tuple] = []
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **_kw: queued.append((kind, params["comic_ids"])) or 1)
    monkeypatch.setattr(book_versions, "pending_ids", lambda _db: ids)

    def look() -> list[tuple]:
        queued.clear()
        with session_scope() as db:
            pages.want_cover_sizes(db.scalars(select(Comic).where(Comic.id.in_(ids))))
        jobs.queue_cover_sizes()
        book_versions.queue_if_due()
        return queued

    s.unmount()
    assert look() == []
    s.mount()
    assert look() == [("cover_sizes", ids), ("book_quality", ids)]


def test_one_file_that_is_gone_is_a_failed_item(waiting):
    s, ids, still = waiting("isbn_read")
    with session_scope() as db:
        path = db.get(Comic, ids[0]).path
    (s.root / path).unlink()
    row, failed = _run("isbn_read", ids)
    assert failed == [{"id": ids[0], "error": jobs.FILE_NOT_THERE}] and still().count(True) == 1
    assert jobs.DISK_AWAY not in row.message


@pytest.mark.parametrize("name, read", [("a.epub", books.read_epub), ("a.fb2", books.read_fb2),
                                        ("a.fb2.zip", books.read_fb2_zip)])
def test_an_e_book_that_is_not_there_is_not_unreadable(tmp_path, name, read):
    with pytest.raises(books.BookError) as away:
        read(tmp_path / name)
    assert not unreadable.is_read_error(away.value)
    (tmp_path / name).write_bytes(b"no book at all")
    with pytest.raises(books.BookError) as broken:
        read(tmp_path / name)
    assert unreadable.is_read_error(broken.value)


@pytest.mark.parametrize("job", ["convert_cbz", "write_comicinfo"])
def test_a_rewrite_names_the_disk_that_is_away(shelf, monkeypatch, job):  # noqa: F811
    """What the user asked for stays in the list of failed items, where "Retry" does it; the reason is the disk, asked
    once per run. A single file that is gone says so."""
    s = shelf(f"Rewrite {job}", files=3)
    with session_scope() as db:
        comics = db.scalars(select(Comic).where(Comic.library_id == s.id)).all()
        ids = [c.id for c in comics]
        if job == "convert_cbz":
            for comic in comics:
                comic.file_ext = ".cbr"
    asked, real = [], library_disk.away
    monkeypatch.setattr(library_disk, "away", lambda *a: asked.append(1) or real(*a))
    s.unmount()
    _row, failed = _run(job, ids)
    assert [f["id"] for f in failed] == ids and {f["error"] for f in failed} == {library_disk.REASON} and len(asked) == 1
    s.mount()
    with session_scope() as db:
        (gone := Path(db.get(Comic, ids[0]).path)).rename(gone.with_suffix(".away"))
    _row, failed = _run(job, ids)
    assert failed == [{"id": ids[0], "error": jobs.FILE_NOT_THERE}]
