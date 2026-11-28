"""Pages of e-books (an EPUB novel was shown as "19 pages", which was its
chapter count, with the cover's pixels and "KB/page" as its quality). services/book_pages.py: the text length counted
when a file is read, the estimated pages in the payloads, the ``book_pages`` job for older rows, and the duplicate /
quality rules that compared the fake numbers. Made-up names only."""

import struct
import sys
import zipfile
from pathlib import Path

from app import jobs, main, settings_store
from app.api.common import comic_summary, quality_dict
from app.db import session_scope
from app.models import Comic
from app.services import book_pages, duplicates, quality
from app.services.books import read_book
from app.services.fulltext import STANDARD_PAGE
from sqlalchemy import select
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

LONG = "Zzpages słowo po słowie idzie tekst. " * 60  # ~2200 characters a chapter


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        self.failed.append(item_id)


def _epub(path: Path, chapters: int = 4, **kw) -> Path:
    return bookfiles.make_epub(path, kw.pop("title", "Zzpages Book"), ["Zzpages Writer"], texts=[LONG] * chapters, **kw)


def _recompress(path: Path, compression: int, encryption: int = 0) -> Path:
    """The fixture MOBI with another compression / encryption code in its PalmDOC header (its plain ASCII text is
    valid PalmDOC data: literals only)."""
    data = bytearray(path.read_bytes())
    rec0 = struct.unpack(">I", data[78:82])[0]
    struct.pack_into(">H", data, rec0, compression)
    struct.pack_into(">H", data, rec0 + 12, encryption)
    path.write_bytes(bytes(data))
    return path


# --- counting ---------------------------------------------------------------------------------------------------------

def test_text_is_counted_per_format(tmp_path):
    epub = read_book(_epub(tmp_path / "a.epub"))
    assert epub.page_count == len(epub.spine)  # still the chapters: the reader's index
    assert 4 * len(LONG.strip()) <= epub.text_chars <= 4 * len(LONG) + 400  # the four chapters (+ cover, contents)

    mobi = read_book(bookfiles.make_mobi(tmp_path / "a.mobi", "Zzpages", "Zzpages Writer"))
    expected = len("Zzpages") + len((bookfiles.LOREM * 4).strip())
    assert mobi.page_count == 1 and abs(mobi.text_chars - expected) <= 2  # markup stripped, not the header's length

    fb2 = bookfiles.make_fb2(tmp_path / "a.fb2", "Zzpages", [("Zz", "Writer")])
    body = 3 * len(bookfiles.LOREM * 3)
    assert body <= read_book(fb2).text_chars <= body + 60
    with zipfile.ZipFile(tmp_path / "a.fb2.zip", "w") as zf:
        zf.write(fb2, "a.fb2")
    assert read_book(tmp_path / "a.fb2.zip").text_chars == read_book(fb2).text_chars

    pdf = read_book(bookfiles.make_text_pdf(tmp_path / "a.pdf", ["one", "two"], title="Zzpages"))
    assert pdf.page_count == 2 and pdf.text_chars is None  # real pages: nothing to estimate


def test_palmdoc_records_are_decoded():
    assert book_pages._palmdoc(b"abc\x80\x18") == b"abcabc"  # a back reference: 3 bytes from 3 back
    assert book_pages._palmdoc(b"x\xe1") == b"x a"  # a space and a character in one byte
    assert book_pages._palmdoc(b"\x02\xc5\x82z") == b"\xc5\x82z"  # two bytes copied as they are ("ł")
    assert book_pages._palmdoc(b"ab\x80\x40") == b"ab"  # a reference before the start: a broken record, no crash
    # trailing entries: a multibyte overlap (flag bit 0) and one sized entry (bit 1)
    assert book_pages._trim(b"text" + b"\xc5" + b"\x01", 1) == b"text"
    assert book_pages._trim(b"text" + b"\x00" + b"zz\x83", 3) == b"text"  # the sized entry is the last one


def test_mobi_compressed_sampled_and_unreadable(tmp_path, monkeypatch):
    plain = bookfiles.make_mobi(tmp_path / "plain.mobi", "Zzpages", "W")
    exact = read_book(plain).text_chars
    assert read_book(_recompress(tmp_path / "plain.mobi", 2)).text_chars == exact  # PalmDOC compression
    # Huffman compression and DRM are not decoded: no estimate rather than a wrong one
    assert read_book(_recompress(tmp_path / "plain.mobi", 17480)).text_chars == 0
    assert read_book(_recompress(tmp_path / "plain.mobi", 2, encryption=2)).text_chars == 0

    # a long book: only some records are decoded, the header's length is scaled by their share of text
    monkeypatch.setattr(bookfiles, "LOREM", "słowo po słowie idzie " * 6000)
    long = bookfiles.make_mobi(tmp_path / "long.mobi", "Zzpages", "W")
    whole = read_book(long).text_chars
    assert whole > 100_000
    monkeypatch.setattr(book_pages, "MOBI_SAMPLE", 5)
    assert abs(read_book(long).text_chars - whole) <= 0.03 * whole


def test_encrypted_epub_has_no_estimate(tmp_path):
    path = _epub(tmp_path / "drm.epub")
    with zipfile.ZipFile(path) as zf:
        chapter = next(n for n in zf.namelist() if "chapter" in n.lower() or "ch" in Path(n).name.lower())
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("META-INF/encryption.xml", f'<encryption><CipherReference URI="{chapter}"/></encryption>')
    assert read_book(path).text_chars == 0


# --- what the numbers mean ----------------------------------------------------------------------------------------------

def _row(ext: str, pages: int, chars: int | None = None, **kw) -> Comic:
    return Comic(file_ext=ext, file_name=f"Zzpages{ext}", page_count=pages, text_chars=chars, format="book",
                 file_size=kw.pop("size", 1000), **kw)


def test_estimate_and_kind():
    novel = _row(".epub", 19, 540_000)
    assert book_pages.facts(novel) == {"pages_kind": "chapters", "est_pages": 300}
    assert book_pages.facts(_row(".epub", 19)) == {"pages_kind": "chapters", "est_pages": None}  # not counted yet
    assert book_pages.facts(_row(".epub", 19, 0)) == {"pages_kind": "chapters", "est_pages": None}  # nothing usable
    assert book_pages.facts(_row(".mobi", 1, STANDARD_PAGE * 120)) == {"pages_kind": "none", "est_pages": 120}
    assert book_pages.facts(_row(".azw3", 1)) == {"pages_kind": "none", "est_pages": None}
    assert book_pages.facts(_row(".fb2.zip", 1, 900)) == {"pages_kind": "none", "est_pages": 1}
    # real pages stay what they are, whatever a stale text length says
    assert book_pages.facts(_row(".pdf", 329, 99_999)) == {"pages_kind": "pages", "est_pages": None}
    assert book_pages.facts(_row(".cbz", 24)) == {"pages_kind": "pages", "est_pages": None}
    # a picture book: 200 "chapters" of one image each with a caption: its chapters, no estimate
    assert book_pages.estimated_pages(_row(".epub", 200, 6000)) is None
    attachment = _row(".pdf", 0)
    attachment.format = "attachment"
    assert book_pages.kind_of(attachment) == "none"


def test_scan_stores_text_and_payloads_carry_the_estimate(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        folder = Path(lib.path) / "Zzpages Writer"
        epub = import_file(db, _epub(folder / "Zzpages Novel.epub", chapters=6, title="Zzpages Novel"))
        mobi = import_file(db, bookfiles.make_mobi(folder / "Zzpages Other.mobi", "Zzpages Other", "Zzpages Writer"))
        pdf = import_file(db, bookfiles.make_text_pdf(folder / "Zzpages Paged.pdf", ["a", "b", "c"], title="Zzpages P"))
        db.flush()
        assert epub.text_chars >= 6 * len(LONG.strip()) and epub.page_count >= 6
        summary = comic_summary(epub)
        assert summary["pages_kind"] == "chapters" and summary["page_count"] == epub.page_count
        assert summary["est_pages"] == round(epub.text_chars / STANDARD_PAGE) >= 7
        assert comic_summary(mobi)["pages_kind"] == "none" and comic_summary(mobi)["est_pages"] == 1
        assert comic_summary(pdf) | {} and comic_summary(pdf)["pages_kind"] == "pages"
        assert comic_summary(pdf)["est_pages"] is None and pdf.text_chars is None
        # never the cover's pixels or "KB per chapter" as an e-book's quality
        epub.cover_width, epub.cover_height = 480, 720
        assert quality_dict(epub) == {"width": None, "height": None, "bytes_per_page": None}
        assert quality_dict(mobi)["bytes_per_page"] is None
        pdf.cover_width, pdf.cover_height = 600, 900
        assert quality_dict(pdf)["width"] == 600 and quality_dict(pdf)["bytes_per_page"] == pdf.file_size // 3
        for c in (epub, mobi, pdf):
            c.missing = True


def test_library_sorts_e_books_by_estimated_pages(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        folder = Path(lib.path) / "Zzpages Sorter"
        many = import_file(db, _epub(folder / "Zzpages Many Chapters.epub", chapters=9, title="Zzpages Many"))
        long = import_file(db, _epub(folder / "Zzpages Long.epub", chapters=2, title="Zzpages Long"))
        db.flush()
        many.text_chars, long.text_chars = 4000, 900_000  # nine short chapters against two long ones
        db.flush()
        rows = list(db.scalars(select(Comic).where(Comic.id.in_([many.id, long.id]))
                               .order_by(book_pages.sort_expr().desc())))
        assert [c.id for c in rows] == [long.id, many.id]
        many.missing = long.missing = True


# --- the job for rows read by older versions ------------------------------------------------------------------------------

def test_backfill_job_counts_old_rows(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        folder = Path(lib.path) / "Zzpages Old"
        rows = [import_file(db, _epub(folder / "Zzpages Old One.epub", title="Zzpages Old One")),
                import_file(db, bookfiles.make_mobi(folder / "Zzpages Old Two.mobi", "Zzpages Old Two", "W")),
                import_file(db, _epub(folder / "Zzpages Old Gone.epub", title="Zzpages Old Gone")),
                import_file(db, _epub(folder / "Zzpages Old Trashed.epub", title="Zzpages Old Trashed")),
                import_file(db, bookfiles.make_mobi(folder / "Zzpages Old Huff.mobi", "Zzpages Old Huff", "W")),
                import_file(db, bookfiles.make_text_pdf(folder / "Zzpages Old Paged.pdf", ["a"], title="Zz"))]
        db.flush()
        one, two, gone, trashed, huff, pdf = [c.id for c in rows]
        expected = {one: rows[0].text_chars, two: rows[1].text_chars}
        assert all(expected.values())
        for c in rows:
            c.text_chars = None  # as a row read before this version
        rows[3].trashed = True
        Path(rows[2].path).unlink()  # the file is gone, the row does not know yet
        _recompress(Path(rows[4].path), 17480)
        rows[4].file_size, rows[4].file_mtime = Path(rows[4].path).stat().st_size, Path(rows[4].path).stat().st_mtime
    with session_scope() as db:
        pending = book_pages.pending_ids(db)
        assert {one, two, gone, huff} <= set(pending) and not {trashed, pdf} & set(pending)

    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, params=None, **k: queued.append((t, params)) or 1)
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [d for d in done if d != book_pages.STARTUP_KEY])
    assert book_pages.queue_once() == 1 and book_pages.queue_once() is None  # once, remembered
    assert [t for t, _ in queued] == ["book_pages"] and {one, two, gone, huff} <= set(queued[0][1]["comic_ids"])
    assert "book_pages" in jobs.AUTO_RESUME and "book_pages" not in jobs.FILE_CHANGING
    assert jobs.tier_for("book_pages") == jobs.TIER_BACKGROUND and jobs.lane_of("book_pages") == jobs.lane_of("pdf_recount")

    ctx = Ctx()
    out = jobs.HANDLERS["book_pages"](ctx, {"comic_ids": [one, two, gone, trashed, huff, pdf]})
    assert out == "Counted the text of 2 e-book(s), 1 without countable text"
    assert ctx.failed == [gone]  # a missing file stops nothing and is said
    with session_scope() as db:
        got = {i: db.get(Comic, i).text_chars for i in (one, two, gone, trashed, huff, pdf)}
        assert got == {**expected, gone: None, trashed: None, huff: 0, pdf: None}
        assert huff not in book_pages.pending_ids(db)  # counted, nothing usable: not asked again
        # a second run reads nothing more for the rows already counted
        assert jobs.HANDLERS["book_pages"](Ctx(), {"comic_ids": [one, two, huff]}).startswith("Counted the text of 0")
        for i in (one, two, gone, trashed, huff, pdf):
            db.get(Comic, i).missing = True


def test_main_queues_the_job_at_startup():
    import inspect

    assert "book_pages.queue_once()" in inspect.getsource(main)


# --- duplicates and "best quality" never use the fake numbers -------------------------------------------------------------

def test_similar_cover_never_compares_chapters_with_pages():
    alike = duplicates._pages_alike
    assert alike(_row(".cbz", 24), _row(".cbz", 25)) and not alike(_row(".cbz", 24), _row(".cbz", 30))  # as before
    # an EPUB with 19 chapters against a PDF with 20 pages: two formats, never "about as long"
    assert not alike(_row(".epub", 19, 540_000), _row(".pdf", 20))
    assert not alike(_row(".epub", 19), _row(".pdf", 20))
    # a MOBI's "1 page" against anything
    assert not alike(_row(".mobi", 1), _row(".pdf", 1)) and not alike(_row(".mobi", 1), _row(".epub", 1))
    # two MOBI files, an estimate missing: nothing to compare, the check is skipped (the cover decides, as before)
    assert alike(_row(".mobi", 1, 540_000), _row(".mobi", 1)) and alike(_row(".mobi", 1), _row(".prc", 1))
    assert not alike(_row(".mobi", 1, 540_000), _row(".mobi", 1, 270_000))
    # two e-books by their text: the same chapters with half the text is another file
    assert alike(_row(".epub", 19, 540_000), _row(".epub", 30, 545_000))
    assert not alike(_row(".epub", 19, 540_000), _row(".epub", 19, 270_000))
    assert not alike(_row(".mobi", 1, 540_000), _row(".epub", 19, 545_000))  # another format, never a copy
    assert alike(_row(".kepub", 21, 540_000), _row(".epub", 19, 545_000))  # one family
    assert alike(_row(".epub", 19), _row(".epub", 20))  # no estimate yet on either: two EPUBs by chapters, as before


def test_best_quality_ignores_chapters_and_cover_pixels():
    def epub(i, chapters, chars, size, cover=(480, 720)):
        c = _row(".epub", chapters, chars, size=size)
        c.id, c.cover_width, c.cover_height = i, *cover
        return c

    # more chapters and a larger cover picture no longer win: the same text, so only the file size is left
    a, b = epub(1, 60, 540_000, 900), epub(2, 19, 541_000, 1000, cover=(1600, 2400))
    marks = quality.best_of([a, b])
    assert marks[2]["best"] and marks[2]["quality_reason"] == [quality.LARGEST] and not marks[1]["lower_quality"]
    # a copy with half the text is the lower one, and the reason says text, not pages
    c = epub(3, 19, 270_000, 5000)
    marks = quality.best_of([a, c])
    assert marks[1]["best"] and marks[1]["quality_reason"] == [quality.MOST_TEXT] and marks[3]["lower_quality"]
    # an estimate missing on one side: completeness unknown, the chapter counts decide nothing
    d = epub(4, 5, None, 800)
    marks = quality.best_of([a, d])
    assert marks[1]["best"] and marks[1]["quality_reason"] == [quality.LARGEST]
    # a PDF's real pages never compare with an EPUB's estimate, nor its page resolution with a cover
    pdf = _row(".pdf", 20, size=700)
    pdf.id, pdf.cover_width, pdf.cover_height = 5, 2000, 3000
    marks = quality.best_of([a, pdf])
    assert marks[1]["best"] and marks[1]["quality_reason"] == [quality.LARGEST] and not marks[5]["lower_quality"]
    # comics are untouched: more pages wins
    x, y = _row(".cbz", 100, size=10), _row(".cbz", 60, size=99)
    x.id, y.id, x.format, y.format = 6, 7, "tpb", "tpb"
    assert quality.best_of([x, y])[6]["quality_reason"][0] == quality.MOST_PAGES
