"""0.71: the series page's table view (title, file type, size, pages; one row per book with
all its formats) and its per-row delete, which is the existing "Move to trash" (POST /comics/{id}/trash)."""

from pathlib import Path

from sqlalchemy import select

from app.api.common import file_version
from app.db import session_scope
from app.models import Comic, TrashItem
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_29 import _admin, _epub_pdf_book, _reader


def test_series_items_carry_file_type_and_size(libs):  # noqa: F811
    folder = libs / "Comics" / "Marvel" / "Ztable Saga"
    paths = [make_cbz(folder / "Ztable Saga 001 (2020).cbz", pages=3),
             make_cbz(folder / "Ztable Saga 002 (2020).cbz", pages=5)]
    with session_scope() as db:
        comics = [import_file(db, p) for p in paths]
        db.commit()
        series_id = comics[0].series_id
        ids = [c.id for c in comics]
    # a reader sees the table too (delete is the admin's)
    items = {c["id"]: c for c in _reader().get(f"/api/series/{series_id}").json()["comics"]}
    for cid, path in zip(ids, paths, strict=True):
        assert items[cid]["file_ext"] == ".cbz"
        assert items[cid]["file_size"] == Path(path).stat().st_size
    assert [items[i]["page_count"] for i in ids] == [3, 5]


def test_book_is_one_row_with_every_format_its_size_and_pages(libs):  # noqa: F811
    epub_id, pdf_id, series_id = _epub_pdf_book(libs, "Ztable Book")
    comics = _admin().get(f"/api/series/{series_id}").json()["comics"]
    assert [c["id"] for c in comics] == [epub_id]  # the PDF is a format of the book, never a row of its own
    book = comics[0]
    assert book["file_ext"] == ".epub"
    with session_scope() as db:
        pdf = db.get(Comic, pdf_id)
        epub = db.get(Comic, epub_id)
        assert book["book_formats"] == [
            # "pages" of the EPUB are its chapters: the table shows its estimated pages (services/book_pages.py)
            {"type": "EPUB", "comic_id": epub_id, "size": epub.file_size, "file_version": file_version(epub),
             "pages": epub.page_count,
             "pages_kind": "chapters", "est_pages": round(epub.text_chars / 1800)},
            {"type": "PDF", "comic_id": pdf_id, "size": pdf.file_size, "file_version": file_version(pdf),
             "pages": pdf.page_count,
             "pages_kind": "pages", "est_pages": None},
        ]


def test_table_delete_with_files_trashes_the_book_and_its_other_format(libs):  # noqa: F811
    epub_id, pdf_id, series_id = _epub_pdf_book(libs, "Ztable Trashbook")
    admin = _admin()
    assert _reader().post(f"/api/comics/{epub_id}/trash?with_files=true", headers=H).status_code == 403
    res = admin.post(f"/api/comics/{epub_id}/trash?with_files=true", headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["with_files"] == 1 and res.json()["series_gone"] is True
    with session_scope() as db:
        assert db.get(Comic, epub_id).trashed and db.get(Comic, pdf_id).trashed
        trashed = set(db.scalars(select(TrashItem.comic_id).where(TrashItem.comic_id.in_([epub_id, pdf_id]))))
        assert trashed == {epub_id, pdf_id}  # each file its own trash item: both can be restored
