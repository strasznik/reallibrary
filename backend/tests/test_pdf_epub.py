"""1.4: an EPUB copy of a book's PDF (services/pdf_text.py, pdf_reflow.py, epub_writer.py, pdf_epub.py).

Every PDF here is typeset by scripts/layoutpdf.py from invented text (justified lines, indents, hyphenated words,
running headers, page numbers, footnotes, a figure, a cover), so each reflow step is checked on a file shaped like a
printed book, and the whole job on a Books library: the new EPUB is another format of the book, the PDF stays as it
was, an existing EPUB makes the copy a quality version, a scan is refused, "Stop" leaves nothing behind.
"""

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.models import ROLE_FORMAT, Comic, Job, Library
from app.services import epub_writer, pdf_epub, pdf_reflow, pdf_text
from tests.test_file_safety_0_26 import H, _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402
import layoutpdf  # noqa: E402

TITLE = "Zqkronika lasu"
AUTHOR = "Ada Zorn"


def chapters(n: int = 3, *, notes: bool = True, figure: bool = True) -> list[dict]:
    out = []
    for c in range(n):
        paras = [layoutpdf.filler(c * 10 + k, 5) for k in range(6)]
        paras[1] += " Nad bramą wisiał biało-czerwony sztandar" + ("[1]" if notes else "") + " i nic więcej."
        paras[2] += " Wyjechali do Bielsko-Biała jeszcze tej nocy, a _nikt nie wiedział dlaczego_ tak się stało."
        paras.insert(3, "***")
        if figure and c == 1:
            paras.insert(2, {"figure": "Rycina 1. Mapa okolicy"})
        out.append({"heading": f"Rozdział {c + 1}", "subtitle": f"Zqczęść {c + 1}", "paragraphs": paras,
                    "notes": {"1": f"Przypis numer {c + 1} do tego rozdziału."} if notes else {}})
    return out


def make_book(path: Path, **kw) -> Path:
    return layoutpdf.typeset_book(path, title=TITLE, author=AUTHOR, chapters=chapters(**kw))


def pages_of(path: Path, work: Path) -> list:
    import pypdfium2 as pdfium

    (work / "pictures").mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(path))
    try:
        return [pdf_text.page_text(pdf, i, work / "pictures") for i in range(len(pdf))]
    finally:
        pdf.close()


def plain(doc) -> str:
    return "\n".join(b.text for b in doc.blocks)


@pytest.fixture(scope="module")
def book_doc(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pdfepub")
    pdf = make_book(tmp / "book.pdf")
    pages = pages_of(pdf, tmp)
    doc = pdf_epub.build(pages, TITLE)
    return doc, tmp


# --- the page text ---------------------------------------------------------------------------------------------------

def test_lines_keep_polish_letters_styles_and_raised_note_markers(tmp_path):
    pages = pages_of(make_book(tmp_path / "b.pdf"), tmp_path)
    lines = [ln for p in pages for ln in p.lines]
    text = "\n".join(ln.text for ln in lines)
    assert "Rozdział 1" in text and "ścieżka" in text and "źródło" not in text
    heading = next(ln for ln in lines if ln.text.startswith("Rozdział 1"))
    assert heading.size > 15 and all(s.bold for s in heading.spans)
    assert any(s.italic and "nikt nie wiedział" in s.text for ln in lines for s in ln.spans)
    marker = next(s for ln in lines for s in ln.spans if s.sup)
    assert marker.text.strip() == "1"
    assert any(ln.hyphen for ln in lines), "PDFium marks the hyphens at the line ends"
    assert pdf_text.is_cover_page(pages[0]) and pages[0].pictures


def test_font_names_give_bold_and_italic():
    assert pdf_text.style_of("ABCDEF+MinionPro-BoldIt") == (True, True)
    assert pdf_text.style_of("Times-Italic") == (False, True)
    assert pdf_text.style_of("Helvetica-Bold") == (True, False)
    assert pdf_text.style_of("GaramondIt") == (False, True)
    assert pdf_text.style_of("Times-Roman") == (False, False)
    assert pdf_text.style_of("Explicit") == (False, False)
    assert pdf_text.style_of("Anything", flags=pdf_text.FLAG_ITALIC) == (False, True)
    assert pdf_text.style_of("Anything", weight=700) == (True, False)


# --- the reflow steps ------------------------------------------------------------------------------------------------

def test_running_headers_and_page_numbers_are_dropped(book_doc):
    doc, _ = book_doc
    texts = [b.text for b in doc.blocks]
    assert not any(t.strip().isdigit() for t in texts), "no page number is left as a paragraph"
    body = " ".join(texts)
    # the running header (the book's title on even pages, the chapter on odd ones) is not in the text
    assert TITLE not in body.replace(f"{TITLE}. {AUTHOR}", "")
    assert sum(1 for b in doc.blocks if b.kind == "h" and b.text.startswith("Rozdział")) == 3
    assert doc.stats["running_lines"] >= 3


def test_words_cut_at_a_line_end_are_joined_and_real_hyphens_stay(book_doc):
    doc, _ = book_doc
    text = plain(doc)
    assert not re.search(r"\w- \w", text) and not re.search(r"[a-ząćęłńóśźż]-[a-ząćęłńóśźż]{1,3}\b", text.replace(
        "biało-czerwony", ""))
    for word in ("przeprowadzka", "niespodziewanie", "odpowiedzialność", "przygotowanie"):
        assert word in text.casefold()
    assert "biało-czerwony" in text
    assert "Bielsko-Biała" in text


def test_keep_hyphen_rules():
    from collections import Counter

    words = Counter({"przygotowanie": 3, "biało": 1, "czerwony": 2, "polsko": 1, "niemiecki": 1, "na": 9,
                     "prawdę": 1, "naprawdę": 2})
    hyph = Counter({"biało-czerwony": 2})
    assert pdf_reflow.keep_hyphen("przygo", "towanie", words, hyph) is False
    assert pdf_reflow.keep_hyphen("biało", "czerwony", words, hyph) is True
    assert pdf_reflow.keep_hyphen("polsko", "niemiecki", words, hyph) is True  # both words of the book, "-o"
    assert pdf_reflow.keep_hyphen("na", "prawdę", words, hyph) is False  # the joined word is the book's
    assert pdf_reflow.keep_hyphen("Bielsko", "Biała", words, hyph) is True
    assert pdf_reflow.keep_hyphen("COVID", "19", words, hyph) is True
    assert pdf_reflow.keep_hyphen("zupeł", "nie", Counter(), Counter()) is False  # unknown: the typesetter cut it


def test_paragraphs_follow_indents_and_run_on_over_page_breaks(book_doc):
    doc, _ = book_doc
    paras = [b for b in doc.blocks if b.kind == "p"]
    # 6 paragraphs a chapter (one is the scene break's place), none cut at a page end in the middle of a sentence
    assert 15 <= len(paras) <= 20
    for p in paras:
        assert p.text.rstrip().endswith((".", "”", "?", "!")), p.text[-80:]
        assert p.text[0].isupper()
    assert sum(1 for b in doc.blocks if b.kind == "break") == 3


def test_chapters_join_their_two_heading_lines(book_doc):
    doc, _ = book_doc
    heads = [b for b in doc.blocks if b.kind == "h" and b.text.startswith("Rozdział")]
    assert [h.parts for h in heads] == [[f"Rozdział {n}", f"Zqczęść {n}"] for n in (1, 2, 3)]
    assert {h.level for h in heads} == {1}
    assert heads[0].text == "Rozdział 1. Zqczęść 1"


def test_footnotes_become_end_notes_with_their_references(book_doc):
    doc, _ = book_doc
    assert [n.marker for n in doc.notes] == ["1", "1", "1"]
    assert all(n.referenced for n in doc.notes)
    assert "Przypis numer 2 do tego rozdziału." in "".join(r.text for r in doc.notes[1].runs)
    refs = [r.note for b in doc.blocks for r in b.runs if r.note]
    assert refs == [1, 2, 3]
    assert "Przypis numer" not in plain(doc), "the notes left the page text"
    for b in doc.blocks:  # the raised marker hugs its word: "sztandar¹ i nic", no space before it
        for n, r in enumerate(b.runs):
            if r.note:
                assert b.runs[n - 1].text.endswith("sztandar") and b.runs[n + 1].text.startswith(" i nic")


def test_the_figure_stays_in_place_with_its_caption(book_doc):
    doc, tmp = book_doc
    figures = [b for b in doc.blocks if b.kind == "image"]
    assert len(figures) == 1
    fig = figures[0]
    assert "".join(r.text for r in fig.caption) == "Rycina 1. Mapa okolicy"
    assert (tmp / "pictures" / fig.image).is_file()
    i = doc.blocks.index(fig)
    assert doc.blocks[i - 1].kind == "p" and any(b.text.startswith("Rozdział 2") for b in doc.blocks[:i])


def test_italics_are_kept_where_the_font_says_so(book_doc):
    doc, _ = book_doc
    italic = [r.text for b in doc.blocks for r in b.runs if r.italic]
    assert any("nikt nie wiedział dlaczego" in t for t in italic)
    assert not any(r.bold for b in doc.blocks if b.kind == "p" for r in b.runs)


def test_block_paragraphs_without_indents_split_at_blank_lines(tmp_path):
    layout = layoutpdf.Layout(indents=False, header=False)
    pdf = layoutpdf.typeset_book(tmp_path / "b.pdf", title=TITLE, author=AUTHOR, layout=layout,
                                 chapters=chapters(1, notes=False, figure=False))
    doc = pdf_epub.build(pages_of(pdf, tmp_path), TITLE)
    assert sum(1 for b in doc.blocks if b.kind == "p") == 6


def test_a_book_without_headings_is_split_by_size(monkeypatch):
    blocks = [pdf_reflow.Block(kind="p", runs=[pdf_reflow.Run("x" * 1000)], id=i + 1) for i in range(30)]
    monkeypatch.setattr(epub_writer, "SPLIT_CHARS", 5000)
    files = epub_writer.split_files(pdf_reflow.Document(blocks, [], {}), "T")
    assert len(files) >= 5 and all(f.heading is None for f in files)


def _pages(tmp: Path, *pages: "layoutpdf.Page") -> list:
    return pages_of(layoutpdf.write_pdf(tmp / "p.pdf", list(pages)), tmp)


def _lines(page: "layoutpdf.Page", x: float, y: float, texts: list[str], size: float = 10.5, lead: float = 13.5,
           font: str = "R") -> float:
    for text in texts:
        page.text(x, y, font, size, text)
        y -= lead
    return y


def test_a_line_of_the_text_repeated_at_page_ends_is_no_footer(tmp_path):
    pages = []
    for n in range(4):
        page = layoutpdf.Page()
        page.text(50, 575, "I", 8.5, "Zqtytuł książki")  # the real running head: small, italic, apart
        y = _lines(page, 50, 545, [layoutpdf.filler(n * 3 + k, 1)[:62] for k in range(36)])
        assert y < 70  # the last line sits in the footer zone
        page.text(50, y, "R", 10.5, "— Tak, to prawda.")  # the last line of the text, the same on every page
        pages.append(page)
    doc = pdf_reflow.reflow(_pages(tmp_path, *pages))
    text = plain(doc)
    assert text.count("— Tak, to prawda.") == 4 and "Zqtytuł książki" not in text


def test_sentences_that_start_like_a_chapter_stay_in_their_paragraph(tmp_path):
    pages = []
    for n, start in enumerate(("Tom powiedział, że las ogień drzewo rzeczywistość miasto zamek słońce wędrowcy kamień",
                               "Część ludzi uciekła nad rzekę, a reszta czekała na brzegu do wieczora i dłużej",
                               "Part of the crowd went home before the rain came down over the old town square")):
        page = layoutpdf.Page()
        _lines(page, 50, 545, [start] + [layoutpdf.filler(n * 5 + k, 1)[:78].rstrip(".,") + " dalej" for k in range(20)])
        pages.append(page)
    doc = pdf_reflow.reflow(_pages(tmp_path, *pages))
    assert not [b.text for b in doc.blocks if b.kind == "h"]
    assert len([b for b in doc.blocks if b.kind == "p"]) == 1


def test_numbered_lines_that_are_no_contents_stay(tmp_path):
    page = layoutpdf.Page()
    page.text(50, 545, "SB", 14, "Zqkalendarium")
    _lines(page, 50, 510, [f"Wydarzenie numer {n} w dziejach miasta {1900 + n * 7}" for n in range(1, 12)])
    doc = pdf_reflow.reflow(_pages(tmp_path, page))
    assert "Wydarzenie numer 5" in plain(doc)


def test_two_columns_keep_their_reading_order(tmp_path):
    page = layoutpdf.Page(595, 842)
    left = [f"Lewa kolumna wiersz numer {n} ciągnie się dalej" for n in range(1, 21)]
    right = [f"Prawa kolumna wiersz numer {n} ciągnie się dalej" for n in range(1, 21)]
    _lines(page, 50, 760, left)
    _lines(page, 310, 760, right)
    doc = pdf_reflow.reflow(_pages(tmp_path, page))
    text = plain(doc)
    assert text.index("Lewa kolumna wiersz numer 20") < text.index("Prawa kolumna wiersz numer 1 ")


def test_a_printed_contents_page_goes(tmp_path):
    toc = layoutpdf.Page()
    toc.text(50, 520, "SB", 16, "Spis treści")
    _lines(toc, 50, 480, [f"Rozdział {n}. Zqtytuł numer {n}          {n * 12 + 5}" for n in range(1, 8)])
    body = layoutpdf.Page()
    body.text(50, 520, "SB", 19, "Rozdział 1")
    _lines(body, 50, 480, [layoutpdf.filler(n, 1)[:70] for n in range(12)])
    doc = pdf_reflow.reflow(_pages(tmp_path, toc, body))
    heads = [b.text for b in doc.blocks if b.kind == "h"]
    assert heads == ["Rozdział 1"] and "Zqtytuł numer" not in plain(doc)


def test_soft_hyphens_and_drop_caps_join_their_words(tmp_path):
    page = layoutpdf.Page()
    page.text(50, 493, "R", 34, "W")  # a drop cap three lines high, on the third line's baseline
    _lines(page, 78, 520, ["ieczorem wszyscy czekali na przygo\u00ad", "towanie kolacji przy stole i nikt",
                           "nie mówił ani słowa o tym, co się"])
    _lines(page, 50, 479.5, ["stało tamtej nocy nad brzegiem rzeki."] + [layoutpdf.filler(3, 1)[:60] for _ in range(6)])
    doc = pdf_reflow.reflow(_pages(tmp_path, page))
    first = doc.blocks[0]
    assert first.kind == "p"
    assert first.text.startswith("Wieczorem wszyscy czekali na przygotowanie kolacji przy stole i nikt nie mówił ani "
                                 "słowa o tym, co się stało tamtej nocy nad brzegiem rzeki.")


def test_a_scanned_page_under_its_ocr_text_is_no_figure(tmp_path):
    page = layoutpdf.Page()
    page.image(0, 0, page.width, page.height, layoutpdf.picture(1, (420, 595)))
    page.image(110, 300, 200, 140, layoutpdf.picture(2))  # a real figure on the same page
    _lines(page, 50, 560, [layoutpdf.filler(n, 1)[:70] for n in range(18)])
    second = layoutpdf.Page()
    _lines(second, 50, 560, [layoutpdf.filler(n, 1)[:70] for n in range(18)])
    doc = pdf_reflow.reflow(_pages(tmp_path, second, page))
    assert sum(1 for b in doc.blocks if b.kind == "image") == 1


# --- the EPUB --------------------------------------------------------------------------------------------------------

def _write(doc, tmp: Path, dest: Path, **meta) -> dict:
    meta = {"title": TITLE, "authors": [AUTHOR], "language": "pl", "isbn": "9788300000012", "year": 2001} | meta
    cover = layoutpdf.picture(3)
    return epub_writer.write_epub(dest, doc, epub_writer.Meta(**meta), pictures_dir=tmp / "pictures", cover=cover)


def test_the_epub_is_a_valid_package(book_doc, tmp_path):
    doc, tmp = book_doc
    dest = tmp_path / "out.epub"
    info = _write(doc, tmp, dest)
    assert info == {"files": 4, "toc": 4, "notes": 3, "pictures": 1, "cover": True}
    with zipfile.ZipFile(dest) as zf:
        first = zf.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        names = set(zf.namelist())
        container = ET.fromstring(zf.read("META-INF/container.xml"))
        opf_path = container.find(".//{*}rootfile").get("full-path")
        opf = ET.fromstring(zf.read(opf_path))
        base = opf_path.rsplit("/", 1)[0] + "/"
        manifest = {i.get("id"): i for i in opf.iter("{http://www.idpf.org/2007/opf}item")}
        for item in manifest.values():
            assert base + item.get("href") in names, item.get("href")
        for ref in opf.iter("{http://www.idpf.org/2007/opf}itemref"):
            assert ref.get("idref") in manifest
        # every XHTML document is well-formed XML, every link and picture inside resolves
        for name in names:
            if not name.endswith((".xhtml", ".ncx", ".opf")):
                continue
            root = ET.fromstring(zf.read(name))
            folder = name.rsplit("/", 1)[0]
            ids = {}
            for el in root.iter():
                for attr in ("href", "src"):
                    target = el.get(attr)
                    if not target or name.endswith(".opf") or target.startswith(("http", "mailto")):
                        continue
                    file, _, anchor = target.partition("#")
                    path = _join(folder, file) if file else name
                    assert path in names, f"{name}: {target}"
                    if anchor:
                        ids.setdefault(path, set()).add(anchor)
            for path, anchors in ids.items():
                found = {el.get("id") for el in ET.fromstring(zf.read(path)).iter() if el.get("id")}
                assert anchors <= found, f"{name} -> {path}: {anchors - found}"
        md = opf.find("{http://www.idpf.org/2007/opf}metadata")
        text = ET.tostring(md, encoding="unicode")
        assert TITLE in text and AUTHOR in text and "urn:isbn:9788300000012" in text and ">pl<" in text
        assert epub_writer.GENERATOR in text and "dcterms:modified" in text
        assert any("cover-image" in (i.get("properties") or "") for i in manifest.values())
        nav = zf.read("OEBPS/nav.xhtml").decode()
        assert nav.count("<li><a") == 4 + 2 and "Przypisy" in nav  # + the two landmarks
        assert zf.read("OEBPS/toc.ncx").decode().count("<navPoint") == 4


def _join(folder: str, rel: str) -> str:
    parts = folder.split("/")
    for piece in rel.split("/"):
        if piece == "..":
            parts.pop()
        elif piece and piece != ".":
            parts.append(piece)
    return "/".join(parts)


def test_the_app_reads_its_own_epub(book_doc, tmp_path):
    from app.services import book_quality
    from app.services.books import read_book

    doc, tmp = book_doc
    dest = tmp_path / "Zqkronika lasu.epub"
    _write(doc, tmp, dest)
    info = read_book(dest)
    assert info.title == TITLE and info.authors == [AUTHOR] and info.language == "pl"
    assert info.isbn == "9788300000012" and info.year == 2001 and info.cover
    assert len(info.spine) == 6 and info.text_chars > 6000  # cover, 4 chapters, notes
    label, basis = book_quality.measure_epub(dest)
    assert label == "converted" and "pdf_copy" in basis["markers"]
    assert basis["toc"] >= 3 and basis["cover"] and basis["hyphen_breaks"] == 0 and basis["cut_paragraphs"] == 0


def test_notes_link_both_ways(book_doc, tmp_path):
    doc, tmp = book_doc
    dest = tmp_path / "n.epub"
    _write(doc, tmp, dest)
    with zipfile.ZipFile(dest) as zf:
        ch = zf.read("OEBPS/text/ch002.xhtml").decode()
        notes = zf.read("OEBPS/text/notes.xhtml").decode()
    assert 'epub:type="noteref" id="ref-1" href="notes.xhtml#note-1"' in ch
    assert 'id="note-1" epub:type="endnote"' in notes and 'href="ch002.xhtml#ref-1"' in notes


def test_the_text_is_left_aligned():
    assert "text-align: left" in epub_writer.CSS and "justify" not in epub_writer.CSS


def test_text_is_escaped_never_changed(tmp_path):
    blocks = [pdf_reflow.Block(kind="h", runs=[pdf_reflow.Run("A & B <C>")], level=1, id=1),
              pdf_reflow.Block(kind="p", runs=[pdf_reflow.Run("„Cytat” – myślnik — i 5 < 6 & \x07dalej")], id=2)]
    dest = tmp_path / "e.epub"
    epub_writer.write_epub(dest, pdf_reflow.Document(blocks, [], {}), epub_writer.Meta(title="T & T", language="pl"))
    with zipfile.ZipFile(dest) as zf:
        ch = zf.read("OEBPS/text/ch001.xhtml").decode()
    ET.fromstring(ch)
    assert "„Cytat” – myślnik — i 5 &lt; 6 &amp; dalej" in ch and "A &amp; B &lt;C&gt;" in ch


# --- the job on a library --------------------------------------------------------------------------------------------

def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_job(job_type: str, params: dict) -> Job:
    with session_scope() as db:
        job = Job(type=job_type, status="queued", params_json=json.dumps(params), priority=jobs.TIER_OWNER)
        db.add(job)
        db.flush()
        job_id = job.id
    jobs._run(job_id)
    with session_scope() as db:
        job = db.get(Job, job_id)
        db.expunge(job)
        return job


def _book_pdf(libs, name: str, **kw) -> tuple[int, Path]:
    with session_scope() as db:
        lib = _books_lib(db, libs)
        db.commit()
        path = make_book(Path(lib.path) / "Ada Zorn" / name / f"{name}.pdf", **kw)
        comic = import_file(db, path)
        comic.title, comic.creators_json, comic.language = name, json.dumps({"writer": [AUTHOR]}), "pl"
        db.commit()
        return comic.id, path


def _start(comic_id: int, **kw) -> Job:
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        p = pdf_epub.plan(db, comic)
        assert p["ok"], p
        params = {"comic_id": comic_id, "ai": False, "as_version": p["as_version"],
                  "stamp": [int(comic.file_size), int(comic.file_mtime)], "by": "tester"} | kw
    return _run_job(pdf_epub.JOB, params)


def test_the_job_adds_an_epub_that_becomes_the_main_file_and_leaves_the_pdf_alone(libs):  # noqa: F811
    from sqlalchemy import insert

    from app.models import Series, Tag, comic_tags
    from app.services import book_files
    from app.services.books import read_book
    from app.services.library import lock, locked_fields

    pdf_id, path = _book_pdf(libs, "Zqpierwsza")
    with session_scope() as db:  # what the user and the lookups gave the book live on the PDF row
        pdf = db.get(Comic, pdf_id)
        pdf.summary, pdf.isbn, pdf.publisher_name, pdf.title = "Zqopis książki.", "9788300000012", "Zqwydawca", "Zqtytuł"
        lock(pdf, "title")
        tag = Tag(name="Zquniwersum", kind="tag")
        db.add(tag)
        db.flush()
        db.execute(insert(comic_tags), [{"comic_id": pdf_id, "tag_id": tag.id, "source": "manual"}])
        series_id = pdf.series_id
        db.commit()
    before = (_digest(path), path.stat().st_mtime_ns)
    job = _start(pdf_id)
    assert job.status == "done", job.message
    assert job.message.startswith("EPUB made: Zqpierwsza.epub (")
    epub_id = json.loads(job.result_json)["epub_id"]
    assert (_digest(path), path.stat().st_mtime_ns) == before, "the PDF is only read"
    epub = path.with_suffix(".epub")
    assert epub.is_file() and not list(pdf_epub.work_root().glob(f"job-{job.id}"))
    with session_scope() as db:
        new = db.get(Comic, epub_id)
        pdf = db.get(Comic, pdf_id)
        # the EPUB is the book now ("Start reading" opens it); the PDF is another format of it
        assert new.path == str(epub) and new.book_id is None and new.file_role in ("", None)
        assert pdf.book_id == epub_id and pdf.file_role == ROLE_FORMAT
        assert new.series_id == series_id and pdf.series_id is None and db.get(Series, series_id) is not None
        assert (new.summary, new.isbn, new.publisher_name, new.title) == (
            "Zqopis książki.", "9788300000012", "Zqwydawca", "Zqtytuł")
        assert "title" in locked_fields(new) and [t.name for t in new.tags] == ["Zquniwersum"]
        # the folder's name rules do not swap them back: both are locked as the user's "make main" locks them
        book_files.regroup(db, pdf.library, path.parent)
        db.commit()
        db.refresh(pdf)
        db.refresh(new)
        assert new.book_id is None and pdf.book_id == epub_id
        st = pdf_epub.state(db, pdf)
        assert st["active"] is None and st["last"]["result_id"] == epub_id and st["last"]["status"] == "done"
        assert st["plan"]["as_version"] is True  # a second copy would be a quality version
    assert read_book(epub).title == "Zqtytuł"  # the book's title as it was when the copy was made


def test_a_main_file_the_user_picked_stays_the_main_file(libs):  # noqa: F811
    from app.services import book_files

    pdf_id, path = _book_pdf(libs, "Zqdziewiąta", figure=False)
    with session_scope() as db:
        mobi = bookfiles.make_mobi(path.with_name("Zqdziewiąta extra.mobi"), "Zqdziewiąta", AUTHOR)
        other = import_file(db, mobi)
        db.commit()
        book_files.link(db, db.get(Comic, pdf_id), other, ROLE_FORMAT)
        book_files.make_main(db, db.get(Comic, pdf_id))  # the user starred the PDF as the main file
        db.commit()
    job = _start(pdf_id)
    assert job.status == "done", job.message
    epub_id = json.loads(job.result_json)["epub_id"]
    with session_scope() as db:
        assert db.get(Comic, pdf_id).book_id is None
        assert db.get(Comic, epub_id).book_id == pdf_id


def test_an_existing_epub_makes_the_copy_a_quality_version(libs):  # noqa: F811
    from app.services import book_versions

    pdf_id, path = _book_pdf(libs, "Zqdruga", figure=False)
    own = bookfiles.make_epub(path.with_suffix(".epub"), "Zqdruga", [AUTHOR], language="pl")
    own_digest = _digest(own)
    with session_scope() as db:
        mine = import_file(db, own)
        db.commit()
        mine_id = mine.id
        pdf = db.get(Comic, pdf_id)
        # the file names made the two one book; which row is the book is the name rules' choice
        book = db.get(Comic, pdf.book_id) if pdf.book_id else pdf
        assert {c.id for c in book_versions.files_of(db, book)} == {pdf_id, mine_id}
        p = pdf_epub.plan(db, pdf)
        assert p["ok"] and p["as_version"] and p["versions"] == 1
        with pytest.raises(pdf_epub.PdfEpubError, match="already has an EPUB"):
            pdf_epub.start(db, pdf, as_version=False)
    job = _start(pdf_id)
    assert job.status == "done", job.message
    assert "another quality version" in job.message
    epub_id = json.loads(job.result_json)["epub_id"]
    assert _digest(own) == own_digest, "the existing EPUB is never overwritten"
    with session_scope() as db:
        new = db.get(Comic, epub_id)
        assert new.file_name == "Zqdruga (2).epub"
        versions = book_versions.versions_of(db, new)
        assert {c.id for c in versions} == {mine_id, epub_id}
        label, _basis, _stamp = book_versions.measure_one(new)
        assert label == "converted"


def test_a_scan_is_refused_with_a_clear_message(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        db.commit()
        path = layoutpdf.scanned_pdf(Path(lib.path) / "Zqskan" / "Zqskan.pdf")
        comic = import_file(db, path)
        db.commit()
        comic_id = comic.id
    before = sorted(p.name for p in path.parent.iterdir())
    job = _start(comic_id)
    assert job.status == "failed" and job.message == pdf_epub.SCANNED
    assert sorted(p.name for p in path.parent.iterdir()) == before
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        comic.pdf_page_chars = 0  # once measured (a Dump PDF), the page says so before any job
        p = pdf_epub.plan(db, comic)
        assert not p["ok"] and p["scan"] and p["reason"] == pdf_epub.SCANNED
        db.rollback()


def test_stop_leaves_nothing_in_the_library(libs, monkeypatch):  # noqa: F811
    pdf_id, path = _book_pdf(libs, "Zqtrzecia", figure=False)
    before = sorted(p.name for p in path.parent.iterdir())  # the PDF and its sidecar
    real = pdf_text.page_text

    def stop_at_page_two(pdf, index, *a, **kw):
        if index == 2:
            jobs._stop_requests.add(stop_at_page_two.job_id)
        return real(pdf, index, *a, **kw)

    monkeypatch.setattr(pdf_text, "page_text", stop_at_page_two)
    with session_scope() as db:
        job = Job(type=pdf_epub.JOB, status="queued", priority=jobs.TIER_OWNER, params_json=json.dumps(
            {"comic_id": pdf_id, "ai": False, "as_version": False}))
        db.add(job)
        db.flush()
        stop_at_page_two.job_id = job.id
    jobs._run(stop_at_page_two.job_id)
    with session_scope() as db:
        job = db.get(Job, stop_at_page_two.job_id)
        assert job.status == jobs.STOPPED
    assert sorted(p.name for p in path.parent.iterdir()) == before
    assert not (pdf_epub.work_root() / f"job-{stop_at_page_two.job_id}").exists()


def test_a_pdf_that_changed_meanwhile_is_not_filed(libs):  # noqa: F811
    pdf_id, path = _book_pdf(libs, "Zqczwarta", figure=False)
    before = sorted(p.name for p in path.parent.iterdir())
    job = _start(pdf_id, stamp=[1, 1])
    assert job.status == "failed" and job.message == pdf_epub.GONE
    assert sorted(p.name for p in path.parent.iterdir()) == before


def test_in_place_and_other_files_are_refused(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Zqshelf", path=str(tmp_path / "shelf"), kind="book", mode="in_place")
        db.add(lib)
        db.flush()
        path = make_book(tmp_path / "shelf" / "Zqpiata.pdf", figure=False)
        comic = import_file(db, path)
        assert pdf_epub.plan(db, comic)["reason"] == pdf_epub.NOT_HERE
        with pytest.raises(pdf_epub.PdfEpubError):
            pdf_epub.start(db, comic)
        epub = bookfiles.make_epub(Path(_books_lib(db, libs).path) / "Zqszósta.epub", "Zqszósta", [AUTHOR])
        other = import_file(db, epub)
        assert pdf_epub.plan(db, other)["reason"] == pdf_epub.NOT_A_BOOK_PDF
        db.delete(comic)
        db.delete(lib)
        db.commit()


# --- the AI pass -----------------------------------------------------------------------------------------------------

def test_the_ai_answers_roles_only(book_doc):
    doc, _ = book_doc
    doc = pdf_reflow.document_from_json(json.loads(json.dumps(pdf_reflow.document_json(doc))))
    before_text = "".join(b.text for b in doc.blocks if b.kind in ("p", "h")).replace(" ", "")
    paras = [b for b in doc.blocks if b.kind == "p"]
    head = next(b for b in doc.blocks if b.kind == "h" and b.text.startswith("Rozdział 2"))
    answer = {"blocks": [{"id": paras[1].id, "role": "join"}, {"id": head.id, "role": "h2"},
                         {"id": paras[3].id, "role": "h1"},  # a long paragraph never becomes a heading
                         {"id": 99999, "role": "h1"}, {"id": paras[4].id, "role": "rewrite"}]}
    allowed = {b.id for b in doc.blocks}
    changed = pdf_epub.apply_roles(doc, answer, allowed)
    assert changed == 2
    assert head.level == 2 and paras[3].kind == "p"
    assert paras[1] not in doc.blocks
    after_text = "".join(b.text for b in doc.blocks if b.kind in ("p", "h")).replace(" ", "")
    assert after_text == before_text, "the AI changes the structure, never the text"
    prompt = pdf_epub.ai_prompt(pdf_epub.chunks(doc)[0])
    assert '"role": "h1"' in prompt and "…" in prompt


def test_the_ai_job_files_the_epub_and_counts_its_calls(libs, monkeypatch):  # noqa: F811
    from app import settings_store
    from app.services import ai

    pdf_id, path = _book_pdf(libs, "Zqsiódma", figure=False)
    asked = []

    def fake_ask(settings, prompt, cover, system=None, schema=None):
        asked.append(prompt)
        assert schema is pdf_epub.AI_SCHEMA and "never rewrite" in system
        ids = [int(x) for x in re.findall(r'"id": (\d+)', prompt)]
        return {"blocks": [{"id": ids[1], "role": "h3"}]} if len(asked) == 1 else {"blocks": []}

    monkeypatch.setattr(ai, "_ask", fake_ask)
    monkeypatch.setattr(settings_store, "provider_chain", lambda db, provider, language=None: [{"ai_provider": "x"}])
    monkeypatch.setattr(pdf_epub, "ai_ready", lambda db: True)
    monkeypatch.setattr(jobs, "_put", lambda *a, **k: None)  # a lane started by another test must not take it
    first = _start(pdf_id, ai=True, provider="x")
    assert first.status == "done" and "the AI checks the structure next" in first.message
    assert not path.with_suffix(".epub").exists()
    with session_scope() as db:
        ai_job = db.scalar(select(Job).where(Job.type == pdf_epub.AI_JOB).order_by(Job.id.desc()))
        assert json.loads(ai_job.params_json)["comic_id"] == pdf_id and ai_job.priority == jobs.TIER_OWNER
        ai_id = ai_job.id
        st = pdf_epub.state(db, db.get(Comic, pdf_id))
        assert st["active"]["type"] == pdf_epub.AI_JOB  # the page follows the AI job, not the finished first one
    jobs._run(ai_id)
    with session_scope() as db:
        job = db.get(Job, ai_id)
        assert job.status == "done", job.message
        assert "AI: " in job.message and "1 blocks changed" in job.message
        assert json.loads(job.result_json)["epub_id"]
    assert asked and path.with_suffix(".epub").is_file()
    assert not (pdf_epub.work_root() / json.loads(ai_job.params_json)["work"]).exists()


# --- the API ---------------------------------------------------------------------------------------------------------

def test_the_api_starts_once_and_reports(libs, monkeypatch):  # noqa: F811
    from app.main import app
    from tests.test_duplicates_bulk import _client

    monkeypatch.setattr(jobs, "_put", lambda *a, **k: None)  # the job stays queued: no lane started elsewhere runs it

    pdf_id, _path = _book_pdf(libs, "Zqósma", figure=False)
    admin = _client(app, "pdfepub-admin", admin=True)
    guest = _client(app, "pdfepub-guest", admin=False)
    try:
        assert guest.get(f"/api/comics/{pdf_id}/epub-copy", headers=H).status_code == 403
        st = admin.get(f"/api/comics/{pdf_id}/epub-copy", headers=H).json()
        assert st["plan"]["ok"] and st["active"] is None and st["plan"]["as_version"] is False
        res = admin.post(f"/api/comics/{pdf_id}/epub-copy", json={"ai": False}, headers=H)
        assert res.status_code == 200 and res.json()["job_id"]
        again = admin.post(f"/api/comics/{pdf_id}/epub-copy", json={}, headers=H)
        assert again.status_code == 409
        st = admin.get(f"/api/comics/{pdf_id}/epub-copy", headers=H).json()
        assert st["active"]["id"] == res.json()["job_id"] and st["active"]["status"] == "queued"
        if not st["plan"]["ai"]:
            no_ai = admin.post(f"/api/comics/{pdf_id}/epub-copy", json={"ai": True}, headers=H)
            assert no_ai.status_code in (400, 409)
        stop = admin.post(f"/api/jobs/{res.json()['job_id']}/stop", headers=H)
        assert stop.status_code == 200 and stop.json()["status"] == jobs.STOPPED
    finally:
        admin.__exit__(None, None, None)
        guest.__exit__(None, None, None)


def test_stale_work_folders_go_but_not_a_waiting_jobs(libs):  # noqa: F811
    import os
    import time

    root = pdf_epub.work_root()
    old, waiting = root / "job-999001", root / "job-999002"
    for d in (old, waiting):
        (d / "pictures").mkdir(parents=True, exist_ok=True)
        past = time.time() - 3 * 86400
        os.utime(d, (past, past))
    with session_scope() as db:
        job = Job(type=pdf_epub.AI_JOB, status="queued", params_json=json.dumps({"work": waiting.name}))
        db.add(job)
        db.flush()
        assert pdf_epub.cleanup_stale(db) == 1
        assert not old.exists() and waiting.exists()
        db.delete(job)
    import shutil

    shutil.rmtree(waiting)
