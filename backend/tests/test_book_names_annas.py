"""Anna's Archive file names read in full (books.parse_book_filename:
every author, the publisher, the year of the edition part, the ISBN, also from names cut by the length limit), the
scanner using them, and the one-time pass over books read before (services/book_names.py). Every name below is made
up in the shapes the real ones have; the ISBNs are made up too (only their check digits are right)."""

import json

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem
from app.services import book_names
from app.services.books import parse_book_filename
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

I1, I2, I3, I4 = "9780000000019", "9780000000026", "9780000000033", "9788300000012"
MD5 = "0123456789abcdef0123456789abcdef"


def p(stem: str) -> dict:
    return {k: v for k, v in parse_book_filename(stem).items() if v not in (None, [])}


def test_cut_name_without_tag_and_with_a_short_md5():
    # the file-name limit cut the authors after a given name, the md5 to 30 digits and the tag away
    got = p(f"The Art of Zzyx Adventures -- Anna Kowal; Peter Zorn; Lena Brink; Mike -- Third Edition, None -- "
            f"Zzyx Books -- isbn13 {I1} -- {MD5[:30]}")
    assert got == {"title": "The Art of Zzyx Adventures", "author": "Anna Kowal",
                   "authors": ["Anna Kowal", "Peter Zorn", "Lena Brink"], "publisher": "Zzyx Books", "isbn": I1,
                   "edition": "3rd Edition"}


def test_year_from_the_place_part_and_the_publisher():
    got = p(f"The Zzyx That Weren't -- Frank Zzyx -- Bath, United Kingdom, 2020 -- Zzyx Books Ltd -- isbn13 {I2} -- "
            f"{MD5} -- Anna’s Archive")
    assert got == {"title": "The Zzyx That Weren't", "author": "Frank Zzyx", "authors": ["Frank Zzyx"], "year": 2020,
                   "publisher": "Zzyx Books Ltd", "isbn": I2}


def test_polish_company_and_a_cut_tag():
    got = p(f"Zzyxia_ Subiektywny przewodnik -- Jan Zzyx Anna Zzyx-Kowal -- 2020 -- Wydawnictwo Zzyx sp_ z o_o_ -- "
            f"isbn13 {I4} -- {MD5} -- Anna’s A")
    assert got["title"] == "Zzyxia: Subiektywny przewodnik" and got["year"] == 2020 and got["isbn"] == I4
    assert got["publisher"] == "Wydawnictwo Zzyx sp. z o.o."
    assert got["authors"] == ["Jan Zzyx Anna Zzyx-Kowal"]  # one string: nothing says where one name ends


def test_surname_first_no_isbn_and_a_number_in_the_title():
    got = p(f"The Zzyx Console 2_0 -- Zorn, Evan -- 2021 -- Zzyx Press -- {MD5} -- Anna’s Archive")
    assert got == {"title": "The Zzyx Console 2.0", "author": "Evan Zorn", "authors": ["Evan Zorn"], "year": 2021,
                   "publisher": "Zzyx Press"}
    got = p(f"Zzyx 53 Stations of 1801_ Premium -- Anna Brink & Eric Zorn -- Zzyx 53 Stations of 1801, 2020 -- "
            f"Zzyx Clan -- isbn13 {I3} -- {MD5} -- Anna’s Archive")
    assert got["year"] == 2020 and got["authors"] == ["Anna Brink", "Eric Zorn"] and got["publisher"] == "Zzyx Clan"
    assert got["title"] == "Zzyx 53 Stations of 1801: Premium"


def test_publisher_placeholders_and_cut_parts():
    got = p(f"Love Zzyx_ Recipes From Our Kitchen [A -- Zorn, Anna & Brink, Aaron -- Zzyx House LLC, [N_p_], -- "
            f"isbn13 {I1} -- {MD5} -- Anna’s Archive")
    assert got["title"] == "Love Zzyx: Recipes From Our Kitchen"
    assert got["publisher"] == "Zzyx House LLC" and "year" not in got
    assert got["authors"] == ["Anna Zorn", "Aaron Brink"]
    got = p(f"Zzyx Tales -- Mia Zorn -- Zzyx Source Inc_ (Tier 3), Tokyo, 2021 -- Zzyx Publishing (Zorn -- {I2} -- "
            f"{MD5} -- Anna’s Archive (1)")
    assert (got["year"], got["publisher"], got["isbn"]) == (2021, "Zzyx Publishing", I2)  # bare ISBN part, "(1)" tag
    got = p(f"Zzyx Tales -- Mia Zorn -- Lightning Source Inc_ (Tier 3), -- {I2} -- {MD5} -- Anna’s Archive")
    assert "publisher" not in got  # the printer, not the publisher
    got = p(f"Zzyx Mythology_ A Guide -- Arthur Zorn -- null, null, 2024 -- null -- {MD5} -- Anna’s Archive")
    assert got["year"] == 2024 and "publisher" not in got
    got = p(f"Zzyx Garden -- Unknown -- null, null, 2024 -- null -- {MD5} -- Anna’s Archive")
    assert "authors" not in got and got["title"] == "Zzyx Garden"


def test_author_lists():
    def authors(field: str) -> list[str]:
        return parse_book_filename(f"Zzyx Title -- {field} -- 2020 -- Zzyx Press -- {MD5} -- Anna’s Archive")["authors"]

    assert authors("Kerr, Alan, Zorn, Kathy Ann") == ["Alan Kerr", "Kathy Ann Zorn"]
    assert authors("William Scott Zorn, Steven Brink") == ["William Scott Zorn", "Steven Brink"]
    assert authors("Zorn, Zbigniew, 1929-2005") == ["Zbigniew Zorn"]
    assert authors("Brink, Wiesław (1956- ), Wydawnictwo Zzyx Włodzimierz") == ["Wiesław Brink"]
    assert authors("Sam Zorn; Steve Brink; Zzyx Books") == ["Sam Zorn", "Steve Brink"]  # the company goes
    assert authors("Zzyx Books") == ["Zzyx Books"]  # nobody else: it stays
    assert authors("Mila Zorn; illustrated by Kazu Brink") == ["Mila Zorn", "Kazu Brink"]
    assert authors("Miki Zorn (Translated by Cath Brink)") == ["Miki Zorn"]
    assert authors("Louis G_ Zorn and R_ W_ Brink") == ["Louis G. Zorn", "R. W. Brink"]
    assert authors("Leigh, Peter, author") == ["Peter Leigh"]
    assert authors("Ann Zorn; Ken Brink; Jun'ichi") == ["Ann Zorn", "Ken Brink", "Jun'ichi"]  # not a known given name
    assert authors("Yong, Olive;") == ["Olive Yong"]


def test_title_only_name_and_other_shapes_untouched():
    assert p("Zzyx Fundamentals_ A Comprehensive  -- Anna’s Archive") == {"title": "Zzyx Fundamentals: A Comprehensive"}
    # "Author - Title" names are never read as Anna's Archive names
    assert p("Andrzej Zzyx - Quo vadis (2001)") == {"author": "Andrzej Zzyx", "authors": ["Andrzej Zzyx"],
                                                     "title": "Quo vadis", "year": 2001}
    assert p("Zzyx -- Part Two")["title"] == "Zzyx -- Part Two"  # no tag, md5 or ISBN: not that shape
    assert p(f"Zzyx Title ({I1})")["isbn"] == I1


def test_scanner_takes_every_author_and_the_publisher(libs):  # noqa: F811
    name = (f"Zzyx Scanned Book -- Anna Kowal; Peter Zorn -- London, 2019 -- Zzyx Press -- isbn13 {I3} -- {MD5} -- "
            "Anna’s Archive.txt")
    path = libs / "Dump" / "Books" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("zzyx")
    try:
        with session_scope() as db:
            comic = import_file(db, path)
            assert (comic.title, comic.year, comic.publisher_name, comic.isbn) == ("Zzyx Scanned Book", 2019,
                                                                                  "Zzyx Press", I3)
            assert json.loads(comic.creators_json)["author"] == ["Anna Kowal", "Peter Zorn"]
            db.delete(comic)
    finally:
        path.unlink()


OLD_NAME = (f"Zzyx Old Book -- Mia Zorn; Ola Brink -- Bath, 2018 -- Zzyx Books Ltd -- isbn13 {I2} -- {MD5[:30]}")


@pytest.fixture
def old_rows(libs, tmp_path):  # noqa: F811
    """Rows as older versions stored them: a Dump book whose title is the whole cut name (its series and title were
    edited by hand in the proposal), and a library book with a locked year."""
    ids = []
    with session_scope() as db:
        sidecars = settings_store.get_setting(db, "write_sidecars")
        settings_store.set_setting(db, "write_sidecars", False)
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        books = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if books is None:
            books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
            db.add(books)
            db.flush()
        a = Comic(path=str(tmp_path / f"{OLD_NAME}.pdf"), library_id=dump.id, file_name=f"{OLD_NAME}.pdf",
                  file_ext=".pdf", format="book", series_name=OLD_NAME, title=OLD_NAME)
        name_b = f"Zzyx Lib Book -- Kai Zorn -- 2001 -- Zzyx Press -- {MD5} -- Anna’s Archive"
        b = Comic(path=str(tmp_path / f"{name_b}.epub"), library_id=books.id, file_name=f"{name_b}.epub",
                  file_ext=".epub", format="book", series_name="Zzyx Lib Book", title="Zzyx Lib Book", year=1999,
                  locked_fields_json='["year"]')
        db.add_all([a, b])
        db.flush()
        db.add(OrganizeItem(comic_id=a.id, series="Zzyx Edited Series", title="Zzyx Edited Title",
                            edited_json='["series", "title"]'))
        ids = [a.id, b.id]
    yield ids
    with session_scope() as db:
        for cid in ids:
            if (c := db.get(Comic, cid)) is not None:
                db.delete(c)
        settings_store.set_setting(db, "write_sidecars", sidecars)


def test_one_time_pass_fills_only_what_nobody_filled(old_rows):
    a, b = old_rows
    with session_scope() as db:
        out = book_names.refill_all(db)
    assert a in out["changed"] and out["changed_dump"].count(a) == 1 and b in out["changed"]
    with session_scope() as db:
        ca, cb = db.get(Comic, a), db.get(Comic, b)
        assert (ca.title, ca.series_name, ca.year, ca.publisher_name, ca.isbn) == (
            "Zzyx Old Book", "Zzyx Old Book", 2018, "Zzyx Books", I2)  # no legal form (publishers.clean_name)
        assert json.loads(ca.creators_json)["author"] == ["Mia Zorn", "Ola Brink"]
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == a))
        assert (item.series, item.title) == ("Zzyx Edited Series", "Zzyx Edited Title")  # the edited values stay
        assert cb.year == 1999 and cb.publisher_name == "Zzyx Press"  # locked year kept, empty publisher filled
        ca.publisher_name = "Zzyx Edited Publisher"
    with session_scope() as db:
        assert book_names.refill_all(db)["changed"] == []  # nothing is written twice, a value is never replaced
        assert db.get(Comic, a).publisher_name == "Zzyx Edited Publisher"


def test_startup_pass_runs_once_and_reproposes_the_dump_books(old_rows, monkeypatch):
    from app import jobs, main

    queued = []
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda ids=None: queued.append(ids))
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != "book_names_annas"])
    main._book_names_once()
    assert queued and old_rows[0] in queued[0] and old_rows[1] not in queued[0]
    with session_scope() as db:
        assert "book_names_annas" in settings_store.get_setting(db, "_startup_passes_done")
        db.get(Comic, old_rows[0]).year = None
    main._book_names_once()
    assert len(queued) == 1
    with session_scope() as db:
        assert db.get(Comic, old_rows[0]).year is None  # remembered: not run again
