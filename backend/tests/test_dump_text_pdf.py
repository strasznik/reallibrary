"""1.3: a lone PDF in the Dump with a real text layer is proposed as a book (services/text_pdf.py), a scanned PDF
(pictures only) stays a comic, and a stored catalogue record of its ISBN decides over both; the hint folders, magazine
names and the user's library or format choice come first, and files in libraries are never sampled. All files,
names and ISBN records are invented here."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.db import session_scope
from app.models import KIND_MAGAZINE, Comic, IsbnCache, Library, Series, utcnow
from app.services import magazines, organizer, text_pdf
from app.services.archive import PdfContainer
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

LINE = "The quiet harbour town woke slowly under a pale and patient sky."  # 64 characters


def _pdf(path: Path, pages: list[tuple[int, int]], marker: str = "", full: bool = False, shade: int = 0x80) -> Path:
    """A PDF with, per page, (lines of text, image objects drawn): a real text layer (Helvetica) and tiny
    image XObjects of one ``shade`` (grey); ``full``: under the text lies a picture of the whole page."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    font_id, image_id = 3, 4
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objs.append(b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
                b"/BitsPerComponent 8 /Length 1 >>\nstream\n" + bytes([shade]) + b"\nendstream")
    kids = []
    for lines, images in pages:
        ops = ["q 420 0 0 800 0 0 cm /Im1 Do Q"] if full else []
        if marker and not kids:  # the first page names the file: no two generated files are identical
            safe = marker.replace("\\", "").replace("(", "[").replace(")", "]")
            ops.append(f"BT /F1 9 Tf 20 40 Td ({safe}) Tj ET")
        if lines:
            ops.append("BT /F1 9 Tf 20 760 Td " + " ".join(f"({LINE}) Tj 0 -11 Td" for _ in range(lines)) + " ET")
        for k in range(images):
            ops.append(f"q 40 0 0 40 {20 + 45 * k} 20 cm /Im1 Do Q")
        content = "\n".join(ops)
        page_id, content_id = len(objs) + 1, len(objs) + 2
        kids.append(page_id)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 420 800] /Contents {content_id} 0 R "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> /XObject << /Im1 {image_id} 0 R >> >> >>".encode())
        objs.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream".encode())
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out.getvalue())
    return path


@pytest.fixture(autouse=True)
def _forget_rows(libs):  # noqa: F811
    """The test database is shared by the whole run: the rows and files these tests made go again, so the Dump of
    later tests does not grow (a listing capped at a few hundred items would miss their own files)."""
    from app.models import OrganizeItem

    with session_scope() as db:
        last = db.scalar(select(func.max(Comic.id))) or 0
    yield
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.id > last)):
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)):
                db.delete(item)
            Path(comic.path).unlink(missing_ok=True)
            db.delete(comic)


def _novel(path: Path, lines: int = 20, images: int = 0, front: str = "") -> Path:
    """A book exported to PDF: a cover and thin front matter (``front``: more text on its first page, e.g. an
    ISBN), then full pages of text."""
    return _pdf(path, [(0, 1), (1, 0), (2, 0), (0, 0)] + [(lines, images)] * 12, marker=f"{path.stem} {front}")


def _scanned(path: Path, pages: int = 8) -> Path:
    """A scanned comic: one full-page picture per page, no text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("L", (300, 420), 200 - 10 * i) for i in range(pages)]
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    return path


def _dump(root: Path, name: str) -> Path:
    return root / "Dump" / name


def _propose(db, path: Path):
    _books_lib(db, Path(db.scalar(select(Library).where(Library.is_dump.is_(True))).path).parent)
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    db.flush()
    return comic, item


def _kind(db, item) -> str | None:
    lib = db.get(Library, item.library_id) if item.library_id else None
    return lib.kind if lib else None


# --- measuring ------------------------------------------------------------------------------------------------------

def test_sampled_pages_are_spread_over_the_file():
    assert text_pdf.sample_pages(0) == []
    assert text_pdf.sample_pages(1) == [0]
    assert text_pdf.sample_pages(10) == [2, 5, 8]
    assert text_pdf.sample_pages(300) == [60, 150, 240]  # never only the thin front matter


def test_measure_reads_text_and_pictures(tmp_path):
    with PdfContainer(_novel(tmp_path / "a.pdf")) as pdf:
        chars, images = text_pdf.measure(pdf)
        assert chars >= text_pdf.TEXT_PAGE_CHARS and images == 0
        assert len(pdf.page_text(8)) >= text_pdf.TEXT_PAGE_CHARS  # the generated layer is real text
    with PdfContainer(_scanned(tmp_path / "b.pdf")) as pdf:
        assert text_pdf.measure(pdf) == (0, 1)


@pytest.mark.parametrize("chars, images, name, book", [
    (1500, 0, "Plain Name.pdf", True),
    (1500, 1, "Plain Name.pdf", True),  # a figure here and there
    (1500, 6, "Plain Name.pdf", True),  # pictures between the text: a textbook, a cookbook
    (0, 1, "Plain Name.pdf", False),  # a scanned comic
    (text_pdf.TEXT_PAGE_CHARS - 1, 0, "Jane Doe - A Quiet Book.pdf", False),  # a name alone tips nothing
    (1500, 0, "Linux Magazine nr 249 (2024).pdf", False),  # an issue of a known magazine
    (1500, 0, "Northwind Weekly nr 12 (2023).pdf", True),  # a title nobody knows: a book of a series is named so too
    (0, 1, "Northwind Weekly nr 12 (2023).pdf", False),
    (None, None, "Plain Name.pdf", False),  # not sampled: as before
])
def test_the_text_layer_makes_a_book(chars, images, name, book):
    comic = Comic(pdf_page_chars=chars, pdf_page_images=images)
    assert text_pdf.book_sign(comic, name) == (text_pdf.REASON_TEXT if book else None)


@pytest.mark.parametrize("subjects, kind", [
    (["Comics & Graphic Novels / Superheroes"], "comic"),  # Google Books categories (BISAC)
    (["Comics & Graphic Novels / Manga / General"], "manga"),
    (["Comic books, strips, etc", "Fiction"], "comic"),  # the specific subject wins over a general one
    (["Graphic novels"], "comic"),
    (["Komiksy", "Fantastyka"], "comic"),  # the National Library's Polish subjects
    (["Powieść graficzna"], "comic"),
    (["CGN004010"], "comic"),
    (["Fiction", "Sea stories"], "book"),
    (["Powieść", "Literatura polska"], "book"),
    (["Comic fiction", "Humorous stories"], "book"),  # humour, not comics
    (["Comic books, strips, etc. -- History and criticism"], "book"),  # a book about comics
    ([], None),
])
def test_catalogue_subjects(subjects, kind):
    assert text_pdf.subjects_kind(subjects) == kind


ISBN = "9780306406157"


def _record(db, isbn: str, source: str, payload: dict) -> None:
    row = db.get(IsbnCache, f"{source}:{isbn}")
    if row is None:
        db.add(IsbnCache(key=f"{source}:{isbn}", payload=json.dumps(payload), fetched_at=utcnow()))
    else:
        row.payload = json.dumps(payload)
    db.flush()


@pytest.fixture
def clean_cache(libs):  # noqa: F811
    yield
    with session_scope() as db:
        for row in db.scalars(select(IsbnCache).where(IsbnCache.key.like(f"%:{ISBN}"))):
            db.delete(row)


def test_catalogue_kind_reads_stored_answers_only(libs, clean_cache):  # noqa: F811
    with session_scope() as db:
        assert text_pdf.catalog_kind(db, ISBN) is None  # nothing stored: nobody is asked
        _record(db, ISBN, "openlibrary", {"none": True})
        assert text_pdf.catalog_kind(db, ISBN) is None
        _record(db, ISBN, "bn", {"title": "x", "subjects": ["Powieść"]})
        assert text_pdf.catalog_kind(db, ISBN) == "book"
        _record(db, ISBN, "google", {"title": "x", "subjects": ["Comics & Graphic Novels / General"]})
        assert text_pdf.catalog_kind(db, ISBN) == "comic"  # any comic record wins
        assert text_pdf.catalog_kind(db, None) is None


# --- the Dump -------------------------------------------------------------------------------------------------------

def test_a_lone_text_pdf_is_proposed_as_a_book_with_the_reason(libs):  # noqa: F811
    path = _novel(_dump(libs, "Jane Doe - A Quiet Harbour (2019).pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.pdf_page_chars >= text_pdf.TEXT_PAGE_CHARS and comic.pdf_page_images == 0
        assert comic.format == "book"
        assert json.loads(comic.creators_json)["author"] == ["Jane Doe"]  # named like a book: author and title
        assert comic.title == "A Quiet Harbour"
        assert _kind(db, item) == "book" and item.format == "book"
        assert text_pdf.card(db, item, comic) == text_pdf.REASON_TEXT
        from app.api.manage import _item_dict

        evidence = _item_dict(item, comic, db)["kind_evidence"]
        assert {"source": "file", "kind": "book", "strength": "weak", "reason": "file_text"} in evidence["votes"]
        assert evidence["decision"]["kind"] is None  # a weak vote: the 1.3 rule decides, no certainty claimed


def test_a_scanned_pdf_stays_a_comic(libs):  # noqa: F811
    path = _scanned(_dump(libs, "Starfall Rangers 003 (2021).pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.pdf_page_chars == 0
        assert comic.format != "book"
        assert _kind(db, item) == "comic"
        assert text_pdf.card(db, item, comic) is None


def test_a_text_pdf_with_pictures_on_every_page_is_a_book(libs):  # noqa: F811
    path = _novel(_dump(libs, "Garden Light Handbook.pdf"), images=4)
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.pdf_page_images == 4
        assert _kind(db, item) == "book" and comic.format == "book"


def test_a_magazine_of_the_library_still_goes_to_magazines(libs):  # noqa: F811
    from tests.test_magazines import _mag_lib

    known = _novel(_dump(libs, "Northwind Weekly nr 12 (2023).pdf"))
    unknown = _novel(_dump(libs, "Southwind Weekly nr 12 (2023).pdf"))
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        db.add(Series(library_id=mags.id, name="Northwind Weekly", key="northwind weekly"))
        db.flush()
        magazines.forget_titles(db)
        comic, item = _propose(db, known)
        assert _kind(db, item) == KIND_MAGAZINE
        assert text_pdf.card(db, item, comic) is None
        comic, item = _propose(db, unknown)  # no title anybody knows: only asked on the card
        assert _kind(db, item) != KIND_MAGAZINE and magazines.MAYBE in json.loads(item.edited_json)


def test_hint_folders_and_artbook_words_come_first(libs):  # noqa: F811
    in_comics = _novel(_dump(libs, "Comics/Lantern Keepers 001 (2020).pdf"))
    artbook = _scanned(_dump(libs, "The Art of Lantern Keepers.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, in_comics)
        assert comic.pdf_page_chars is None  # Dump/Comics decided it: not sampled
        assert _kind(db, item) == "comic" and comic.format != "book"
        comic, item = _propose(db, artbook)
        assert organizer.proposed_kind(db, comic) == "artbook" and text_pdf.card(db, item, comic) is None


def test_files_in_libraries_are_never_sampled(libs):  # noqa: F811
    path = _novel(libs / "Comics" / "Invented Press" / "Lantern Keepers" / "Lantern Keepers 002 (2020).pdf")
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.pdf_page_chars is None and comic.format != "book"


def test_the_users_library_choice_wins(libs):  # noqa: F811
    path = _novel(_dump(libs, "John Roe - Winter Letters.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "book"
        comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        # a heuristic, not evidence: no "this is a book, confirm" question
        assert not organizer.book_target_needs_confirm(db, item, {"library_id": comics.id})
        organizer.update_item(db, item, {"library_id": comics.id})
        db.flush()
        organizer.propose(db, comic)  # a later proposal pass keeps it
        db.flush()
        assert item.library_id == comics.id and item.format != "book"
        assert text_pdf.card(db, item, comic) is None
        assert not organizer.book_unconfirmed(db, item, comic)  # the accept does not refuse it


def test_a_rescan_after_the_file_left_the_dump_root_forgets_the_rule(libs):  # noqa: F811
    path = _novel(_dump(libs, "Mary Poe - Salt Roads.pdf"))
    with session_scope() as db:
        comic, _item = _propose(db, path)
        assert comic.format == "book"
    moved = _dump(libs, "Manga/Mary Poe - Salt Roads.pdf")
    moved.parent.mkdir(parents=True, exist_ok=True)
    path.rename(moved)
    with session_scope() as db:
        comic = import_file(db, moved)
        assert not text_pdf.scanned_as_book(db, comic.library, moved, comic)
        assert db.scalar(select(Comic).where(Comic.path == str(moved))) is not None


def test_a_series_folders_extras_are_not_sampled(libs):  # noqa: F811
    from tests.test_trash_and_dump import make_cbz

    make_cbz(_dump(libs, "Lantern Keepers (2020)/Lantern Keepers 001 (2020).cbz"))
    extra = _novel(_dump(libs, "Lantern Keepers (2020)/Attachments/Lantern Keepers Script.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, extra)
        assert comic.pdf_page_chars is None and comic.format != "book"
        assert _kind(db, item) != "book"


def test_the_users_comic_format_wins(libs):  # noqa: F811
    path = _novel(_dump(libs, "Ann Moe - Paper Tides.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "book"
        organizer.update_item(db, item, {"format": "tpb"})
        db.flush()
        assert _kind(db, item) == "comic" and item.format == "tpb"  # not turned back into "book" by Books
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic" and item.format == "tpb"
        assert text_pdf.card(db, item, comic) is None


def test_an_accepted_text_pdf_is_filed_in_books(libs):  # noqa: F811
    path = _novel(_dump(libs, "Eve Loe - Copper Fields.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        organizer.apply_item(db, item)
        db.flush()
        assert item.status == "applied"
        assert comic.library.kind == "book" and comic.format == "book"
        assert Path(comic.path).exists() and Path(comic.path).is_relative_to(Path(comic.library.path))
        assert json.loads(comic.creators_json)["author"] == ["Eve Loe"]


def test_the_catalogue_says_comic_over_the_text_layer(libs, clean_cache):  # noqa: F811
    path = _novel(_dump(libs, "Ivy Hale - Starlight Patrol.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "book"
        comic.isbn = ISBN
        _record(db, ISBN, "google", {"title": "Starlight Patrol", "subjects": ["Comics & Graphic Novels / General"]})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "comic" and item.format != "book"
        assert text_pdf.card(db, item, comic) == text_pdf.REASON_ISBN_COMIC
        # the user still decides: Books on the card, confirmed as their choice
        books = db.scalar(select(Library).where(Library.kind == "book"))
        organizer.update_item(db, item, {"library_id": books.id})
        db.flush()
        organizer.propose(db, comic)
        db.flush()
        assert item.library_id == books.id and text_pdf.card(db, item, comic) is None


def test_the_catalogue_says_book_for_a_scanned_pdf(libs, clean_cache):  # noqa: F811
    path = _scanned(_dump(libs, "Old Harbour Tales.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert _kind(db, item) == "comic"
        comic.isbn = ISBN
        _record(db, ISBN, "bn", {"title": "Old Harbour Tales", "subjects": ["Powieść", "Literatura polska"]})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "book" and item.format == "book"
        assert text_pdf.card(db, item, comic) == text_pdf.REASON_ISBN_BOOK


def test_a_catalogue_answer_without_subjects_leaves_it_to_the_pages(libs, clean_cache):  # noqa: F811
    path = _novel(_dump(libs, "Rose Vale - Lamp Street.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        comic.isbn = ISBN
        _record(db, ISBN, "openlibrary", {"title": "Lamp Street", "subjects": []})
        organizer.propose(db, comic)
        db.flush()
        assert _kind(db, item) == "book" and text_pdf.card(db, item, comic) == text_pdf.REASON_TEXT


def test_the_isbn_lookup_job_reproposes_a_dump_pdf_its_record_settles(libs, clean_cache, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import isbn_lookup
    from tests.test_v0_56_isbn_lookup import Ctx

    path = _novel(_dump(libs, "Kit Dale - Moon Garden.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        comic.isbn = ISBN
        cid, item_id = comic.id, item.id
    record = {"title": "Moon Garden", "subjects": ["Comics & Graphic Novels / Fantasy"]}

    def ask(db, comic, *, fresh=False):
        _record(db, ISBN, "google", record)  # what record() stores in isbn_cache
        return {"records": {"google": record}, "outcomes": {"google": "found"}, "wanted": [], "cover": None,
                "paused": []}

    monkeypatch.setattr(isbn_lookup, "ask", ask)
    monkeypatch.setattr(isbn_lookup, "apply", lambda db, comic, answer: [])  # nothing filled
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        item = db.get(type(item), item_id)
        assert _kind(db, item) == "comic"


def test_a_fresh_text_pdf_with_an_isbn_reaches_the_lookup_and_its_record(libs, clean_cache, monkeypatch):  # noqa: F811
    from app import jobs
    from app.models import OrganizeItem
    from app.services import isbn_lookup
    from tests.test_v0_56_isbn_lookup import Ctx

    path = _novel(_dump(libs, "Lea Fox - North Lights.pdf"), front="ISBN 978-0-306-40615-7")
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.isbn == ISBN and comic.format == "book" and comic.isbn_lookup is None
        # the existing lookup of Dump books asks for it (no lookup of its own here)
        assert comic.id in set(db.scalars(isbn_lookup.dump_books_query().with_only_columns(Comic.id)))
        cid, item_id = comic.id, item.id
    record = {"title": "North Lights", "subjects": ["Comics & Graphic Novels / Science Fiction"]}

    def fetched(db, source, isbn, *, fresh=False):  # the catalogue's answer, stored as record() stores it
        if source != "openlibrary":
            return None
        _record(db, isbn, source, record)
        return record

    monkeypatch.setattr(isbn_lookup, "record", fetched)
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [cid]})  # the real ask and apply
    with session_scope() as db:
        item, comic = db.get(OrganizeItem, item_id), db.get(Comic, cid)
        assert comic.isbn_lookup == "found"
        assert _kind(db, item) == "comic" and item.format != "book"
        assert text_pdf.card(db, item, comic) == text_pdf.REASON_ISBN_COMIC
    # another file of that ISBN: its scan already reads the stored record, so scan and proposal agree
    other = _novel(_dump(libs, "Lea Fox - North Lights (2nd copy).pdf"), front="ISBN 978-0-306-40615-7")
    with session_scope() as db:
        comic, item = _propose(db, other)
        assert comic.format != "book" and _kind(db, item) == "comic"
