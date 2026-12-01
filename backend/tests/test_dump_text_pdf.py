"""1.3: a lone PDF in the Dump with a real text layer is proposed as a book (services/text_pdf.py), a scanned PDF
(pictures only) stays a comic; the hint folders, magazine names and the user's library choice come first, and files
in libraries are never sampled. All files are generated here with invented names."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.db import session_scope
from app.models import KIND_MAGAZINE, Comic, Library
from app.services import organizer, text_pdf
from app.services.archive import PdfContainer
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

LINE = "The quiet harbour town woke slowly under a pale and patient sky."  # 64 characters


def _pdf(path: Path, pages: list[tuple[int, int]]) -> Path:
    """A PDF with, per page, (lines of text, image objects drawn): a real text layer (Helvetica) and tiny
    grey image XObjects."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    font_id, image_id = 3, 4
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objs.append(b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
                b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream")
    kids = []
    for lines, images in pages:
        ops = []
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


def _novel(path: Path, lines: int = 20, images: int = 0) -> Path:
    """A book exported to PDF: a cover and thin front matter, then full pages of text."""
    return _pdf(path, [(0, 1), (1, 0), (2, 0), (0, 0)] + [(lines, images)] * 12)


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
    (1500, text_pdf.IMAGE_HEAVY_PAGE, "Plain Name.pdf", False),  # pictures on every page: magazine-like
    (0, 1, "Plain Name.pdf", False),  # a scanned comic
    (500, 0, "Jane Doe - A Quiet Book.pdf", True),  # borderline, the name reads "Author - Title"
    (500, 0, "Plain Name.pdf", False),
    (text_pdf.NAMED_PAGE_CHARS - 1, 0, "Jane Doe - A Quiet Book.pdf", False),
    (1500, 0, "Northwind Weekly nr 12 (2023).pdf", False),  # a magazine issue's name
    (None, None, "Plain Name.pdf", False),  # not sampled: as before
])
def test_reads_as_book(chars, images, name, book):
    assert text_pdf.reads_as_book(chars, images, name) is book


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
        assert text_pdf.card(db, item, comic) == text_pdf.REASON
        from app.api.manage import _item_dict

        assert _item_dict(item, comic, db)["book_reason"] == "text_pdf"


def test_a_scanned_pdf_stays_a_comic(libs):  # noqa: F811
    path = _scanned(_dump(libs, "Starfall Rangers 003 (2021).pdf"))
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.pdf_page_chars == 0
        assert comic.format != "book"
        assert _kind(db, item) == "comic"
        assert text_pdf.card(db, item, comic) is None


def test_a_text_pdf_with_pictures_on_every_page_is_no_book(libs):  # noqa: F811
    path = _novel(_dump(libs, "Garden Light Collection.pdf"), images=text_pdf.IMAGE_HEAVY_PAGE + 1)
    with session_scope() as db:
        comic, item = _propose(db, path)
        assert comic.pdf_page_images >= text_pdf.IMAGE_HEAVY_PAGE
        assert _kind(db, item) != "book" and comic.format != "book"


def test_a_magazine_name_still_goes_to_magazines(libs):  # noqa: F811
    from tests.test_magazines import _mag_lib

    path = _novel(_dump(libs, "Northwind Weekly nr 12 (2023).pdf"))
    with session_scope() as db:
        _mag_lib(db, libs)
        comic, item = _propose(db, path)
        assert _kind(db, item) == KIND_MAGAZINE
        assert text_pdf.card(db, item, comic) is None


def test_hint_folders_and_artbook_words_come_first(libs):  # noqa: F811
    in_comics = _novel(_dump(libs, "Comics/Lantern Keepers 001 (2020).pdf"))
    artbook = _novel(_dump(libs, "The Art of Lantern Keepers.pdf"))
    with session_scope() as db:
        comic, item = _propose(db, in_comics)
        assert comic.pdf_page_chars is None  # Dump/Comics decided it: not sampled
        assert _kind(db, item) == "comic" and comic.format != "book"
        comic, _item = _propose(db, artbook)
        assert comic.pdf_page_chars is None and text_pdf.card(db, _item, comic) is None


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
        assert not text_pdf.scanned_as_book(comic.library, moved, comic)
        assert db.scalar(select(Comic).where(Comic.path == str(moved))) is not None
