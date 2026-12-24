"""ISBNs out of whole files: EPUB, MOBI and PDF readers, and what of their finds an item takes (``services/isbn.py``).
Every title, name and number here is made up."""

import struct
import sys
import time
from pathlib import Path

import pytest

from app.db import session_scope
from app.models import Comic, ContentsText
from app.services import book_pages, contents_text, isbn
from app.services.books import BookError, BookInfo, read_book, read_mobi
from app.services.isbn_pages import Own
from tests.test_file_safety_0_26 import _books_lib
from tests.test_isbn_pages import make
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
from tests.test_v0_31_isbn import _cbz, _comics_lib, _pdf_with_text

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

OWN, EBOOK, OTHER, THIRD = (make(n) for n in ("978123400101", "978123400102", "978123400103", "978123400104"))
IMPRINT = (f"© 2021 Moonlit Press. All rights reserved. First edition. Printed in Italy. ISBN {OWN} (paperback) "
           f"ISBN {EBOOK} (ebook)")
ADVERT = f"Also available from Moonlit Press: The Quiet Tide, ISBN {OTHER}. Night Harbor, ISBN {THIRD}."
EN_STORY = "The rain was over and the old man went down to the harbor to look for his boat, but it was not there. "
PL_STORY = "Deszcz przestał padać i stary człowiek zszedł do portu, żeby poszukać swojej łodzi, ale już jej tam nie było. "


# --- MOBI -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    IMPRINT + EN_STORY * 2000,  # the copyright page at the beginning
    EN_STORY * 2000 + IMPRINT,  # ... and at the end
    EN_STORY * 10 + ADVERT + EN_STORY * 2000 + IMPRINT,
])
def test_a_mobi_is_read_at_both_ends(tmp_path, body):
    info = read_mobi(bookfiles.make_mobi(tmp_path / "Tide.mobi", "The Tide", "Dana Quill", body=body))
    assert info.printed.isbns == (OWN, EBOOK) and info.printed.sure
    assert info.text_language == "en"
    assert isbn.book_candidates(".mobi", info, None) == [(OWN, "mobi"), (EBOOK, "mobi")]


def test_the_language_of_a_mobis_text(tmp_path):
    def of(body):
        return read_mobi(bookfiles.make_mobi(tmp_path / "T.mobi", "T", "D. Quill", body=body)).text_language

    assert of(PL_STORY * 3000) == "pl"  # more records than are read
    # a short copyright page in another language does not decide
    assert of("All rights reserved and no part of this book may be used in any form. " * 20 + PL_STORY * 1500) == "pl"
    assert of("short") is None


def test_a_mobis_metadata_goes_before_its_pages(tmp_path):
    info = read_mobi(bookfiles.make_mobi(tmp_path / "Tide.mobi", "The Tide", "Dana Quill", isbn=THIRD, body=IMPRINT))
    # beside a known number the print edition's comes first
    assert isbn.book_candidates(".mobi", info, None) == [(THIRD, "mobi"), (OWN, "mobi"), (EBOOK, "mobi")]


def test_a_mobi_is_never_read_whole(tmp_path):
    path = bookfiles.make_mobi(tmp_path / "Long.mobi", "Long", "Dana Quill", body=EN_STORY * 60_000)  # ~6 MB
    read = []

    class Counting:
        def __init__(self, fh):
            self.fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.fh.close()

        def __getattr__(self, name):
            return getattr(self.fh, name)

        def read(self, n=-1):
            data = self.fh.read(n)
            read.append(len(data))
            return data

    from app.services import books

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(books, "open", lambda p, mode: Counting(open(p, mode)), raising=False)
        info = read_mobi(path)
    assert sum(read) < 1_000_000 < path.stat().st_size
    assert info.text_language == "en" and 5_000_000 < info.text_chars < 7_000_000


def test_a_damaged_mobi(tmp_path):
    good = bookfiles.make_mobi(tmp_path / "Good.mobi", "Good", "Dana Quill", body=IMPRINT + EN_STORY * 200).read_bytes()
    count = struct.unpack(">H", good[76:78])[0]
    path = tmp_path / "Bad.mobi"

    def read(data: bytes) -> BookInfo:
        path.write_bytes(data)
        return read_mobi(path)

    for cut in (0, 60, 77, 80, 78 + 8 * (count - 1)):  # the header or the record table is not all there
        with pytest.raises(BookError):
            read(good[:cut])
    for cut in range(78 + 8 * count, len(good), 997):  # anywhere behind it: what is there, or a BookError, never a crash
        try:
            read(good[:cut])
        except BookError:
            pass
    second = 78 + 8
    for offset in (0xFFFFFFFF, len(good) * 2):  # a text record that lies elsewhere
        info = read(good[:second] + struct.pack(">I", offset) + good[second + 4:])
        assert info.title == "Good"
    with pytest.raises(BookError):  # ... before the header, which has no length then
        read(good[:second] + struct.pack(">I", 0) + good[second + 4:])
    # a header that claims more text records than the file has
    rec0 = struct.unpack(">I", good[78:82])[0]
    info = read(good[:rec0 + 8] + struct.pack(">H", 60_000) + good[rec0 + 10:])
    assert info.title == "Good" and info.text_chars == 0 and info.printed == Own() and info.text_language is None


def test_a_huge_record_is_cut(tmp_path):
    good = bookfiles.make_mobi(tmp_path / "Good.mobi", "Good", "Dana Quill", body=EN_STORY).read_bytes()
    path = tmp_path / "Huge.mobi"
    path.write_bytes(good)
    with open(path, "ab") as fh:
        fh.truncate(200 * 1024 * 1024)  # sparse: the last record runs to the end of the file
    began = time.process_time()
    assert read_mobi(path).title == "Good"
    assert time.process_time() - began < 2
    path.unlink()


def test_a_text_record_that_expands_stays_small():
    # PalmDoc back references: 2 bytes give 10, so one record of the largest size stays bounded too
    record = b"ab" + b"\x80\x17" * 500_000
    rec0 = struct.pack(">HHIHHHH", 2, 0, 4096, 1, 4096, 0, 0) + b"\0" * 8
    text = book_pages.mobi_text(lambda i: record, rec0, 3)
    assert len(text.ends) == 1 and len(text.ends[0]) <= book_pages.MOBI_RECORD_TEXT


# --- EPUB and PDF ---------------------------------------------------------------------------------------------------

def test_an_epubs_imprint_in_the_middle(tmp_path):
    chapters = [EN_STORY * 30] * 9
    path = bookfiles.make_epub(tmp_path / "Tide.epub", "The Tide", ["Dana Quill"],
                               texts=[ADVERT, *chapters, IMPRINT, *chapters])
    info = read_book(path)
    assert info.printed.isbns == (OWN, EBOOK) and info.printed.others == {OTHER, THIRD}


@pytest.mark.parametrize("page", [0, 6, 9, 22, 29])
def test_a_pdfs_imprint_on_its_first_or_last_pages(tmp_path, page):
    pages = [["A story."]] * 30
    pages[page] = ["(c) 2021 Moonlit Press. All rights reserved.", "First edition. Printed in Italy.", f"ISBN {OWN}"]
    meta, printed = isbn.pdf(_pdf_with_text(tmp_path / f"p{page}.pdf", pages))
    assert (meta, printed.isbns, printed.sure) == ([], (OWN,), True)


def test_a_pdfs_advert_page(tmp_path):
    pages = [["A story."], ["Also available:", f"The Quiet Tide, ISBN {OTHER}"]]
    assert isbn.pdf(_pdf_with_text(tmp_path / "ad.pdf", pages)) == ([], Own((), frozenset({OTHER})))


def test_a_hostile_xmp_packet(tmp_path):
    good = f"<x:xmpmeta><prism:isbn>{OWN}</prism:isbn></x:xmpmeta>".encode()
    path = tmp_path / "x.pdf"
    path.write_bytes(b"%PDF-1.4 " + good)
    assert isbn._xmp_isbns(path) == [OWN]
    for data in (b"<x:xmpmeta" * 90_000, b"<x:xmpmeta>" + b"<isbn" * 180_000 + b"</x:xmpmeta>",
                 b"<x:xmpmeta>" + b"isbn " * 180_000 + b"</x:xmpmeta>", b"<x:xmpmeta>" + b"isbn:" * 180_000 + b"</x:xmpmeta>"):
        path.write_bytes(data)
        began = time.process_time()
        assert isbn._xmp_isbns(path) == []
        assert time.process_time() - began < 3


# --- what an item takes ---------------------------------------------------------------------------------------------

def test_the_metadata_of_every_format_goes_before_a_page_of_any(libs):  # noqa: F811
    with session_scope() as db:
        folder = Path(_books_lib(db, libs).path) / "Dana Quill" / "Zq Tide Reader"
        epub = import_file(db, bookfiles.make_epub(folder / "Zq Tide Reader.epub", "Zq Tide Reader", ["Dana Quill"],
                                                   texts=[f"A tale. ISBN {OTHER}", EN_STORY]))
        mobi = import_file(db, bookfiles.make_mobi(folder / "Zq Tide Reader.mobi", "Zq Tide Reader", "Dana Quill",
                                                   isbn=OWN, body=ADVERT))
        if mobi.book_id != epub.id:
            mobi.book_id, mobi.file_role = epub.id, "format"
            db.flush()
        found, others = isbn.read_file(db, epub)
        # the number on a page without an imprint is not taken beside one the metadata gives
        assert found == [(OWN, "mobi")] and others == {OTHER, THIRD}
        db.rollback()


def test_advert_numbers_leave_the_alternates():
    comic = Comic(isbn=OTHER, isbn_source="indicia", isbn_alternates=f'["{THIRD}"]')
    assert isbn.apply(comic, [(OWN, "indicia"), (EBOOK, "indicia")], others={OTHER, THIRD})
    assert (comic.isbn, isbn.alternates(comic)) == (OWN, [EBOOK])
    # nothing better read: it goes all the same; one that no advert shows stays, and so does the AI's or the user's pick
    comic = Comic(isbn=OTHER, isbn_source="indicia")
    assert isbn.apply(comic, [], others={OTHER}) and (comic.isbn, comic.isbn_source) == (None, None)
    comic = Comic(isbn=OTHER, isbn_source="indicia")
    assert not isbn.apply(comic, [], others={THIRD}) and comic.isbn == OTHER
    comic = Comic(isbn=OTHER, isbn_source="ai")
    assert not isbn.apply(comic, [], others={OTHER}) and comic.isbn == OTHER
    comic = Comic(isbn=THIRD, isbn_source="indicia")
    assert isbn.apply(comic, [(OWN, "indicia")], others={OTHER}) and isbn.alternates(comic) == [THIRD]
    # the user's own number stays whatever the pages say
    comic = Comic(isbn=OTHER, isbn_source="manual", locked_fields_json='["isbn"]')
    assert not isbn.apply(comic, [(OWN, "indicia")], others={OTHER}) and comic.isbn == OTHER


def test_the_evidence_for_the_ai_is_without_adverts(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, _cbz(Path(_comics_lib(db).path) / "Zq Evidence" / "Zq Evidence v01 (2021) (TPB).cbz"))
        contents_text.keep(db, comic, [ADVERT, IMPRINT])
        db.flush()
        assert isbn.page_texts(comic) == [ADVERT, IMPRINT]
        assert isbn.evidence(comic) == [OWN, EBOOK] and isbn.accept_ai(comic, OTHER) is None
        isbn.set_by_owner(comic, OTHER)  # the user's own word counts
        assert isbn.evidence(comic)[0] == OTHER
        db.delete(db.get(ContentsText, comic.id))
        db.rollback()


def test_the_page_texts_of_a_collected_edition():
    comic = Comic(number="2", number_value=2.0)
    page = (f"© 2021 Moonlit Press. All rights reserved. First printing. Vol. 1 ISBN {OWN} Vol. 2 ISBN {OTHER} "
            f"Vol. 3 ISBN {THIRD}")
    assert isbn.apply_indicia(comic, ["Chapter one", page]) and (comic.isbn, comic.isbn_source) == (OTHER, "indicia")
    comic = Comic(isbn=THIRD, isbn_source="comicinfo")
    assert isbn.apply_indicia(comic, [IMPRINT]) and (comic.isbn, isbn.alternates(comic)) == (THIRD, [OWN, EBOOK])
    assert not isbn.apply_indicia(Comic(), [ADVERT])


def test_a_new_number_on_an_item_no_catalogue_knew_is_asked():
    comic = Comic(isbn=OWN, isbn_source="indicia", isbn_lookup="none")
    assert isbn.apply(comic, [(OWN, "indicia")]) is False and comic.isbn_lookup == "none"
    assert isbn.apply(comic, [(OWN, "indicia"), (EBOOK, "indicia")]) and comic.isbn_lookup is None
