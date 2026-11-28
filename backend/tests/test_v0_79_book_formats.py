"""0.79: two formats of one Dump book (same file name, EPUB + PDF) must not get different names
from their own metadata (". " vs " - ", casing), or the card and the destination folder differ. They share one
name: the owner's, else the EPUB's metadata title, else the better casing, the PDF last."""

import sys
from pathlib import Path

from PIL import Image

from app.db import session_scope
from app.services import organizer
from app.services.dump_books import name_lead
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

STEM = "zqgospoda-nad-zatoka-najlepsze-opowiesci-jan-zorn-ebookpoint"
EPUB_TITLE = "Zqgospoda nad zatoką. Najlepsze opowieści z morskich brzegów"
PDF_TITLE = "Zqgospoda Nad Zatoką - najlepsze opowieści z morskich brzegów"


def _pdf(path: Path, title: str, author: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (300, 420), (200, 200, 200)).save(path, "PDF", title=title, author=author)
    return path


def _pair(db, libs, stem=STEM, epub_title=EPUB_TITLE, pdf_title=PDF_TITLE, author="Jan Zorn"):  # noqa: F811
    _books_lib(db, libs)
    e = bookfiles.make_epub(libs / "Dump" / "Books" / f"{stem}.epub", epub_title, [author], language="pl")
    p = _pdf(libs / "Dump" / "Books" / f"{stem}.pdf", pdf_title, author)
    cp = import_file(db, p)  # the PDF first: the order must not matter
    ce = import_file(db, e)
    assert (ce.title, cp.title) == (epub_title, pdf_title)  # each file's own metadata
    ip = organizer.propose(db, cp)
    ie = organizer.propose(db, ce)
    db.flush()
    return ce, ie, cp, ip


def test_two_formats_of_one_dump_book_share_the_epub_name_and_folder(libs):  # noqa: F811
    with session_scope() as db:
        ce, ie, cp, ip = _pair(db, libs)
        organizer.propose(db, cp)  # proposed again after the EPUB was: the same answer
        for item in (ie, ip):
            assert (item.title, item.series) == (EPUB_TITLE, EPUB_TITLE)
        assert Path(ie.dest_path).parent == Path(ip.dest_path).parent
        assert Path(ie.dest_path).parent.name == EPUB_TITLE
        db.commit()
        # accepting the PDF first still names the book as the EPUB does; the EPUB joins it as another format
        organizer.apply_item(db, ip)
        db.commit()
        db.refresh(ie)
        organizer.apply_item(db, ie)
        db.commit()
        db.refresh(ce)
        db.refresh(cp)
        assert Path(ce.path).parent == Path(cp.path).parent and Path(ce.path).parent.name == EPUB_TITLE
        assert {ce.book_id, cp.book_id} - {None} == {cp.id} or {ce.book_id, cp.book_id} - {None} == {ce.id}


def test_the_owners_name_on_one_format_wins(libs):  # noqa: F811
    with session_scope() as db:
        ce, ie, cp, ip = _pair(db, libs, "zqlatarnia-nocy-ewa-zorn-ebookpoint", "Zqlatarnia nocy. Opowieści",
                               "Zqlatarnia Nocy - opowieści", "Ewa Zorn")
        organizer.update_item(db, ip, {"title": "Zqlatarnia nocy", "series": "Zqlatarnia nocy"})
        db.flush()
        assert (ie.title, ie.series) == ("Zqlatarnia nocy",) * 2  # the EPUB follows the owner's PDF name
        assert Path(ie.dest_path).parent == Path(ip.dest_path).parent
        # an owner's own edit on the EPUB stays its own
        organizer.update_item(db, ie, {"title": "Zq własny tytuł"})
        db.flush()
        organizer.propose(db, ce)
        assert ie.title == "Zq własny tytuł"


def test_name_lead_order():
    from app.models import Comic

    epub = Comic(id=1, file_ext=".epub", meta_source="epub", title="Zq tytuł. Podtytuł")
    pdf = Comic(id=2, file_ext=".pdf", meta_source="pdf", title="Zq Tytuł - podtytuł")
    mobi = Comic(id=3, file_ext=".mobi", meta_source="mobi", title="ZQ TYTUŁ")
    assert name_lead(pdf, None, [(epub, None), (mobi, None)])[0] is epub
    assert name_lead(pdf, None, [(mobi, None)])[0] is pdf  # better casing beats the format order
    mobi.title = "Zq Tytuł"
    assert name_lead(pdf, None, [(mobi, None)])[0] is mobi  # the PDF last
    pdf.locked_fields_json = '["title"]'
    assert name_lead(pdf, None, [(epub, None)])[0] is pdf  # a locked (owner's) name first
