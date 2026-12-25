"""Which catalogue record an item takes, by which of its ISBNs it asks, what a new ISBN empties (``services/isbn_lookup.py``),
and the one-time pass that offers a new reading. The catalogues are functions of this file; every title, name and number
is made up."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, select, text

from app import jobs, migrations, settings_store
from app.db import session_scope
from app.models import Comic, ContentsText, IsbnCache, Library, Proposal, Series, utcnow
from app.services import contents_text, isbn, isbn_lookup, proposals, upgrades
from app.services.library import lock
from tests.test_isbn_pages import make
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_isbn_lookup import Ctx

MAIN, PRINT, EBOOK, THIRD, ADVERT = (make(f"9781000990{i:02d}") for i in range(1, 6))
POLISH = make("978830009901")


def record(title: str, **values) -> dict:
    return {"source": "openlibrary", "title": title, "authors": [], "publisher": None, "year": None, "pages": None,
            "subjects": [], "language": None, "description": None, "series": None, "volume": None, "cover_url": None,
            "url": None, **values}


class Catalogue:
    """Open Library and the National Library: ``known`` ISBN -> record; ``asked`` in order; ``down``: no answer."""

    def __init__(self):
        self.known: dict[str, dict] = {}
        self.asked: list[tuple[str, str]] = []
        self.down: set[str] = set()

    def fetcher(self, source):
        def fetch(isbn_13):
            self.asked.append((source, isbn_13))
            if isbn_13 in self.down:
                raise isbn_lookup.Unavailable("down")
            found = self.known.get(isbn_13)
            return found | {"source": source} if found else None
        return fetch


@pytest.fixture
def catalogue(monkeypatch):
    fake = Catalogue()
    isbn_lookup.reset_state()
    monkeypatch.setattr(isbn_lookup, "FETCHERS", {s: fake.fetcher(s) for s in isbn_lookup.SOURCES})
    with session_scope() as db:
        db.execute(delete(IsbnCache))
        settings_store.set_setting(db, isbn_lookup.SETTING_PAUSE, {})
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, "")
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, True)
    yield fake
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, False)
        db.execute(delete(IsbnCache))


@pytest.fixture
def item(libs, tmp_path):  # noqa: F811
    """Makes items: ``item("book", "Night Harbor", isbn=..., ...)`` -> its id."""
    made = []

    def make_one(kind: str, title: str, **fields) -> int:
        with session_scope() as db:
            lib = db.scalar(select(Library).where(Library.kind == kind, Library.is_dump.is_(False)))
            if lib is None:
                lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
                db.add(lib)
                db.flush()
            ext = ".epub" if kind == "book" else ".cbz"
            path = tmp_path / f"{len(made)} {title}{ext}"
            path.write_bytes(b"x")
            comic = Comic(**{"path": str(path), "library_id": lib.id, "file_name": f"{title}{ext}", "file_ext": ext,
                             "format": "book" if kind == "book" else "tpb", "title": title, "series_name": title,
                             "isbn_source": "epub" if kind == "book" else "indicia", "meta_status": "matched",
                             "cover_source": "file", "cover_width": 600, "cover_height": 900, "page_count": 120, **fields})
            db.add(comic)
            db.flush()
            made.append(comic.id)
            return comic.id

    yield make_one
    with session_scope() as db:
        db.execute(delete(Proposal).where(Proposal.comic_id.in_(made)))
        db.execute(delete(ContentsText).where(ContentsText.comic_id.in_(made)))
        for comic in db.scalars(select(Comic).where(Comic.id.in_(made))):
            comic.tags = []
            db.delete(comic)
        db.flush()
        db.execute(delete(Series).where(Series.name.like("Zq %"), Series.id.not_in(
            select(Comic.series_id).where(Comic.series_id.is_not(None)))))


def look_up(comic_id: int, **kw) -> list[str]:
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        answer = isbn_lookup.ask(db, comic, **kw)
        db.commit()
        return isbn_lookup.apply(db, comic, answer)


def detail(comic_id: int) -> dict:
    with session_scope() as db:
        return isbn_lookup.detail(db.get(Comic, comic_id))


# --- another book's record ------------------------------------------------------------------------------------------

def test_a_record_of_another_book_fills_nothing(catalogue, item):
    catalogue.known[MAIN] = record("The Glass Garden", authors=["Luc Morel"], year=2009, pages=200, description="Roses.")
    cid = item("book", "Night Harbor", isbn=MAIN, creators_json='{"author": ["Dana Quill"]}')
    assert look_up(cid) == []
    got = detail(cid)
    assert (got["status"], got["sources"]["openlibrary"], got["other"]) == ("none", "none", {"openlibrary": "The Glass Garden"})
    with session_scope() as db:
        assert (db.get(Comic, cid).year, db.get(Comic, cid).print_pages) == (None, None)


def test_the_users_own_isbn_is_not_doubted(catalogue, item):
    catalogue.known[MAIN] = record("The Glass Garden", authors=["Luc Morel"], year=2009)
    cid = item("book", "Night Harbor", isbn=MAIN, isbn_source="manual", isbn_alternates=json.dumps([PRINT]))
    assert look_up(cid) == ["year", "authors"] and detail(cid)["other"] == {}
    # ... and no other number is asked for it
    catalogue.known.clear()
    cid = item("book", "Night Harbor", isbn=THIRD, isbn_source="manual", isbn_alternates=json.dumps([PRINT]))
    assert look_up(cid) == [] and ("openlibrary", PRINT) not in catalogue.asked


# --- the other ISBNs of an item -------------------------------------------------------------------------------------

def test_the_print_isbn_is_asked_when_nobody_knows_the_own_one(catalogue, item):
    catalogue.known[PRINT] = record("Night Harbor", year=2009, pages=200)
    cid = item("book", "Night Harbor", isbn=EBOOK, isbn_alternates=json.dumps([PRINT, THIRD]))
    assert look_up(cid) == ["year", "print_pages"]
    assert catalogue.asked == [("openlibrary", EBOOK), ("openlibrary", PRINT)]
    got = detail(cid)
    assert (got["status"], got["record_isbn"]) == ("found", PRINT)
    with session_scope() as db:
        assert db.get(Comic, cid).isbn == EBOOK  # its own number stays


def test_at_most_two_others_each_asked_once(catalogue, item):
    numbers = [make(f"97810009910{i}") for i in range(4)]
    cid = item("book", "Night Harbor", isbn=MAIN, isbn_alternates=json.dumps(numbers))
    assert look_up(cid) == [] and detail(cid)["status"] == "none"
    assert [n for _, n in catalogue.asked] == [MAIN, *numbers[:2]]
    with session_scope() as db:  # however old the answers are, and also on the user's "Fetch by ISBN"
        db.query(IsbnCache).update({IsbnCache.fetched_at: utcnow() - timedelta(days=400)})
    catalogue.asked.clear()
    look_up(cid, fresh=True)
    assert [n for _, n in catalogue.asked] == [MAIN]


def test_a_catalogue_that_cannot_be_asked_comes_first(catalogue, item):
    """The item waits for it; nothing else is asked meanwhile, and a later answer about another ISBN counts then."""
    catalogue.down = {MAIN}
    cid = item("book", "Night Harbor", isbn=MAIN, isbn_alternates=json.dumps([PRINT]))
    look_up(cid)
    assert catalogue.asked == [("openlibrary", MAIN)] and detail(cid)["status"] is None
    catalogue.down = {PRINT}
    look_up(cid)
    assert detail(cid)["status"] is None and detail(cid)["sources"] == {"openlibrary": "unavailable", "google": "skipped"}


def test_which_other_isbns_are_asked(catalogue, item):
    advert = f"Also available: The Quiet Tide, ISBN {ADVERT}. Night Harbor, ISBN {THIRD}."
    page = (f"© 2021 Moonlit Press. All rights reserved. First printing. ISBN {EBOOK} (ebook) ISBN {MAIN} (digital) "
            f"ISBN {PRINT} (paperback)")
    cid = item("comic", "Night Harbor", isbn=EBOOK, isbn_alternates=json.dumps([ADVERT, POLISH, MAIN]))
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert isbn.own_alternates(comic) == [ADVERT, MAIN]  # no page kept; not the one of another country
        contents_text.keep(db, comic, [advert, page])
        db.flush()
        assert isbn.own_alternates(comic) == [PRINT, MAIN]  # print first, not an advertised book's
        comic.isbn = make("978410009901")  # Japanese publishers print English books
        assert isbn.own_alternates(comic) == [PRINT, EBOOK, MAIN]
        db.rollback()


def test_a_number_read_later_is_asked(catalogue, item):
    cid = item("book", "Night Harbor", isbn=EBOOK)
    look_up(cid)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.isbn_lookup == "none"
        isbn.apply(comic, [(EBOOK, "epub"), (PRINT, "epub")])
        assert comic.isbn_lookup is None and cid in isbn_lookup.waiting_ids(db)


# --- a changed ISBN -------------------------------------------------------------------------------------------------

def _filled(catalogue, item, **fields) -> int:
    catalogue.known[MAIN] = record("Night Harbor", year=2009, pages=200, publisher="Moonlit Press", language="en",
                                   description="An old man and the sea.", subjects=["Fantasy"])
    cid = item("book", "Night Harbor", isbn=MAIN, **fields)
    assert set(look_up(cid)) == {"summary", "year", "publisher_name", "language", "print_pages", "tags"}
    return cid


def _values(comic: Comic) -> tuple:
    return (comic.summary, comic.year, comic.publisher_name, comic.language, comic.print_pages,
            [t.name for t in comic.tags if t.kind == "genre"])


EMPTY = (None, None, None, None, None, [])


def test_a_new_isbn_empties_what_the_old_ones_record_filled(catalogue, item):
    cid = _filled(catalogue, item)
    with session_scope() as db:
        other = db.get(Comic, item("book", "Night Harbor", book_id=cid, file_role="format", year=2009, summary="Mine."))
        comic = db.get(Comic, cid)
        assert isbn.apply(comic, [(THIRD, "epub")])
        assert _values(comic) == EMPTY and (comic.isbn_lookup, comic.isbn_meta_json, comic.language_source) == (None,) * 3
        assert (other.year, other.summary) == (None, "Mine.")  # the shared value goes in the other format too
    catalogue.known[THIRD] = record("Night Harbor", year=2011)
    look_up(cid)
    with session_scope() as db:
        assert db.get(Comic, cid).year == 2011


def test_the_old_record_comes_back_when_the_new_isbn_is_unknown(catalogue, item):
    """The AI picked the e-book's number of the same book: the print one is still among the alternates."""
    cid = _filled(catalogue, item)
    with session_scope() as db:
        isbn.apply(db.get(Comic, cid), [(EBOOK, "epub")])
    look_up(cid)
    with session_scope() as db:
        assert db.get(Comic, cid).year == 2009 and detail(cid)["record_isbn"] == MAIN
        # that very number becomes the primary one: its values stay
        isbn.apply(db.get(Comic, cid), [(MAIN, "epub")])
        assert db.get(Comic, cid).year == 2009 and db.get(Comic, cid).isbn_lookup is None


def test_locked_and_changed_values_stay(catalogue, item):
    cid = _filled(catalogue, item)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        lock(comic, "summary", "genres")
        comic.year, comic.language_source = 2010, "manual"
        isbn.apply(comic, [(THIRD, "epub")])
        assert _values(comic) == ("An old man and the sea.", 2010, None, "en", None, ["Fantasy"])


def test_without_the_automatic_lookup_only_the_users_edit_empties(catalogue, item):
    cid = _filled(catalogue, item)
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, False)
        comic = db.get(Comic, cid)
        isbn.apply(comic, [(THIRD, "epub")])
        assert comic.year == 2009 and comic.isbn_lookup is None  # nothing would fill it again
        isbn.set_by_owner(comic, PRINT)
        assert _values(comic) == EMPTY


def test_an_old_records_description_is_not_offered_any_more(catalogue, item):
    catalogue.known[MAIN] = record("Night Harbor", description="An old man and the sea.")
    cid = item("comic", "Night Harbor", isbn=MAIN, language="en")
    look_up(cid)
    with session_scope() as db:
        proposals.add(db, "description", cid, {"text": "From ComicVine"}, "comicvine")
        isbn.apply(db.get(Comic, cid), [(THIRD, "indicia")])
        assert db.scalars(select(Proposal.source).where(Proposal.comic_id == cid)).all() == ["comicvine"]


# --- the series, the pages ------------------------------------------------------------------------------------------

def test_a_publishers_line_is_no_series(catalogue, item):
    catalogue.known[MAIN] = record("Zq Tide", series="Zq Modern Classics", year=2009)
    catalogue.known[PRINT] = record("Zq Lamp", series="Zq Harbor Tales", volume="2")
    catalogue.known[THIRD] = record("Zq Rope", series="Zq Harbor Tales")
    line, second, third = (item("book", title, isbn=n) for title, n in (
        ("Zq Tide", MAIN), ("Zq Lamp", PRINT), ("Zq Rope", THIRD)))
    assert look_up(line) == ["year"] and look_up(second) == ["series"]
    assert look_up(third) == ["series"]  # no volume, but the library has numbered books of that series
    with session_scope() as db:
        assert [(db.get(Comic, i).series_name, db.get(Comic, i).number) for i in (line, second, third)] == [
            ("Zq Tide", None), ("Zq Harbor Tales", "2"), ("Zq Harbor Tales", None)]


def test_a_volume_is_preferred_to_a_bare_series(item):
    with session_scope() as db:
        comic = db.get(Comic, item("book", "Zq Tide"))
        values = isbn_lookup.merged(db, comic, {"openlibrary": record("Zq Tide", series="Zq Line"),
                                                "bn": record("Zq Tide", series="Zq Tales", volume="3")})
        assert values["series"] == (("Zq Tales", "3"), "bn")


@pytest.mark.parametrize("kind", ["book", "comic"])
def test_a_shop_is_no_publisher(item, kind):
    """The first catalogue names a self-publishing service: the next one's publisher counts, or none is filled."""
    shop, right = (record("Zq Tide", publisher=p) for p in ("Independently published", "Moonlit Press, Inc."))
    for records, name in (({"openlibrary": shop, "bn": right}, "Moonlit Press"), ({"openlibrary": shop}, None)):
        cid = item(kind, "Zq Tide", isbn=MAIN)
        with session_scope() as db:
            comic = db.get(Comic, cid)
            filled = isbn_lookup.apply(db, comic, {"isbn": MAIN, "records": records, "outcomes": dict.fromkeys(records, "found")})
            assert (filled, comic.publisher_name) == (["publisher_name"] if name else [], name)
            assert isbn_lookup.detail(comic)["fields"] == ({"publisher_name": "bn"} if name else {})


@pytest.mark.parametrize("kind, own, count, expected", [
    ("comic", 120, 128, 128), ("comic", 120, 60, 60), ("comic", 120, 240, 240), ("comic", 120, 59, None),
    ("comic", 120, 241, None), ("comic", 0, 500, 500), ("comic", 120, 1, None), ("book", 120, 424, 424),
    ("book", 1, 330, 330), ("book", 0, 9, None), ("book", 0, 25000, None), ("book", 0, "many", None), ("book", 0, None, None),
])
def test_impossible_page_counts(kind, own, count, expected):
    comic = Comic(library=Library(kind=kind, is_dump=False), page_count=own)
    assert isbn_lookup.page_count(comic, count) == expected


def _bib(**marc) -> dict:
    fields = [{"008": "210101s2021    pl            000 1 pol  "}, {"020": {"subfields": [{"a": POLISH}]}}]
    fields += [{tag: {"subfields": value}} for tag, values in marc.items() for value in values]
    return {"bibs": [{"id": 7, "marc": {"fields": [{k.lstrip("m"): v} for f in fields for k, v in f.items()]}}]}


def test_the_national_librarys_coauthors_and_parts(monkeypatch):
    """The fields as MARC 21 describes them; written by hand, not recorded."""
    data = _bib(m100=[[{"a": "Nowak, Jan"}, {"e": "Autor"}]],
                m245=[[{"a": "Latarnicy."}, {"n": "T. 2,"}, {"p": "Przypływ /"}, {"c": "Jan Nowak, Anna Zorn."}]],
                m700=[[{"a": "Zorn, Anna"}, {"d": "(1970- )."}, {"e": "Autor"}], [{"a": "Lis, Ewa"}, {"4": "aut"}],
                      [{"a": "Wilk, Piotr"}, {"e": "Tłumaczenie"}], [{"a": "Nowak, Jan"}, {"e": "Autor"}, {"t": "Sztorm"}],
                      [{"a": "Kot, Adam"}]],
                m490=[[{"a": "Zq Seria"}], [{"a": "Zq Latarnicy"}, {"v": "t. 2"}]])
    monkeypatch.setattr(isbn_lookup, "_request", lambda source, url, **kw: data)
    got = isbn_lookup._bn_fetch(POLISH)
    assert got["authors"] == ["Jan Nowak", "Anna Zorn", "Ewa Lis"]
    assert (got["title"], got["part"]) == ("Latarnicy", "T. 2 Przypływ")
    assert (got["series"], got["volume"]) == ("Zq Latarnicy", "2")


# --- the one-time pass ----------------------------------------------------------------------------------------------

def test_the_one_time_pass_on_an_old_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    columns = ("id", "format", "file_ext", "isbn", "isbn_source", "isbn_alternates", "isbn_checked", "isbn_lookup",
               "isbn_meta_json", "locked_fields_json")
    rows = [  # -> read again, looked up again
        (1, "book", ".mobi", None, None, None, 1, None, None, None, True, False),
        (2, "book", ".epub", MAIN, "epub", None, 1, "none", None, None, True, False),
        (3, "book", ".epub", MAIN, "epub", '["x"]', 1, "none", "{}", None, True, True),
        (4, "book", ".pdf", MAIN, "pdf", None, 1, "found", json.dumps({"isbn": MAIN}), None, True, False),
        (5, "book", ".epub", MAIN, "epub", None, 1, "found", json.dumps({"isbn": MAIN}), None, False, False),
        (6, "book", ".epub", MAIN, "ai", None, 1, "found", json.dumps({"isbn": PRINT}), None, False, True),
        (7, "book", ".epub", None, None, None, 1, None, None, '["isbn"]', False, False),
        (8, "tpb", ".cbz", MAIN, "indicia", '["x"]', 1, "none", None, None, False, True),
        (9, "tpb", ".cbz", None, None, None, 1, None, None, None, False, False),
        (10, "book", ".epub", MAIN, "manual", '["x"]', 1, "none", "junk", '["isbn"]', False, False),
        (11, "book", ".txt", None, None, None, 1, None, None, None, False, False),
    ]
    with engine.begin() as conn:
        migrations._isbn_again(conn)  # no tables yet
        conn.execute(text(f"CREATE TABLE comics ({', '.join(columns)})"))
        migrations._isbn_again(conn)  # no settings
        conn.execute(text("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)"))
        for row in rows:
            conn.execute(text(f"INSERT INTO comics VALUES ({', '.join(':' + c for c in columns)})"), dict(zip(columns, row)))
        migrations._isbn_again(conn)
        for row in rows:
            checked, lookup = conn.execute(text("SELECT isbn_checked, isbn_lookup FROM comics WHERE id = :i"),
                                           {"i": row[0]}).one()
            assert (not checked, lookup != row[7]) == row[10:], row
        conn.execute(text("UPDATE comics SET isbn_checked = 1, isbn_lookup = 'none'"))
        migrations._isbn_again(conn)  # once
        assert conn.execute(text("SELECT count(*) FROM comics WHERE isbn_checked = 0 OR isbn_lookup IS NULL")).scalar() == 0


def test_the_offered_books_are_read_again(item, tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import bookfiles

    path = bookfiles.make_mobi(tmp_path / "Zq Lamp.mobi", "Zq Lamp", "Dana Quill", body=(
        f"© 2021 Moonlit Press. All rights reserved. First edition. ISBN {PRINT} " + "A story of the sea. " * 900))
    cid = item("book", "Zq Lamp", path=str(path), file_name=path.name, file_ext=".mobi", isbn_checked=False,
               isbn_source=None)
    with session_scope() as db:
        assert cid in upgrades.isbn_unread(db)
    assert jobs.HANDLERS["isbn_read"](Ctx(), {"comic_ids": [cid]}) == "ISBN found for 1 of 1"
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.isbn, comic.isbn_source, comic.isbn_checked) == (PRINT, "mobi", True)
        assert cid not in upgrades.isbn_unread(db)
