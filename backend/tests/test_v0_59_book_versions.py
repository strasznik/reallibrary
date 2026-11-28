"""0.59: one book can be in the same format but in 3 different qualities, marked with an icon to choose which one to
read: quality versions of a book's format (services/book_versions.py), their automatic labels
(services/book_quality.py, synthetic PDFs/EPUBs/CBZs), the default and per-user choice, the limits, Duplicates' "Keep as
quality versions", the Dump's "Add as another quality version", OPDS / Send to Kindle / the full-text index offering the
default. Made-up names only."""

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from app import jobs
from app.api.comics import get_comic
from app.db import session_scope
from app.models import BookVersionChoice, Comic, DuplicateGroup, Job, OrganizeItem, User
from app.services import (
    book_quality,
    book_versions,
    duplicates,
    fulltext,
    organizer,
    scanner,
    send_reader,
)
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, select, update
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

AUTHOR = "Zz059 Writer"


@pytest.fixture(autouse=True)
def _clean(libs):
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        db.execute(delete(Job).where(Job.type == "book_quality", Job.status == "queued"))
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Zz059%"))):
            c.missing = True  # out of the shared Books library's lists and duplicate passes of other modules


# --- synthetic files -------------------------------------------------------------------------------------------------

def _image_pdf(path: Path, size=(1240, 1754), dpi=150) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pages = [Image.new("L", size, 230 - 10 * i) for i in range(3)]
    pages[0].save(path, "PDF", resolution=dpi, save_all=True, append_images=pages[1:])
    return path


def _text_pdf(path: Path) -> Path:
    return bookfiles.make_text_pdf(path, [bookfiles.LOREM * 2 for _ in range(4)], title="Zz059")


def _epub(path: Path, title: str = "Zz059 Book", **kw) -> Path:
    return bookfiles.make_epub(path, title, [AUTHOR], chapters=kw.pop("chapters", 5), **kw)


def _rezip(path: Path, extra: dict[str, bytes | str] | None = None, rename: dict[str, str] | None = None) -> Path:
    """The same EPUB with members added (and renamed: calibre's split files)."""
    with zipfile.ZipFile(path) as zf:
        members = [(i, zf.read(i)) for i in zf.infolist()]
    with zipfile.ZipFile(path, "w") as zf:
        for info, data in members:
            if info.filename in (extra or {}):
                continue  # replaced below
            name = (rename or {}).get(info.filename, info.filename)
            if rename and name.endswith((".opf", ".xhtml")):
                for old, new in rename.items():
                    data = data.replace(PurePath(old).name.encode(), PurePath(new).name.encode())
            zf.writestr(name, data, compress_type=info.compress_type)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return path


from pathlib import PurePosixPath as PurePath


def _cbz(path: Path, size=(1000, 1500), pages=4) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            buf = io.BytesIO()
            Image.new("RGB", size, (20 * i, 40, 60)).save(buf, "JPEG", quality=30)
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
    return path


# --- labels ----------------------------------------------------------------------------------------------------------

def test_pdf_labels_scan_hd_and_digital(tmp_path):
    label, basis = book_quality.measure(_image_pdf(tmp_path / "scan.pdf", dpi=150), ".pdf")
    assert label == "scan" and basis["dpi"] == 150 and basis["image_pages"] == 3 and basis["ocr_text"] is False
    label, basis = book_quality.measure(_image_pdf(tmp_path / "scan300.pdf", size=(2480, 3508), dpi=300), ".pdf")
    assert label == "scan_hd" and basis["dpi"] == 300
    label, basis = book_quality.measure(_text_pdf(tmp_path / "text.pdf"), ".pdf")
    assert label == "digital" and basis["text_pages"] == 4 and basis["image_pages"] == 0


def test_epub_labels_retail_converted_ocr(tmp_path):
    label, basis = book_quality.measure(_epub(tmp_path / "retail.epub"), ".epub")
    assert label == "retail", basis
    assert basis["cover"] and basis["toc"] == 5 and not basis["markers"]
    # calibre's conversion leaves its split files and page styles behind
    conv = _rezip(_epub(tmp_path / "conv.epub"), {"OEBPS/page_styles.css": "@page { margin: 5pt }"})
    label, basis = book_quality.measure(conv, ".epub")
    assert label == "converted" and basis["markers"] == ["page_styles"]
    # no cover and a one-line table of contents: a thin conversion
    label, basis = book_quality.measure(_epub(tmp_path / "thin.epub", cover=False), ".epub")
    assert label == "converted"
    # a scanned book's text: page lines turned into paragraphs, words broken by hyphens, digits for letters
    lines = ("The old man walked down to the harbour where the boats were wait- ing for the morning tide and",
             "the fishermen were mending their nets in the co1d light of the early day while the gulls",
             "circled above the water look- ing for anything the night had left on the stones of the pier")
    text = "\n\n".join(lines * 40)
    label, basis = book_quality.measure(_epub(tmp_path / "ocr.epub", texts=[text, text, text]), ".epub")
    assert label == "ocr" and basis["cut_paragraphs"] >= book_quality.OCR_CUT_PARAGRAPHS
    assert basis["hyphen_breaks"] >= book_quality.OCR_HYPHEN_BREAKS
    # an OCR program's marker alone
    marked = _rezip(_epub(tmp_path / "abbyy.epub"), {"OEBPS/abbyy.txt": "x"})
    with zipfile.ZipFile(marked) as zf:
        opf = zf.read("OEBPS/content.opf").replace(b"</metadata>", b'<meta name="generator" content="ABBYY FineReader"/></metadata>')
    _rezip(marked, {"OEBPS/content.opf": opf})
    assert book_quality.measure(marked, ".epub")[0] == "ocr"


def test_ocr_signals_leave_clean_prose_alone():
    prose = ["The lamps along the quay were lit one by one while the tide came slowly in."] * 400
    signals = book_quality.ocr_signals(prose)
    assert signals["hyphen_breaks"] == 0 and signals["digit_mix"] == 0 and signals["cut_paragraphs"] == 0
    assert not book_quality.looks_ocr(signals)
    # MP3, 3D, 1990s, B12 are no OCR errors
    assert book_quality.ocr_signals(["Played MP3 files in 3D during the 1990s with B12 shots. " * 50])["digit_mix"] == 0


def test_picture_epub_and_cbz_labels_by_resolution(tmp_path, libs):
    assert [book_quality.resolution_label(n) for n in (0, 1200, 1600, 3000, 3600)] == [None, "sd", "hd", "hd", "4k"]
    # an EPUB of pictures (one image per page, almost no text): labelled by the pictures, like a CBZ
    path = _epub(tmp_path / "pictures.epub", texts=["."] * 3)
    pics = {}
    items = ""
    for n in range(3):
        buf = io.BytesIO()
        Image.new("RGB", (1800, 2600), (n * 50, 10, 10)).save(buf, "JPEG", quality=20)
        pics[f"OEBPS/images/p{n}.jpg"] = buf.getvalue()
        items += f'<item id="p{n}" href="images/p{n}.jpg" media-type="image/jpeg"/>'
    with zipfile.ZipFile(path) as zf:
        opf = zf.read("OEBPS/content.opf").replace(b"</manifest>", items.encode() + b"</manifest>")
    _rezip(path, {**pics, "OEBPS/content.opf": opf})
    label, basis = book_quality.measure(path, ".epub")
    assert label == "hd" and basis.get("picture_book") and basis["image_px"] == 2600
    # a book in a comic archive
    with session_scope() as db:
        lib = _books_lib(db, libs)
        hd = scanner.process_file(db, lib, p := _cbz(libs / "Books" / "Zz059 Pics" / "Zz059 Pics.cbz", (1100, 1700)),
                                  p.stat())
        sd = scanner.process_file(db, lib, q := _cbz(libs / "Books" / "Zz059 Pics" / "Zz059 Pics low.cbz", (700, 1000)),
                                  q.stat())
        assert book_quality.measure_comic(hd)[0] == "hd"
        assert book_quality.measure_comic(sd)[0] == "sd"
        assert json.loads(book_quality.measure_comic(sd)[1])["px"] == [700, 1000]


# --- grouping, limits, defaults, per-user choice ---------------------------------------------------------------------

def _book_with_versions(db, libs, name: str, n: int = 2):
    lib = _books_lib(db, libs)
    root = libs / "Books" / AUTHOR / name
    main = scanner.process_file(db, lib, p := _epub(root / f"{name}.epub", name), p.stat())
    others = []
    for i in range(1, n):
        path = _epub(root / f"{name} (v{i}).epub", name)
        c = scanner.process_file(db, lib, path, path.stat())
        book_versions.add_version(db, c, main)
        others.append(c)
    return lib, main, others


def test_versions_limits_and_default(libs):
    with session_scope() as db:
        lib, main, (v1, v2) = _book_with_versions(db, libs, "Zz059 Limits", 3)
        assert (v1.book_id, v1.file_role) == (main.id, "format") and v1.series_id is None
        assert "book" in book_files_locked(v1)
        assert [c.id for c in book_versions.versions_of(db, main)] == [main.id, v1.id, v2.id]
        fourth = scanner.process_file(db, lib, p := _epub(libs / "Books" / AUTHOR / "Zz059 Limits" / "Zz059 Limits 4.epub"),
                                      p.stat())
        with pytest.raises(ValueError, match="3 versions"):
            book_versions.add_version(db, fourth, main)
        with pytest.raises(ValueError, match="3 versions"):  # the hand link keeps the limit too
            from app.services import book_files

            book_files.link(db, fourth, main, "format")
        # nothing measured: the book's own file is the default
        assert book_versions.default_of(book_versions.versions_of(db, main), main.id) is main
        v1.quality_label, v2.quality_label, main.quality_label = "retail", "ocr", "converted"
        assert book_versions.default_of(book_versions.versions_of(db, main), main.id) is v1  # the best label
        main.quality_owner = "high"  # the owner's label wins over the measured one
        assert book_versions.default_of(book_versions.versions_of(db, main), main.id) is main
        book_versions.set_default(db, v2)  # the owner's default wins over every label
        assert book_versions.default_of(book_versions.versions_of(db, main), main.id) is v2
        assert [c.version_default for c in (main, v1, v2)] == [False, False, True]
        book_versions.set_default(db, v2, False)
        assert book_versions.default_of(book_versions.versions_of(db, main), main.id) is main
        with pytest.raises(ValueError):
            book_versions.set_quality(db, v1, "great")
        book_versions.set_quality(db, v1, "Medium")
        assert v1.quality_owner == "medium" and book_versions.label_of(v1) == "medium"
        book_versions.set_quality(db, v1, None)
        assert book_versions.label_of(v1) == "retail"


def book_files_locked(c):
    from app.services.library import locked_fields

    return locked_fields(c)


def test_formats_limit_counts_families_not_files(libs, tmp_path):
    with session_scope() as db:
        lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Families", 2)
        files = book_versions.files_of(db, main)
        book_versions.check_room(files, ".pdf")  # a 2nd family
        book_versions.check_room(files, ".kepub", version=True)  # KEPUB is an EPUB
        with pytest.raises(ValueError, match="same format"):
            book_versions.check_room(files, ".pdf", version=True)
        with pytest.raises(ValueError, match="file of this type"):
            book_versions.check_room(files, ".epub", version=False)
        root = libs / "Books" / AUTHOR / "Zz059 Families"
        pdf = scanner.process_file(db, lib, p := _text_pdf(root / "Zz059 Families.pdf"), p.stat())
        mobi = scanner.process_file(db, lib, q := bookfiles.make_mobi(root / "Zz059 Families.mobi", "Zz059 Families",
                                                                       AUTHOR), q.stat())
        for c in (pdf, mobi):
            if c.book_id != main.id:
                from app.services import book_files

                book_files.link(db, c, main, "format")
        # 0.74: AZW3 is a format of its own next to MOBI, and a book keeps 4 formats
        files = book_versions.files_of(db, main)
        book_versions.check_room(files, ".azw3", version=False)  # a 4th family, not another quality of the MOBI
        with pytest.raises(ValueError, match="same format"):
            book_versions.check_room(files, ".azw3", version=True)
        book_versions.check_room(files, ".azw", version=True)  # the old .azw container stays with MOBI
        azw3 = scanner.process_file(db, lib, r := bookfiles.make_mobi(root / "Zz059 Families.azw3", "Zz059 Families",
                                                                       AUTHOR), r.stat())
        if azw3.book_id != main.id:
            from app.services import book_files

            book_files.link(db, azw3, main, "format")
        assert set(book_versions.by_family(book_versions.files_of(db, main))) == {"epub", "pdf", "kindle", "azw3"}
        with pytest.raises(ValueError, match="4 formats"):
            book_versions.check_room(book_versions.files_of(db, main), ".fb2")


def test_azw3_choice_moves_to_its_own_family():
    """0.74 migration: a "Read this version" choice stored for the old shared Kindle family that points at an AZW3
    file belongs to the new family; a MOBI choice stays."""
    import sqlalchemy as sa
    from app import migrations

    eng = sa.create_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(sa.text("CREATE TABLE comics (id INTEGER PRIMARY KEY, path TEXT)"))
        conn.execute(sa.text("CREATE TABLE book_version_choices (id INTEGER PRIMARY KEY, user_id INT, book_id INT, "
                             "family TEXT, comic_id INT, UNIQUE (user_id, book_id, family))"))
        conn.execute(sa.text("INSERT INTO comics VALUES (1, '/b/x.epub'), (2, '/b/x.AZW3'), (3, '/b/x.mobi'), "
                             "(4, '/b/y.azw3'), (5, '/b/y2.azw3')"))
        conn.execute(sa.text("INSERT INTO book_version_choices (user_id, book_id, family, comic_id) VALUES "
                             "(1, 1, 'kindle', 2), (2, 1, 'kindle', 3), (3, 9, 'kindle', 4), (3, 9, 'azw3', 5)"))
        migrations._azw3_family(conn)
        migrations._azw3_family(conn)  # every start: no change the second time
        rows = sorted(tuple(r) for r in conn.execute(sa.text(
            "SELECT user_id, family, comic_id FROM book_version_choices")))
    assert rows == [(1, "azw3", 2), (2, "kindle", 3), (3, "azw3", 5)]


def test_per_user_choice_and_the_page(libs):
    a = _user("zz059-reader-a", "reader-pass-059a")
    b = _user("zz059-reader-b", "reader-pass-059b")
    with session_scope() as db:
        _lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Choice", 2)
        v1.quality_label = "retail"
        assert book_versions.read_target(db, main, a).id == v1.id  # the default: the best
        book_versions.choose(db, a, main)
        book_versions.choose(db, a, main)  # once per user, book and format
        assert db.scalar(select(BookVersionChoice).where(BookVersionChoice.user_id == a)).comic_id == main.id
        assert book_versions.read_target(db, main, a).id == main.id
        assert book_versions.read_target(db, main, b).id == v1.id  # another user: the default
        user = db.get(User, a)
        info = get_comic(main.id, db, user)["book_files"]
        assert info["read_id"] == main.id
        fam = info["versions"]["epub"]
        assert fam["default_id"] == v1.id and fam["chosen_id"] == main.id and fam["auto_default"]
        assert {f["id"]: f["quality"]["label"] for f in info["files"]}[v1.id] == "retail"
        assert all(f["family"] == "epub" for f in info["files"])
        # the chosen version leaves the book: the default again
        from app.services import book_files

        book_files.unlink(db, v1)
        assert book_versions.read_target(db, main, b).id == main.id


def test_endpoints_default_label_choose_and_upload(libs):
    from app.main import app

    _user("zz059-admin", "admin-pass-0059", admin=True)
    reader = _user("zz059-plain", "plain-pass-0059")
    with session_scope() as db:
        _lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Api", 2)
        db.commit()
        main_id, v1_id = main.id, v1.id
    with TestClient(app) as client:
        _signed_in(client, "zz059-plain", "plain-pass-0059")
        assert client.post(f"/api/comics/{v1_id}/version/choose", headers=H).status_code == 200
        assert client.post(f"/api/comics/{v1_id}/version/default", json={"on": True}, headers=H).status_code == 403
        assert client.get(f"/api/comics/{main_id}").json()["book_files"]["read_id"] == v1_id
    with TestClient(app) as client:
        _signed_in(client, "zz059-admin", "admin-pass-0059")
        assert client.post(f"/api/comics/{main_id}/version/default", json={"on": True}, headers=H).status_code == 200
        r = client.put(f"/api/comics/{v1_id}/version/quality", json={"label": "low"}, headers=H)
        assert r.status_code == 200 and r.json()["quality"]["label"] == "low"
        assert client.put(f"/api/comics/{v1_id}/version/quality", json={"label": "best"}, headers=H).status_code == 400
        info = client.get(f"/api/comics/{main_id}").json()["book_files"]
        assert info["versions"]["epub"]["default_id"] == main_id and not info["versions"]["epub"]["auto_default"]
        assert info["read_id"] == main_id  # the admin chose nothing: the default
        # another quality version dropped onto the book page: keeps its own name; a 4th is refused
        data = _epub(libs / "tmp059" / "x.epub", "Zz059 Api").read_bytes()
        r = client.put(f"/api/comics/{main_id}/book/upload?name=Zz059 Api (retail).epub&role=version", content=data,
                       headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["file_name"] == "Zz059 Api (retail).epub"
        r = client.put(f"/api/comics/{main_id}/book/upload?name=Zz059 Api (more).epub&role=version", content=data,
                       headers=H)
        assert r.status_code == 409 and "3 versions" in r.json()["detail"]
        r = client.put(f"/api/comics/{main_id}/book/upload?name=x.epub&role=format", content=data, headers=H)
        assert r.status_code == 409 and "file of this type" in r.json()["detail"]
        r = client.put(f"/api/comics/{main_id}/book/upload?name=x.pdf&role=version",
                       content=_text_pdf(libs / "tmp059" / "x.pdf").read_bytes(), headers=H)
        assert r.status_code == 409 and "same format" in r.json()["detail"]
    with session_scope() as db:  # the new version and the others wait for their measurement
        job = db.scalar(select(Job).where(Job.type == "book_quality", Job.status == "queued").order_by(Job.id.desc()))
        assert job is not None and job.priority == 2
        assert v1_id in json.loads(job.params_json)["comic_ids"]
        assert db.get(User, reader) is not None


def test_job_measures_versions_once_per_file_state(libs):
    with session_scope() as db:
        lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Job", 2)
        root = Path(main.path).parent
        scan = scanner.process_file(db, lib, p := _image_pdf(root / "Zz059 Job scan.pdf"), p.stat())
        text = scanner.process_file(db, lib, q := _text_pdf(root / "Zz059 Job text.pdf"), q.stat())
        from app.services import book_files

        book_files.link(db, scan, main, "format")
        book_files.link(db, text, main, "format")
        db.commit()
        ids = sorted(c.id for c in (main, v1, scan, text))
        assert set(ids) <= set(book_versions.pending_ids(db))
    from tests.test_regressions_0_04 import Ctx

    ctx = Ctx()
    ctx.yield_point = lambda *a, **k: None
    jobs.HANDLERS["book_quality"](ctx, {"comic_ids": ids})
    with session_scope() as db:
        labels = {c.id: c.quality_label for c in (db.get(Comic, i) for i in ids)}
        assert labels == {main.id: "retail", v1.id: "retail", scan.id: "scan", text.id: "digital"}
        assert not set(ids) & set(book_versions.pending_ids(db))
        assert json.loads(db.get(Comic, scan.id).quality_basis)["dpi"] == 150
        # the PDFs: the digital one is the default of its family
        pdfs = book_versions.versions_of(db, db.get(Comic, scan.id))
        assert book_versions.default_of(pdfs, main.id).id == text.id


# --- where the default counts -------------------------------------------------------------------------------------------

def test_opds_send_and_fulltext_offer_the_default(libs):
    from app.api.opds import _comic_entry, _formats_of

    with session_scope() as db:
        _lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Served", 2)
        v1.quality_label, main.quality_label = "retail", "converted"
        entry = _comic_entry(main, "/opds", None, _formats_of(db, [main]).get(main.id, []))
        assert f"/comics/{v1.id}/file" in entry and f"/comics/{main.id}/file" not in entry  # one EPUB link
        assert entry.count("http://opds-spec.org/acquisition") == 1
        assert [c.id for c in send_reader.book_files(db, main)] == [v1.id]
        assert send_reader.plan_kindle(db, main)["file"].id == v1.id
        book_versions.set_default(db, main)
        assert [c.id for c in send_reader.book_files(db, v1)] == [main.id]
        db.commit()
        targets = {t.book_id: t.comic_id for t in fulltext.candidates(db).values()}
        assert targets[main.id] == main.id  # one copy per book, the default
        book_versions.set_default(db, main, False)
        db.commit()
        targets = {t.book_id: t.comic_id for t in fulltext.candidates(db).values()}
        assert targets[main.id] == v1.id
        # a key limited to KEPUB gets the KEPUB of the family even when it is not the default
        entry = _comic_entry(main, "/opds", None, _formats_of(db, [main]).get(main.id, []), exts={".kepub"})
        assert "/file" not in entry


def test_highlights_of_a_version_go_to_the_book(libs):
    from app.services import highlights

    with session_scope() as db:
        _lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Notes", 2)
        assert highlights.Matcher(db)._main(v1) == main.id  # a version's highlight goes to its book


# --- Duplicates: "Keep as quality versions" ----------------------------------------------------------------------------

def test_duplicates_keep_as_quality_versions(libs):
    from app.main import app

    _user("zz059-dup-admin", "admin-pass-0059d", admin=True)
    with session_scope() as db:
        lib = _books_lib(db, libs)
        root = libs / "Books" / AUTHOR
        a = scanner.process_file(db, lib, p := _epub(root / "Zz059 Twin" / "Zz059 Twin A.epub", "Zz059 Twin"), p.stat())
        b = scanner.process_file(db, lib, q := _epub(root / "Zz059 Twin B" / "Zz059 Twin B.epub", "Zz059 Twin",
                                                     chapters=6), q.stat())  # not the same bytes: a book duplicate
        db.commit()
        # 0.66: the detection links such a pair by itself (tests/test_v0_66_book_versions_auto.py); the button stays
        # for a group it leaves (e.g. one the owner unlinked, then wants back): a group made here
        from app.models import DuplicateMember

        group = DuplicateGroup(reason="book_title", signature=duplicates._signature("book_title", [a.id, b.id]))
        group.members = [DuplicateMember(comic_id=a.id), DuplicateMember(comic_id=b.id)]
        db.add(group)
        db.commit()
        plan = book_versions.versions_plan(db, group)
        assert plan["ok"] and set([plan["book_id"], *plan["join"]]) == {a.id, b.id}
        group_id, ids = group.id, (a.id, b.id)
    with TestClient(app) as client:
        _signed_in(client, "zz059-dup-admin", "admin-pass-0059d")
        listed = next(g for g in client.get("/api/duplicates").json() if g["id"] == group_id)
        assert listed["versions"]["ok"] is True
        r = client.post(f"/api/duplicates/{group_id}/versions", headers=H)
        assert r.status_code == 200, r.text
        assert client.post(f"/api/duplicates/{group_id}/versions", headers=H).status_code == 409
    with session_scope() as db:
        assert db.get(DuplicateGroup, group_id).status == "resolved"
        rows = [db.get(Comic, i) for i in ids]
        book = next(c for c in rows if c.book_id is None)
        version = next(c for c in rows if c.book_id is not None)
        assert version.book_id == book.id and version.file_role == "format"
        # never trashed from the Duplicates page: a declared version
        assert duplicates.protected_reason(version, [book]) == book_versions.VERSION_OF_BOOK
        duplicates.detect(db)
        db.commit()
        assert not db.scalar(select(DuplicateGroup).where(DuplicateGroup.status == "pending",
                                                          DuplicateGroup.members.any(comic_id=version.id)))


def test_versions_plan_refusals(libs):
    class G:
        def __init__(self, reason, comics):
            self.reason = reason
            self.members = [type("M", (), {"comic": c})() for c in comics]

    with session_scope() as db:
        lib = _books_lib(db, libs)
        root = libs / "Books" / AUTHOR / "Zz059 Refuse"
        e = scanner.process_file(db, lib, p := _epub(root / "Zz059 Refuse.epub"), p.stat())
        f = scanner.process_file(db, lib, q := _text_pdf(root / "Zz059 Refuse x.pdf"), q.stat())
        assert book_versions.versions_plan(db, G("same_issue", [e, f]))["reason"] == book_versions.NOT_BOOKS
        assert book_versions.versions_plan(db, G("book_title", [e, f]))["reason"] == book_versions.NOT_SAME_FAMILY
        _lib, main, others = _book_with_versions(db, libs, "Zz059 Full", 3)
        loose = scanner.process_file(db, lib, r := _epub(root / "Zz059 Full loose.epub", "Zz059 Full"), r.stat())
        assert book_versions.versions_plan(db, G("book_isbn", [main, loose]))["reason"] == book_versions.TOO_MANY_VERSIONS


# --- the Dump: "Add as another quality version" ----------------------------------------------------------------------

def test_dump_offers_and_accepts_another_quality_version(libs):
    from app.main import app

    _user("zz059-dump-admin", "admin-pass-0059x", admin=True)
    with session_scope() as db:
        lib = _books_lib(db, libs)
        book = scanner.process_file(db, lib, p := _epub(libs / "Books" / AUTHOR / "Zz059 Dumped" / "Zz059 Dumped.epub",
                                                        "Zz059 Dumped"), p.stat())
        dumped = import_file(db, _epub(libs / "Dump" / "Books" / "Zz059 Dumped retail.epub", "Zz059 Dumped",
                                       chapters=7))  # not the same bytes (those never leave the Dump)
        item = organizer.propose(db, dumped)
        organizer.update_item(db, item, {"format": "book", "series": "Zz059 Dumped", "library_id": lib.id})
        db.commit()
        duplicates.detect(db)
        db.commit()
        hint = book_versions.dump_hint(db, dumped)
        assert hint is not None and hint["book_id"] == book.id and hint["versions"] == 1 and hint["room"]
        assert hint["format"] == "EPUB"
        item_id, book_id, comic_id = item.id, book.id, dumped.id
    with TestClient(app) as client:
        _signed_in(client, "zz059-dump-admin", "admin-pass-0059x")
        r = client.post("/api/dump/apply", json={"item_ids": [item_id], "as_versions": [f"{item_id}:{book_id}",
                                                                                         "junk", "1:x"]}, headers=H)
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
    with session_scope() as db:
        params = json.loads(db.get(Job, job_id).params_json)
        assert params["as_versions"] == [f"{item_id}:{book_id}"]
        db.get(Job, job_id).status = "done"  # run here, below, not by the fast lane
    from tests.test_regressions_0_04 import Ctx

    ctx = Ctx()
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        organizer.apply_item(db, item)
        db.commit()
        versions: list[int] = []
        jobs._accept_as_version(ctx, db, item, book_id, versions)
        comic = db.get(Comic, comic_id)
        assert (comic.book_id, comic.file_role) == (book_id, "format") and not comic.library.is_dump
        assert set(versions) == {comic_id, book_id} and not ctx.failed
        assert not db.scalar(select(DuplicateGroup).where(DuplicateGroup.status == "pending",
                                                          DuplicateGroup.members.any(comic_id=comic_id)))
        # a book that is gone: accepted as a book of its own, the job says why
        other = import_file(db, _epub(libs / "Dump" / "Books" / "Zz059 Lonely.epub", "Zz059 Lonely"))
        it = organizer.propose(db, other)
        organizer.update_item(db, it, {"format": "book", "series": "Zz059 Lonely", "library_id": comic.library_id})
        organizer.apply_item(db, it)
        db.commit()
        jobs._accept_as_version(ctx, db, it, 10 ** 9, versions)
        assert db.get(Comic, other.id).book_id is None and "book of its own" in ctx.failed[-1][1]


def test_sidecar_keeps_the_owners_quality_choices(libs):
    from app import settings_store
    from app.services import sidecar

    with session_scope() as db:
        settings_store.set_setting(db, "write_sidecars", True)
        _lib, main, (v1,) = _book_with_versions(db, libs, "Zz059 Side", 2)
        book_versions.set_quality(db, v1, "high")
        book_versions.set_default(db, v1)
        data = sidecar.build(v1, "book")
        assert data["quality"] == {"label": "high", "default": True}
        assert "quality" not in sidecar.build(main, "book")
