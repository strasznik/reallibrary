"""Magazines: a library kind of its own (services/magazines.py). Detection in the Dump (the
intake folder, and name / embedded-title hints elsewhere, with the user's confirmation), the library layout on
accept, a rescan reading the layout back, specials, one series per title, missing issues, the startup library.
Made-up files; the names are typical shapes (Linux Magazine "lm137_epub.epub" with the embedded title
"LinuxMagazine nr 137 4LM0137", a bookazine PDF whose embedded title is only a download-site tag)."""

import json
import sys
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.api.manage import ApplyIn, _item_dict, apply_items
from app.db import session_scope
from app.models import KIND_MAGAZINE, Comic, Library, OrganizeItem, Series
from app.services import book_files, magazines, organizer, scanner
from app.services.library import comicvine_applies, missing_dump_hints
from app.services.missing import missing_numbers
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _pdf(path: Path, pages: int = 3, title: str | None = None, shade: int = 200) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("L", (300, 420), shade - 10 * i) for i in range(pages)]
    kw = {"title": title} if title else {}
    images[0].save(path, "PDF", save_all=True, append_images=images[1:], **kw)
    return path


def _mag_lib(db, libs) -> Library:
    lib = magazines.magazine_library(db)
    if lib is None:
        lib = Library(name="Magazines", path=str(libs / "Magazines"), kind=KIND_MAGAZINE, sort_order=6)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


def _dump(db, path: Path) -> tuple[Comic, OrganizeItem]:
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    db.flush()
    return comic, item


def _edited(item) -> set[str]:
    return set(json.loads(item.edited_json or "[]"))


# --- detection --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, kw, expected", [
    ("lm137_epub", {}, ("Linux Magazine", "137", False)),
    ("lm137", {}, ("Linux Magazine", "137", False)),
    ("LinuxMagazine nr 137 4LM0137", {"generic": True}, ("Linux Magazine", "137", False)),
    ("Retro Gamer 118", {}, ("Retro Gamer", "118", False)),
    ("CHIP 05/2024", {}, ("CHIP", "5", False)),
    ("CHIP 2024.05", {}, ("CHIP", "5", False)),
    ("ZappOn 2025.12", {"bare": True}, ("ZappOn", "12", False)),
    ("ZappOn 2025.12", {"generic": True}, ("ZappOn", "12", False)),
    ("Zz Report 2023-11", {"generic": True}, None),
    ("Linux Magazine nr 137", {}, ("Linux Magazine", "137", False)),
    ("Zz Tech Monthly Issue 12", {"generic": True}, ("Zz Tech Monthly", "12", False)),
    ("Zz Tech Monthly nr 7", {"generic": True}, ("Zz Tech Monthly", "7", False)),
    ("Retro Gamer 40 Pixel Heroes to Remember [2023, 5nd edition]", {"generic": True},
     ("Retro Gamer", None, True)),
    ("40 PIXEL HEROES TO REMEMBER - RETROGAMER SPECIAL", {"generic": True}, ("Retro Gamer", None, True)),
    # false positives
    ("zz-linux-przeglad-ogrodu-serwerow-dla-kazdego-wydanie-ii-jan-zorn-ebookpoint",
     {"generic": True}, None),
    ("Zz Linux. Szkice terenowe. Wydanie III", {"generic": True}, None),
    ("Bajtek Wspomnienia", {"generic": True}, None),
    ("Bajtek. Wspomnienia", {"generic": True}, None),
    ("downmagaz.net", {"generic": True}, None),
    ("Daredevil by Chip Zdarsky v01 - Know Fear (2019) (Digital)", {"special_words": False}, None),
    ("Daredevil by Chip Zdarsky Special", {"special_words": False}, None),
    ("Fahrenheit 451", {"generic": True}, None),
    ("Batman 012 (2016)", {"generic": True}, None),
    ("Linux. Biblia. Wydanie X", {"generic": True}, None),
    ("Retro Gamer 118th Anniversary", {}, ("Retro Gamer", None, True)),  # every file of this title is a magazine
    ("CHIP 118th Anniversary", {}, None),
])
def test_detection(text, kw, expected):
    guess = magazines.parse(text, **kw)
    if expected is None:
        assert guess is None
    else:
        assert guess is not None and (guess.title, guess.number, guess.special) == expected


def test_dates_topics_and_specials():
    g = magazines.parse("CHIP 05/2024")
    assert (g.number, g.year, g.month) == ("5", 2024, 5)
    # "ZappOn 2025.12" is ZappOn issue 12 of 2025, never issue 2025; the title keeps its spelling
    g = magazines.parse("ZappOn 2025.12", bare=True)
    assert (g.title, g.number, g.year, g.month) == ("ZappOn", "12", 2025, 12)
    g = magazines.parse("ZappOn 2025-10", bare=True)
    assert (g.title, g.number, g.year, g.month) == ("ZappOn", "10", 2025, 10)
    assert magazines.canonical_title("LinuxMagazine") == "Linux Magazine"
    assert magazines.canonical_title("ZappOn") == "ZappOn"
    g = magazines.parse("Linux Magazine 137 - Serwer w szafie (2024-05)")
    assert (g.number, g.year, g.month, g.topic) == ("137", 2024, 5, "Serwer w szafie")
    g = magazines.parse("Retro Gamer 40 Pixel Heroes to Remember [2023, 5nd edition]")
    assert (g.year, g.topic) == (2023, "40 Pixel Heroes to Remember")
    g = magazines.parse("40 PIXEL HEROES TO REMEMBER - RETROGAMER SPECIAL")
    assert g.topic == "40 Pixel Heroes to Remember"
    # the intake folder: everything is a magazine, a bare number is its issue
    g = magazines.parse("Zz Gazeta 17", bare=True)
    assert (g.title, g.number) == ("Zz Gazeta", "17")
    assert magazines.parse("Zz Gazeta 17") is None


def test_site_tags_are_noise():
    assert magazines.is_site_tag("downmagaz.net") and magazines.is_site_tag("www.magzdb.org")
    assert not magazines.is_site_tag("Linux Magazine") and not magazines.is_site_tag("Retro Gamer")
    assert magazines.canonical_title("downmagaz.net") is None
    assert magazines.canonical_title("LINUXMAGAZINE") == "Linux Magazine"
    assert magazines.canonical_title("retrogamer") == "Retro Gamer"


# --- startup ------------------------------------------------------------------------------------------------------

def test_startup_adds_the_library_and_the_dump_folder(libs, tmp_path):
    with session_scope() as db:
        for lib in db.scalars(select(Library).where(Library.kind == KIND_MAGAZINE)):
            db.delete(lib)  # none yet in the shared test database; another module's would hide the pass
        db.flush()
        (tmp_path / "Czasopisma").mkdir()
        assert magazines.add_magazines_library(db, tmp_path / "Magazines")
        lib = db.scalar(select(Library).where(Library.kind == KIND_MAGAZINE))
        assert (lib.name, Path(lib.path)) == ("Magazines", tmp_path / "Czasopisma")  # an existing folder is kept
        assert not magazines.add_magazines_library(db, tmp_path / "Magazines")  # once only
        db.delete(lib)
        db.flush()
    dump = tmp_path / "Dump"
    dump.mkdir()
    assert dump / "Magazines" in missing_dump_hints(dump)
    (dump / "Magazyny").mkdir()
    assert dump / "Magazines" not in missing_dump_hints(dump)  # "Magazyny" is the intake folder already
    from app import main

    from app.services.setup import DEFAULT_LIBRARIES

    source = Path(main.__file__).read_text()
    # a fresh install's defaults are the setup wizard's list (main.create_default_libraries uses it too)
    assert ("magazine", "Magazines", "Magazines", 6) in DEFAULT_LIBRARIES and '"magazines_library"' in source


# --- the Dump -----------------------------------------------------------------------------------------------------

def test_a_name_hint_in_dump_books_is_proposed_as_a_magazine_and_accepted_without_a_confirm(libs):
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        books = _books_lib(db, libs)
        path = bookfiles.make_epub(libs / "Dump" / "Books" / "lm137_epub.epub", "LinuxMagazine nr 137 4LM0137",
                                   ["Zz Redakcja"], publisher="Zz Wydawca", year=2024, language="pl")
        comic, item = _dump(db, path)
        assert comic.title == "LinuxMagazine nr 137 4LM0137"  # the file's own metadata, read as a book
        assert item.library_id == mags.id and item.library_id != books.id
        # an EPUB issue keeps the format "book" (read whole by the e-book reader, offline as a file)
        assert (item.series, item.number, item.year, item.format, item.title) == \
            ("Linux Magazine", "137", 2024, "book", None)
        assert magazines.HINT in _edited(item) and magazines.hinted(db, item)
        assert Path(item.dest_path) == Path(mags.path) / "Linux Magazine" / "2024" / "Linux Magazine 137 (2024).epub"
        assert item.message is None  # not "a book in the wrong library"
        assert _item_dict(item, comic, db)["magazine"] == {"hint": True, "special": False, "month": None,
                                                             "edition": None, "parent": None}
        assert not comicvine_applies(comic) or comic.library.is_dump  # a Dump e-book: never ComicVine anyway

        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        assert Path(comic.path) == Path(item.dest_path) and Path(comic.path).exists() and not path.exists()
        assert comic.library_id == mags.id and comic.original_name == "lm137_epub.epub"
        series = db.get(Series, comic.series_id)
        assert (series.name, comic.number, comic.year, comic.format) == ("Linux Magazine", "137", 2024, "book")
        assert not comicvine_applies(comic)


def test_accepting_a_magazine_hint_asks_nothing(libs, monkeypatch):
    """0.79: no confirm and no 428 on accept; the card's "Magazine?" chip is the cue."""
    from app import jobs

    monkeypatch.setattr(jobs, "_lane_queue", lambda job_type: type("Q", (), {"put": staticmethod(lambda _id: None)})())
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        _books_lib(db, libs)
        path = bookfiles.make_epub(libs / "Dump" / "Books" / "lm140_epub.epub", "LinuxMagazine nr 140 4LM0140",
                                   ["Zz Redakcja"], year=2024, language="pl")
        comic, item = _dump(db, path)
        assert item.library_id == mags.id and magazines.hinted(db, item)
        item_id = item.id
    assert not hasattr(magazines, "UNCONFIRMED") and "magazines_ok" not in ApplyIn.model_fields
    admin = type("U", (), {"is_admin": True, "username": "admin"})()
    with session_scope() as db:
        out = apply_items(ApplyIn(item_ids=[item_id]), db, admin)
    assert out["queued"] == 1 and out["job_id"]
    with session_scope() as db:
        assert db.get(OrganizeItem, item_id).status == "queued"


def test_switching_a_hint_back_to_books_keeps_the_manual_choice(libs):
    with session_scope() as db:
        _mag_lib(db, libs)
        books = _books_lib(db, libs)
        path = bookfiles.make_epub(libs / "Dump" / "Books" / "lm138_epub.epub", "LinuxMagazine nr 138 4LM0138",
                                   ["Zz Redakcja"], year=2024, language="pl")
        comic, item = _dump(db, path)
        assert magazines.hinted(db, item)
        organizer.update_item(db, item, {"library_id": books.id})
        db.flush()
        assert item.library_id == books.id and item.format == "book"
        assert magazines.HINT not in _edited(item) and not magazines.hinted(db, item)
        organizer.propose(db, comic)  # a later proposal pass leaves the manual choice alone
        assert item.library_id == books.id and _item_dict(item, comic, db)["magazine"] is None


def test_false_positives_stay_books(libs):
    with session_scope() as db:
        _mag_lib(db, libs)
        books = _books_lib(db, libs)
        for name, title in [("zz-linux-szkice-terenowe-wydanie-iii-zz-ebookpoint.epub",
                             "Zz Linux. Szkice terenowe. Wydanie III"),
                            ("Bajtek Wspomnienia.epub", "Bajtek. Wspomnienia")]:
            comic, item = _dump(db, bookfiles.make_epub(libs / "Dump" / "Books" / name, title, ["Zz Autor"],
                                                        language="pl"))
            assert item.library_id == books.id, name
            assert magazines.HINT not in _edited(item) and _item_dict(item, comic, db)["magazine"] is None
        # a comic by Chip Zdarsky in the Dump root is no CHIP issue
        comic, item = _dump(db, make_cbz(libs / "Dump" / "Daredevil by Chip Zdarsky 004 (2019).cbz"))
        assert db.get(Library, item.library_id).kind == "comic"


def test_a_bookazine_with_a_site_tag_title_is_a_special(libs):
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        _books_lib(db, libs)
        path = _pdf(libs / "Dump" / "Books" / "40 PIXEL HEROES TO REMEMBER - RETROGAMER SPECIAL.pdf",
                    title="downmagaz.net", shade=190)
        comic, item = _dump(db, path)
        assert item.library_id == mags.id and item.series == "Retro Gamer" and item.number is None
        assert item.title == "40 Pixel Heroes to Remember"
        assert comic.special and "downmagaz" not in (item.series or "").lower()
        assert _item_dict(item, comic, db)["magazine"]["special"] is True
        assert Path(item.dest_path) == Path(mags.path) / "Retro Gamer" / "Specials" / \
            "Retro Gamer - 40 Pixel Heroes to Remember.pdf"
        organizer.apply_item(db, item, allow_duplicate=True)
        db.commit()
        db.refresh(comic)
        assert comic.special and db.get(Series, comic.series_id).name == "Retro Gamer"


def test_dump_magazines_folder_is_always_a_magazine_and_specials_join_the_issues(libs):
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        issue, item = _dump(db, make_cbz(libs / "Dump" / "Magazines" / "Retro Gamer" / "Retro Gamer 118.cbz"))
        assert item.library_id == mags.id and (item.series, item.number) == ("Retro Gamer", "118")
        assert magazines.HINT not in _edited(item) and not magazines.hinted(db, item)
        assert not comicvine_applies(issue)
        assert Path(item.dest_path) == Path(mags.path) / "Retro Gamer" / "Retro Gamer 118.cbz"  # no year known
        organizer.apply_item(db, item)
        db.commit()
        special_path = _pdf(libs / "Dump" / "Magazines" /
                            "Retro Gamer 40 Pixel Heroes to Remember [2023, 5nd edition].pdf", shade=170)
        special, sitem = _dump(db, special_path)
        assert special.special and (sitem.series, sitem.number, sitem.year) == ("Retro Gamer", None, 2023)
        assert sitem.title == "40 Pixel Heroes to Remember"
        assert Path(sitem.dest_path) == Path(mags.path) / "Retro Gamer" / "Specials" / \
            "Retro Gamer - 40 Pixel Heroes to Remember, 5th Edition (2023).pdf"
        organizer.apply_item(db, sitem)
        db.commit()
        db.refresh(issue)
        db.refresh(special)
        assert special.series_id == issue.series_id  # the special is in the magazine's series

        chip, citem = _dump(db, _pdf(libs / "Dump" / "Magazines" / "CHIP 05-2024.pdf", shade=150))
        assert (citem.series, citem.number, citem.year, chip.month) == ("CHIP", "5", 2024, 5)
        assert Path(citem.dest_path) == Path(mags.path) / "CHIP" / "2024" / "CHIP 005 (2024-05).pdf"

        # "ZappOn 2025.12.pdf" = ZappOn issue 12 of 2025 (not issue 2025)
        game, gitem = _dump(db, _pdf(libs / "Dump" / "Magazines" / "ZappOn 2025.12.pdf", shade=160))
        assert (gitem.series, gitem.number, gitem.year, game.month) == ("ZappOn", "12", 2025, 12)
        assert Path(gitem.dest_path) == Path(mags.path) / "ZappOn" / "2025" / "ZappOn 012 (2025-12).pdf"


# --- the library ----------------------------------------------------------------------------------------------------

def test_a_rescan_reads_the_layout_back_and_one_title_is_one_series(libs):
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        root = Path(mags.path) / "Zz Monthly"
        new = _pdf(root / "2024" / "Zz Monthly 250 (2024-06).pdf", shade=140)
        old = _pdf(root / "2012" / "Zz Monthly 120 (2012-01).pdf", shade=130)
        plain = make_cbz(root / "Zz Monthly 007.cbz")
        special = _pdf(root / "Specials" / "Zz Monthly - Best of the Nineties (1999).pdf", shade=120)
        rows = [scanner.process_file(db, mags, p, p.stat()) for p in (new, old, plain, special)]
        db.flush()
        got = [(c.series_name, c.number, c.year, c.month, c.special, c.format) for c in rows]
        assert got == [("Zz Monthly", "250", 2024, 6, False, "issue"),
                       ("Zz Monthly", "120", 2012, 1, False, "issue"),
                       ("Zz Monthly", "7", None, None, False, "issue"),
                       ("Zz Monthly", None, 1999, None, True, "issue")]
        assert rows[3].title == "Best of the Nineties"
        assert len({c.series_id for c in rows}) == 1  # one series per title, never runs by year
        assert all(c.meta_status == "skipped" for c in rows)

        # an accepted issue's sidecar keeps its topic; without the sidecar the name still gives number and date
        sidecar = Path(str(new) + ".comicvine.json")
        rows[0].title = "Zz Kubernetes"
        from app.services.library import save_sidecar

        save_sidecar(db, rows[0])
        db.flush()
        again = scanner.process_file(db, mags, new, new.stat(), force=True)
        assert (again.number, again.year, again.month, again.title) == ("250", 2024, 6, "Zz Kubernetes")
        if sidecar.exists():
            sidecar.unlink()
        again = scanner.process_file(db, mags, new, new.stat(), force=True)
        assert (again.series_name, again.number, again.year, again.month) == ("Zz Monthly", "250", 2024, 6)


def test_one_issue_in_two_formats_is_one_item(libs):
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        folder = Path(mags.path) / "Zz Formats" / "2024"
        epub = bookfiles.make_epub(folder / "Zz Formats 012 (2024-03).epub", "Zz Formats 12", ["Zz"], year=2024)
        pdf = _pdf(folder / "Zz Formats 012 (2024-03).pdf", shade=110)
        a = scanner.process_file(db, mags, epub, epub.stat())
        b = scanner.process_file(db, mags, pdf, pdf.stat())
        book_files.regroup(db, mags, folder)
        db.flush()
        assert (a.number, b.number, a.format, b.format) == ("12", "12", "book", "issue")
        assert b.book_id == a.id and b.file_role == "format" and b.series_id is None  # listed once, as the EPUB


def test_missing_issues_start_at_the_first_owned(libs):
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        root = Path(mags.path) / "Zz Gaps" / "2024"
        rows = [scanner.process_file(db, mags, p, p.stat())
                for p in (_pdf(root / "Zz Gaps 249 (2024-05).pdf", shade=100),
                          _pdf(root / "Zz Gaps 252 (2024-08).pdf", shade=90))]
        db.flush()
        series = db.get(Series, rows[0].series_id)
        assert [m["number"] for m in missing_numbers(series, rows)] == ["250", "251"]


def test_a_site_tag_is_never_a_book_title(libs):
    """The book scan too: a PDF whose embedded title is a download-site tag is named after its file name."""
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = _pdf(Path(books.path) / "Zz Author" / "Zz Real Title.pdf", title="downmagaz.net", shade=80)
        comic = scanner.process_file(db, books, path, path.stat())
        db.flush()
        assert "downmagaz" not in (comic.title or "").lower()
        assert "downmagaz" not in (comic.series_name or "").lower()
        assert "Zz Real Title" in (comic.title or "")


# --- review ----------------------------------------------------------------------------------------------

def test_another_format_of_an_issue_takes_the_library_issue_name(libs):
    """"lm137_epub.epub" names no month, the PDF already filed did: the EPUB goes next to it under its name (one item),
    not to "Linux Magazine 137 (2024).epub" (a second one)."""
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        filed = _pdf(Path(mags.path) / "Zz Pair" / "2024" / "Zz Pair 249 (2024-05).pdf", shade=60)
        scanner.process_file(db, mags, filed, filed.stat())
        other = _pdf(Path(mags.path) / "Zz Pair" / "2019" / "Zz Pair 249 (2019-02).pdf", shade=50)
        scanner.process_file(db, mags, other, other.stat())  # another year's 249: not this issue
        db.flush()
        path = bookfiles.make_epub(libs / "Dump" / "Magazines" / "Zz Pair" / "Zz Pair 249.epub", "Zz Pair 249",
                                   ["Zz Redakcja"], year=2024)
        comic, item = _dump(db, path)
        assert (item.series, item.number, item.year) == ("Zz Pair", "249", 2024)
        assert Path(item.dest_path) == filed.with_suffix(".epub")
        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        pdf_row = db.scalar(select(Comic).where(Comic.path == str(filed)))
        assert pdf_row.book_id == comic.id or comic.book_id == pdf_row.id  # one item


def test_magazine_epubs_are_no_books_for_book_names(libs):
    from app.services import book_titles

    with session_scope() as db:
        _mag_lib(db, libs)
        _books_lib(db, libs)
        intake, _ = _dump(db, bookfiles.make_epub(libs / "Dump" / "Magazines" / "Zz Folder" / "Zz Folder 12.epub",
                                                  "Zz Folder 12", []))
        hinted, item = _dump(db, bookfiles.make_epub(libs / "Dump" / "Books" / "lm139_epub.epub",
                                                     "LinuxMagazine nr 139 4LM0139", ["Zz Redakcja"], year=2024))
        assert magazines.hinted(db, item)
        ids = {c.id for c, _ in book_titles.dump_candidates(db)}
        assert intake.id not in ids and hinted.id not in ids
        # no folder hint as the author of an issue without dc:creator ("Dump/Magazines/<Title>/...")
        assert json.loads(intake.creators_json or "{}").get("author") in (None, [])


def test_magazine_coverage_counts_epub_issues_from_the_first_owned(libs):
    """An EPUB issue (format "book") had no owned mark, the map started at #1, and missing
    tiles carried a year guessed from another issue."""
    from app.services.coverage import series_coverage

    with session_scope() as db:
        mags = _mag_lib(db, libs)
        root = Path(mags.path) / "Zz Cover" / "2024"
        epub = bookfiles.make_epub(root / "Zz Cover 249 (2024-05).epub", "Zz Cover 249", ["Zz"], year=2024)
        rows = [scanner.process_file(db, mags, epub, epub.stat())]
        rows.append(scanner.process_file(db, mags, (p := _pdf(root / "Zz Cover 252 (2024-08).pdf", shade=40)),
                                         p.stat()))
        db.flush()
        assert rows[0].format == "book"
        cov = series_coverage("Zz Cover", rows, magazine=True)
        assert [(n["n"], n["status"]) for n in cov["numbers"]] == [("249", "issue"), ("250", "missing"),
                                                                    ("251", "missing"), ("252", "issue")]
        assert (cov["min"], cov["max"]) == ("249", "252")
        series = db.get(Series, rows[0].series_id)
        assert all(m["run_year"] is None for m in missing_numbers(series, rows))


def test_tidy_up_keeps_the_magazine_layout(libs):
    """Regression: "Tidy up folders" moved every issue into "<Title>/<Title>/" (the comic template)."""
    from app.services import reorganize

    with session_scope() as db:
        mags = _mag_lib(db, libs)
        root = Path(mags.path) / "Zz Tidy Monthly"
        placed = [_pdf(root / "2024" / "Zz Tidy Monthly 250 (2024-06).pdf", shade=141),
                  make_cbz(root / "Zz Tidy Monthly 007.cbz"),
                  _pdf(root / "Specials" / "Zz Tidy Monthly - Best Of (1999).pdf", shade=121)]
        stray = _pdf(root / "Zz Tidy Monthly 251 (2024-07).pdf", shade=151)
        for p in placed + [stray]:
            scanner.process_file(db, mags, p, p.stat())
        db.flush()
        moves = {m["from"]: m["to"] for m in reorganize.plan(db, mags.id)}
        assert moves == {"Zz Tidy Monthly/Zz Tidy Monthly 251 (2024-07).pdf":
                         "Zz Tidy Monthly/2024/Zz Tidy Monthly 251 (2024-07).pdf"}


def test_dump_proposals_are_refreshed_once_more_after_the_magazine_date_fix():
    from app.services import dump_repropose

    assert dump_repropose.PASS_KEY == "dump_repropose_2026_12_22"  # the titles and specials of magazine_titles.json


# --- 0.90 fixes -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, kw, expected", [
    # dated weeklies: the date is the identity, two weeks of one month are two issues
    ("Zz Weekly 2024.11.16", {"generic": True}, ("Zz Weekly", "2024-11-16", 2024, 11)),
    ("Zz Weekly 2024.11.23", {"generic": True}, ("Zz Weekly", "2024-11-23", 2024, 11)),
    ("Zz Weekly 16.11.2024", {"generic": True}, ("Zz Weekly", "2024-11-16", 2024, 11)),
    ("Zz Weekly 2024-11-16", {"bare": True}, ("Zz Weekly", "2024-11-16", 2024, 11)),
    ("Zz Weekly 2024-11-16", {"generic": True}, None),  # a dash only in the intake folder
    ("CHIP 2024.11.16", {}, ("CHIP", "2024-11-16", 2024, 11)),
    ("CHIP 2024.02.30", {}, ("CHIP", "2", 2024, 2)),  # no such day: the month
    # double issues: "7-8", the cover month the first
    ("CHIP 07-08/2024", {}, ("CHIP", "7-8", 2024, 7)),
    ("CHIP 2024.07-08", {}, ("CHIP", "7-8", 2024, 7)),
    ("Zz Pixel 2025.01-02", {"generic": True}, ("Zz Pixel", "1-2", 2025, 1)),
    ("Zz Pixel 2025.01-02", {"bare": True}, ("Zz Pixel", "1-2", 2025, 1)),
    # the intake folder: past 12 it is the issue of that year
    ("Zz Action 2024.13", {"bare": True}, ("Zz Action", "13", 2024, None)),
    ("Zz Polityka 2024.47", {"bare": True}, ("Zz Polityka", "47", 2024, None)),
    ("CHIP 2024.13", {}, ("CHIP", "13", 2024, None)),
    ("Zz Polityka 2024.47", {"generic": True}, None),
    # outside the intake: a date alone needs nothing but noise after it, and no number ending the title
    ("Windows 11 2024.05 poradnik", {"generic": True}, None),
    ("Python 3.12 2024.01 Guide", {"generic": True}, None),
    ("ISO 9001 2015.09", {"generic": True}, None),
    ("Zz Report 2024.05 Annual Summary", {"generic": True}, None),
    ("ZappOn 2025.12 PL", {"generic": True}, ("ZappOn", "12", 2025, 12)),
    ("ZappOn 2025.12 (true pdf)", {"generic": True}, ("ZappOn", "12", 2025, 12)),
    ("Zz Monthly 05/2024", {"generic": True}, ("Zz Monthly", "5", 2024, 5)),
    ("Windows 11 2024.05 poradnik", {"bare": True}, ("Windows 11", "5", 2024, 5)),  # the intake: a magazine
])
def test_dates_doubles_and_false_magazines(text, kw, expected):
    guess = magazines.parse(text, **kw)
    if expected is None:
        assert guess is None
    else:
        assert guess is not None and (guess.title, guess.number, guess.year, guess.month) == expected


def test_dated_weeklies_and_double_issues_get_names_of_their_own(libs):
    assert magazines.file_stem_for("Zz Weekly", "2024-11-16", 2024, 11, False, None) == "Zz Weekly (2024-11-16)"
    assert magazines.file_stem_for("Zz Monthly", "7-8", 2024, 7, False, None) == "Zz Monthly 007-008 (2024-07)"
    from app.services.filename_parser import number_value

    # numbers that are dates or double issues have no number value: no missing-issue gaps from them
    assert number_value("2024-11-16") is None and number_value("7-8") is None
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        a, aitem = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Weekly 2024.11.16.pdf", shade=110))
        b, bitem = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Weekly 2024.11.23.pdf", shade=115))
        assert Path(aitem.dest_path) == Path(mags.path) / "Zz Weekly" / "2024" / "Zz Weekly (2024-11-16).pdf"
        assert Path(bitem.dest_path) == Path(mags.path) / "Zz Weekly" / "2024" / "Zz Weekly (2024-11-23).pdf"
        organizer.apply_item(db, aitem)
        db.commit()
        bitem = organizer.propose(db, b)  # the first one in the library: still another issue
        db.flush()
        assert Path(bitem.dest_path).name == "Zz Weekly (2024-11-23).pdf"
        organizer.apply_item(db, bitem)
        db.commit()
        # a rescan reads both names back
        root = Path(mags.path) / "Zz Weekly" / "2024"
        dbl = _pdf(Path(mags.path) / "Zz Monthly" / "2024" / "Zz Monthly 007-008 (2024-07).pdf", shade=105)
        rows = [scanner.process_file(db, mags, p, p.stat(), force=True)
                for p in (root / "Zz Weekly (2024-11-16).pdf", root / "Zz Weekly (2024-11-23).pdf", dbl)]
        db.flush()
        assert [(c.series_name, c.number, c.year, c.month) for c in rows] == [
            ("Zz Weekly", "2024-11-16", 2024, 11), ("Zz Weekly", "2024-11-23", 2024, 11), ("Zz Monthly", "7-8", 2024, 7)]


def test_a_dated_book_in_dump_books_stays_a_book(libs):
    with session_scope() as db:
        _mag_lib(db, libs)
        books = _books_lib(db, libs)
        for name in ("Windows 11 2024.05 poradnik.pdf", "Python 3.12 2024.01 Guide.pdf", "ISO 9001 2015.09.pdf"):
            comic, item = _dump(db, _pdf(libs / "Dump" / "Books" / name, shade=90))
            assert item.library_id == books.id, name
            assert magazines.HINT not in _edited(item)


def test_a_year_and_a_month_after_the_folders_title_are_the_cover_date(libs):
    lib = Library(name="Zz", path=str(libs / "ZzMags"), kind=KIND_MAGAZINE)
    g = magazines._layout_guess(lib, libs / "ZzMags" / "Zz" / "Zz 2024-05.pdf")
    assert (g.number, g.year, g.month) == ("5", 2024, 5)  # never number 2024 nor a double issue "2024-5"


@pytest.mark.parametrize("name, known, year, month", [
    ("zzwydaw-zzrowerki-2012_01", "Zz Rowerki", 2012, 1),
    ("zzwydaw-zzrowerki-2012_12", "Zz Rowerki", 2012, 12),
    ("Zz_Rowerki_2014_06", None, 2014, 6),
])
def test_year_underscore_month_is_the_cover_month_not_the_number(name, known, year, month):
    """A name like "zzwydaw-zzrowerki-2012_01" was filed as issue 2012 without a month; the underscore
    between a year and a month is a date separator, so the issue is the month of that year."""
    guess = magazines.parse(name, known=known, bare=True)
    assert guess is not None
    assert (guess.number, guess.year, guess.month) == (str(month), year, month)


def test_underscores_elsewhere_still_read_as_spaces():
    assert magazines.parse("Retro_Gamer_118", bare=True).number == "118"
    assert magazines.parse("lm137_epub").number == "137"
