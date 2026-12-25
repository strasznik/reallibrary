"""Shop-slug book names, ". eBook. Pdf" in titles, cycles: the shop-slug reading of
``books.parse_book_filename``, ``books.clean_book_title``, ``books.cycle_pattern``, the scanner using them, and
services/book_titles.py (the one-time pass over the Dump and Books, the Admin list with its undo, the AI job). Every
name below is made up in the shapes the real ones have (shop slugs, shop metadata titles, cycle names); the ISBN is
made up too (only its check digit is right). No AI is called: the questions are faked."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import BookRename, Comic, IsbnCache, Library, OrganizeItem, Series
from app.services import ai_fill, book_titles, coverage_recalc, organizer
from app.services.books import clean_book_title, cycle_pattern, parse_book_filename, slug_cycle, slug_like
from tests.test_file_safety_0_26 import H, _admin, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

ISBN = "9788300000012"


def p(stem: str, known: set | None = None) -> dict:
    return {k: v for k, v in parse_book_filename(stem, known).items() if v not in (None, [], False)}


# --- the parser ----------------------------------------------------------------------------------------------------

def test_shop_slug_deterministic_reading():
    assert p("botanika-zqogolna-notatki-wedrowca-izabela-zorn-ebookpoint") == {
        "title": "Botanika zqogolna notatki wedrowca", "author": "Izabela Zorn", "authors": ["Izabela Zorn"],
        "slug": True, "unsure": True}  # a listed given name says where the author begins, nothing confirms it
    got = p("47-dni-na-zqtratwie-pieszo-wokol-wyspy-wydanie-2-tomasz-zorn-ebookpoint")
    assert (got["title"], got["edition"], got["authors"]) == ("47 dni na zqtratwie pieszo wokol wyspy",
                                                              "Wydanie 2", ["Tomasz Zorn"])
    got = p("stary-zqrybak-tom-2-sieci-zatoki-chris-brink-ebookpoint")
    assert (got["series"], got["number"], got["title"], got["author"]) == ("Stary zqrybak", "2", "Sieci zatoki",
                                                                           "Chris Brink")
    assert p("niemiecki_zqslownictwo_z_zadaniami-lingo") == {"title": "Niemiecki zqslownictwo z zadaniami",
                                                              "slug": True}
    got = p("zqportal-4-konfiguracja-i-utrzymanie-lukasz-zorn-magdalena-brink-ebookpoint (1)")
    assert got["title"] == "Zqportal 4 konfiguracja i utrzymanie"
    assert got["authors"] == ["Lukasz Zorn", "Magdalena Brink"]  # the copy marker goes
    got = p("jak-pracuje-zqserwer-przewodnik-wydanie-ii-brian-zorn-ebookpoint")
    assert (got["edition"], got["author"]) == ("Wydanie II", "Brian Zorn")


def test_slug_author_from_the_library_and_other_names_untouched():
    from app.services.authors import author_key

    # "zqharrow" is no known given name: only an author the library (or the file) knows is cut off
    assert p("zqlampion-7-lis-na-wiezy-zqmorven-zqharrow-ebookpoint")["title"] == \
        "Zqlampion 7 lis na wiezy zqmorven zqharrow"
    got = p("zqlampion-7-lis-na-wiezy-zqmorven-zqharrow-ebookpoint", {author_key("Zqharrow Zqmorven")})
    assert (got["title"], got["authors"]) == ("Zqlampion 7 lis na wiezy", ["Zqmorven Zqharrow"])
    assert not parse_book_filename("Andrzej Zzyx - Quo vadis (2001)").get("slug")
    assert parse_book_filename("abc-12")["title"] == "abc-12"  # two parts, no shop: no slug
    assert not parse_book_filename("31_10_Zqwioska").get("slug")


def test_slug_like_and_clean_titles():
    stem = "47-dni-na-zqtratwie-pieszo-wydanie-2-tomasz-zorn-ebookpoint"
    assert slug_like(stem, stem) and slug_like("47 dni na zqtratwie pieszo wydanie 2", stem)
    assert not slug_like("47 dni na zqtratwie", stem)  # shorter than the name's own reading: someone's title
    assert not slug_like("Zqsztuka uprzejmej rozmowy", "zqsztuka-uprzejmej-rozmowy-czyli-o-mruczeniu-jan-zorn-ebookpoint")
    assert not slug_like("47 dni na „zqtratwie”. Pieszo", stem)
    assert not slug_like("Made in Zqvalley", "made-in-zqvalley-tomasz-zorn-ebookpoint")
    assert clean_book_title("Zqzielonka. Mapnik. Wydanie 1. eBook. ePub") == ("Zqzielonka. Mapnik",
                                                                                      "Wydanie 1")
    assert clean_book_title("Goniec zqmgieł. eBook") == ("Goniec zqmgieł", None)
    assert clean_book_title("Zqportal 4. Konfiguracja. eBook. Pdf") == ("Zqportal 4. Konfiguracja", None)
    assert clean_book_title("Zqserwer. Przewodnik - ebook, mobi") == ("Zqserwer. Przewodnik", None)
    assert clean_book_title("Zqserwer. Kompendium. Wydanie X.") == ("Zqserwer. Kompendium", "Wydanie X")
    assert clean_book_title("Zqkawa. Wydanie rozszerzone, ponad 350")[1] is None  # not at the end
    assert clean_book_title("eBook") == ("eBook", None)
    # "eBook" ending a real title stays; only a separated tail or one with a format goes
    assert clean_book_title("Zqzarabiaj na eBook") == ("Zqzarabiaj na eBook", None)
    assert clean_book_title("Jak napisać i wydać e-book") == ("Jak napisać i wydać e-book", None)
    assert clean_book_title("Zqgoniec, eBook") == ("Zqgoniec", None)
    assert clean_book_title("Zqgoniec eBook. ePub") == ("Zqgoniec", None)


def test_cycle_patterns():
    def c(text):
        got = cycle_pattern(text)
        return got and (got["series"], got["number"], got["title"], got["strong"])

    assert c("Zqlampion_1._Piesn_dla_Sowy") == ("Zqlampion", "1", "Piesn dla Sowy", False)
    assert c("Stary_zqrybak__Tom_1__Sieci_ojca") == ("Stary zqrybak", "1", "Sieci ojca", True)
    assert c("Stary_zqrybak_6._Fala_mrozu") == ("Stary zqrybak", "6", "Fala mrozu", False)
    assert c("Zqepidemia R. Szepty nocy (t.2)") == ("Zqepidemia R", "2", "Szepty nocy", True)
    assert c("Zqsąsiedzi 2. Kłótnie bez") == ("Zqsąsiedzi", "2", "Kłótnie bez", False)
    assert c("Zqtulacz III") == ("Zqtulacz", "3", None, False)
    assert c("Zqtulacz") is None and c("Zqtunele 2051") is None and c("Zqangielski. Czasy") is None
    # "Book N" is a volume mark only after a separator or in brackets
    assert c("The Zqjungle Book 2") == ("The Zqjungle Book", "2", None, False)  # weak: needs a second volume
    assert c("The Zqtiny Book 2 of Quiet") is None
    assert c("Zqlampion. Book 2. Pieśń") == ("Zqlampion", "2", "Pieśń", True)
    assert c("Zqlampion - Book 3") == ("Zqlampion", "3", None, True)
    assert c("Zqlampion: Pieśń (Book 2)") == ("Zqlampion", "2", "Pieśń", True)
    # a volume mark at the end of a file name whose title is inside it: the cycle's name is unknown, the AI decides
    probe = Comic(file_name="Zqwedrowiec Ostatnie zadanie Opowiesci Tom 1.epub", title="Ostatnie zadanie",
                  format="book", creators_json="{}")
    assert book_titles.evidence(probe)["ai"] is True
    probe = Comic(file_name="Zqpiesni polnocne. Tom 2 - Praca Zbiorowa.epub", title="Zqpieśni północne. Tom 2",
                  format="book", creators_json="{}")
    got = book_titles.evidence(probe)
    assert (got["series"], got["number"], got["title"]) == ("Zqpieśni północne", "2", None)
    probe = Comic(file_name="Zqadept - Wprowadzenie do IT Tom2.pdf", title="Wprowadzenie do IT - T2", format="book",
                  creators_json="{}")
    assert book_titles.evidence(probe)["series"] == "Wprowadzenie do IT"
    sc = slug_cycle("zqlampion-7-lis-na-wiezy-tomasz-zorn-ebookpoint")
    assert (sc["series"], sc["number"], sc["title"]) == ("Zqlampion", "7", "Lis na wiezy")


# --- the scanner ---------------------------------------------------------------------------------------------------

@pytest.fixture
def dump_books(libs):  # noqa: F811
    folder = libs / "Dump" / "Books" / "zqtitles"
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    yield folder, made
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.path.like(f"{folder}%"))):
            db.delete(comic)
    for path in folder.iterdir():
        path.unlink()


def test_scanner_embedded_title_wins_and_is_cleaned(dump_books):
    folder, _ = dump_books
    good = bookfiles.make_epub(folder / "zqkodeks-wedrowcow-krzysztof-zorn-ebookpoint.epub",
                               "Zqkodeks wędrowców. X zaleceń. Wydanie II. eBook. ePub", ["Krzysztof Zorn"])
    junk = bookfiles.make_epub(folder / "zqgeometria-analityczna-alicja-zorn-ebookpoint.epub",
                               "zqgeometria analityczna", ["Alicja Zorn"])
    files = bookfiles.make_epub(folder / "Zqmerrow 04 - Zqzawod.epub", "Zqzawód", ["Jim Zorn"],
                                  series="Kroniki Zqmerrowa", index="4")
    with session_scope() as db:
        a, b, d = import_file(db, good), import_file(db, junk), import_file(db, files)
        assert (a.title, a.series_name, a.edition) == ("Zqkodeks wędrowców. X zaleceń",
                                                       "Zqkodeks wędrowców. X zaleceń", "Wydanie II")
        assert b.title == "Zqgeometria analityczna" and json.loads(b.creators_json)["author"] == ["Alicja Zorn"]
        assert (d.title, d.series_name, d.number) == ("Zqzawód", "Kroniki Zqmerrowa", "4")  # unchanged


def test_scanner_sibling_and_catalogue_and_strong_cycle(dump_books):
    folder, _ = dump_books
    bookfiles.make_epub(folder / "47-dni-na-zqtratwie-wydanie-2-tomasz-zorn-ebookpoint.epub",
                        "47 dni na „zqtratwie”. Pieszo", ["Tomasz Zorn"])
    with session_scope() as db:
        import_file(db, folder / "47-dni-na-zqtratwie-wydanie-2-tomasz-zorn-ebookpoint.epub")
    pdf = _pdf(folder / "47-dni-na-zqtratwie-wydanie-2-tomasz-zorn-ebookpoint.pdf")
    other = _pdf(folder / "botanika-zqogolna-notatki-izabela-zorn-ebookpoint.pdf")
    rybak = _pdf(folder / "stary-zqrybak-tom-2-sieci-zatoki-chris-brink-ebookpoint.pdf")
    with session_scope() as db:
        db.merge(IsbnCache(key=f"bn:{ISBN}", payload=json.dumps({"title": "Botanika zqogólna : notatki /"})))
    with session_scope() as db:
        c = import_file(db, pdf)
        assert (c.title, c.series_name, c.edition) == ("47 dni na „zqtratwie”. Pieszo",) * 2 + ("Wydanie 2",)
        o = import_file(db, other)
        assert o.title == "Botanika zqogolna notatki"  # deterministic: no ISBN on this one
        o.isbn = ISBN
        assert book_titles.better_name(db, o)["title"] == "Botanika zqogólna. Notatki"
        s = import_file(db, rybak)
        assert (s.series_name, s.number, s.title) == ("Stary zqrybak", "2", "Sieci zatoki")
        db.delete(db.get(IsbnCache, f"bn:{ISBN}"))


# --- the one-time pass ---------------------------------------------------------------------------------------------

@pytest.fixture
def rows(libs, monkeypatch):  # noqa: F811
    """Dump and library rows as a real install holds them; the pass sees only this test's rows."""
    real_dump, real_lib = book_titles.dump_candidates, book_titles.library_candidates
    monkeypatch.setattr(book_titles, "dump_candidates",
                        lambda db: [(c, i) for c, i in real_dump(db) if c.file_name.lower().startswith("zq")])
    monkeypatch.setattr(book_titles, "library_candidates",
                        lambda db: [c for c in real_lib(db) if c.file_name.lower().startswith("zq")])
    made: list[int] = []
    with session_scope() as db:
        sidecars = settings_store.get_setting(db, "write_sidecars")
        settings_store.set_setting(db, "write_sidecars", False)
    yield made
    with session_scope() as db:
        for cid in made:
            if (c := db.get(Comic, cid)) is not None:
                for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == cid)):
                    db.delete(item)
                db.delete(c)
        for r in db.scalars(select(BookRename).where(BookRename.comic_id.in_(made or [0]))):
            db.delete(r)
        settings_store.set_setting(db, "write_sidecars", sidecars)
        settings_store.set_setting(db, book_titles.AI_ANSWERS, {})


def _add(db, made, libs, lib, name, title, series=None, *, authors=None, locked=None, edited=None, number=None):
    from app.services.library import assign_series

    comic = Comic(path=str(Path(lib.path) / name), library_id=lib.id, file_name=name, file_ext=Path(name).suffix,
                  format="book", title=title, series_name=series or title, number=number,
                  creators_json=json.dumps({"author": authors or []}), locked_fields_json=json.dumps(locked or []))
    db.add(comic)
    db.flush()
    if lib.is_dump:
        db.add(OrganizeItem(comic_id=comic.id, library_id=lib.id, series=comic.series_name, title=title,
                            format="book", status="proposed", edited_json=json.dumps(edited or [])))
    else:
        assign_series(db, comic, lib)
    db.flush()
    made.append(comic.id)
    return comic.id


def _dump(db):
    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


def test_pass_names_dump_books_never_over_a_manual_edit_and_is_idempotent(rows, libs):  # noqa: F811
    slug = "zqbotanika-ogolna-notatki-izabela-zorn-ebookpoint"
    with session_scope() as db:
        dump = _dump(db)
        a = _add(db, rows, libs, dump, f"{slug}.pdf", slug)
        b = _add(db, rows, libs, dump, "zqgoniec-mgiel-jan-zorn-ebookpoint.epub", "Zqgoniec mgieł. eBook. ePub",
                 authors=["Jan Zorn"])
        owner = _add(db, rows, libs, dump, "zqedited-book-jan-zorn-ebookpoint.pdf", "zqedited-book-jan-zorn-ebookpoint",
                     edited=["series", "title"])
        out = book_titles.fix_all(db)
        assert set(out["dump"]) == {a, b}
        ca = db.get(Comic, a)
        assert (ca.title, ca.series_name) == ("Zqbotanika ogolna notatki",) * 2
        assert json.loads(ca.creators_json)["author"] == ["Izabela Zorn"]
        assert db.get(Comic, b).title == "Zqgoniec mgieł"
        assert db.get(Comic, owner).title == "zqedited-book-jan-zorn-ebookpoint"  # the edited value stays
        assert a in out["ai_wanted"] and owner not in out["ai_wanted"]  # only the file name's reading so far
        item = organizer.propose(db, ca)
        assert (item.title, item.series) == ("Zqbotanika ogolna notatki",) * 2
        again = book_titles.fix_all(db)
        assert again["dump"] == [] and again["library"] == [] and again["cycles"] == []


def test_pass_library_rename_review_undo_and_annas_series(rows, libs):  # noqa: F811
    stem = "zq47-dni-na-tratwie-pieszo-wydanie-2-tomasz-zorn-ebookpoint"
    annas = "Zqmythic Beasts_ A Sourcebook -- Satoshi Zorn -- 2024 -- Zq Publishing -- 0123456789abcdef0123456789abcdef -- Anna’s Archive"
    with session_scope() as db:
        books = _books_lib(db, libs)
        free = _add(db, rows, libs, books, f"{stem}.pdf", "Zq47 dni na tratwie pieszo wydanie 2",
                    authors=["Tomasz Zorn"])
        locked = _add(db, rows, libs, books, "zqksiega-zwierzat-jan-zorn-ebookpoint.pdf",
                      "Zqksięga zwierząt. eBook", locked=["title", "series_name"])
        junk = _add(db, rows, libs, books, f"{annas}.pdf", "Zqmythic Beasts: A Sourcebook",
                    series="Zqmythic Beasts: A Sourcebook -- Satoshi Zorn -- 2024 -- Zq Publishing -- Anna’s Archive",
                    locked=["title"])
        series_before = db.get(Comic, free).series_id
        out = book_titles.fix_all(db)
        assert set(out["library"]) == {free, junk} and out["review"] == [locked]
        c = db.get(Comic, free)
        assert (c.title, c.series_name, c.edition) == ("Zq47 dni na tratwie pieszo", "Zq47 dni na tratwie "
                                                       "pieszo", "Wydanie 2")
        assert c.series_id == series_before and db.get(Series, c.series_id).name == c.title  # renamed in place
        assert db.get(Comic, junk).series_name == "Zqmythic Beasts: A Sourcebook"
        assert db.get(Comic, locked).title == "Zqksięga zwierząt. eBook"  # locked: listed only
        listed = book_titles.plan(db)
        row = next(r for r in listed["review"] if r["comic_id"] == locked)
        assert (row["new_title"], row["locked"]) == ("Zqksięga zwierząt", ["title", "series_name"])
        rename_id = next(r["id"] for r in listed["renames"] if r["comic_id"] == free)
    client = _admin()
    r = client.post("/api/admin/book-names/apply", headers=H,
                    json={"comic_id": locked, "title": "Zqksięga zwierząt", "series": "Old"})
    assert r.status_code == 409
    r = client.post("/api/admin/book-names/apply", headers=H,
                    json={"comic_id": locked, "title": "Zqksięga zwierząt", "series": "Zqksięga zwierząt"})
    assert r.status_code == 200, r.text
    assert client.post(f"/api/admin/book-names/{rename_id}/undo", headers=H).status_code == 200
    assert client.post(f"/api/admin/book-names/{rename_id}/undo", headers=H).status_code == 400
    with session_scope() as db:
        c = db.get(Comic, free)
        assert (c.title, c.edition) == ("Zq47 dni na tratwie pieszo wydanie 2", None)
        assert db.get(Series, c.series_id).name == "Zq47 dni na tratwie pieszo wydanie 2"
        assert db.get(Comic, locked).title == "Zqksięga zwierząt"


def test_pass_finds_cycles_and_leaves_standalone_and_edited_books(rows, libs):  # noqa: F811
    with session_scope() as db:
        dump = _dump(db)
        x1 = _add(db, rows, libs, dump, "Zqlampion_1._Piesn_dla_Sowy.epub", "Zqlampion Pieśń dla Sowy",
                  authors=["Piers Zorn"])
        x7 = _add(db, rows, libs, dump, "zqlampion-7-lis-na-wiezy-piers-zorn-ebookpoint.epub", "Zqlampion Lis na wieży",
                  authors=["Piers Zorn"])
        ch2 = _add(db, rows, libs, dump, "Zqsasiedzi 2.epub", "Zqsąsiedzi 2. Kłótnie bez", authors=["Jan Brink"])
        ch3 = _add(db, rows, libs, dump, "Zqsasiedzi 3.epub", "Zqsąsiedzi 3. Rozejm", authors=["Jan Brink"])
        side = _add(db, rows, libs, dump, "Zqsasiedzi remis.epub", "Zqsąsiedzi. Zakład to cię zmylił", authors=["Jan Brink"])
        ap = _add(db, rows, libs, dump, "Zqepidemia.epub", "Zqepidemia R. Szepty nocy (t.2)",
                  authors=["Marek Zorn"])
        sz = _add(db, rows, libs, dump, "Zqtulacz III.epub", "Zqtulacz III", authors=["Adam Brink"])
        sz2 = _add(db, rows, libs, dump, "Zqtulacz 2.epub", "Zqtulacz 2", authors=["Adam Brink"])
        alone = _add(db, rows, libs, dump, "Zqkawa 8.epub", "Zqkawa 8. Podstawy", authors=["Kai Zorn"])
        owner = _add(db, rows, libs, dump, "Zqsasiedzi 4.epub", "Zqsąsiedzi 4. Wyprawa", authors=["Jan Brink"],
                     edited=["series"])
        book_titles.fix_all(db)

        def got(cid):
            c = db.get(Comic, cid)
            return c.series_name, c.number, c.title

        assert got(x1) == ("Zqlampion", "1", "Pieśń dla Sowy")
        assert got(x7) == ("Zqlampion", "7", "Lis na wieży")
        assert got(ch2) == ("Zqsąsiedzi", "2", "Kłótnie bez") and got(ch3) == ("Zqsąsiedzi", "3", "Rozejm")
        assert got(side) == ("Zqsąsiedzi", None, "Zakład to cię zmylił")
        assert got(ap) == ("Zqepidemia R", "2", "Szepty nocy")  # a volume mark counts alone
        assert got(sz) == ("Zqtulacz", "3", "Zqtulacz III") and got(sz2)[:2] == ("Zqtulacz", "2")
        assert got(alone) == ("Zqkawa 8. Podstawy", None, "Zqkawa 8. Podstawy")  # one book: no cycle
        assert got(owner) == ("Zqsąsiedzi 4. Wyprawa", None, "Zqsąsiedzi 4. Wyprawa")  # the edited series
        assert side in book_titles.ai_candidates(db)  # a member without a number: the AI is asked


# --- the AI ----------------------------------------------------------------------------------------------------------

class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


def test_ai_job_names_a_dump_book_and_a_cycle(rows, libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: None)
    answers = {"zqbotanika": {"title": "Botanika zqogólna. Notatki. eBook", "series": None, "number": None,
                         "authors": ["Izabela Zorn"], "confidence": 0.9},
               "Zqostatnie": {"title": "Ostatnie zqżądanie", "series": "Zqstrażnik", "number": "1",
                              "authors": ["Andrzej Zorn"], "confidence": 0.8},
               "unsure": {"title": "x", "series": None, "number": None, "authors": [], "confidence": 0.1}}

    def fake(settings, comic, known=None, hints=None):
        return next(v for k, v in answers.items() if k in comic.file_name)

    monkeypatch.setattr(book_titles, "ask", fake)
    slug = "zqbotanika-ogolna-notatki-izabela-zorn-ebookpoint"
    with session_scope() as db:
        dump = _dump(db)
        a = _add(db, rows, libs, dump, f"{slug}.pdf", "Zqbotanika ogolna notatki")
        w = _add(db, rows, libs, dump, "Zqostatnie zadanie Tom 1.epub", "Ostatnie zqżądanie",
                 authors=["Andrzej Zorn"])
        u = _add(db, rows, libs, dump, "zqunsure-book-of-things-ebookpoint.pdf", "Zqunsure book of things")
        out = book_titles.run(db, Ctx(), {"comic_ids": [a, w, u]})
        assert "2 got a name" in out and "1 unsure" in out
        assert db.get(Comic, a).title == "Botanika zqogólna. Notatki"
        c = db.get(Comic, w)
        assert (c.series_name, c.number, c.title) == ("Zqstrażnik", "1", "Ostatnie zqżądanie")
        assert db.get(Comic, u).title == "Zqunsure book of things"
        assert book_titles.run(db, Ctx(), {"comic_ids": [a, w]}).startswith("Book names: 0 books asked")


def test_books_named_before_the_job_stepped_aside_are_proposed_again(rows, libs, monkeypatch):  # noqa: F811
    """Their Dump cards kept the names of the files until the next day's full pass."""
    refreshed: list = []
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])
    monkeypatch.setattr(coverage_recalc, "owner_ai_waiting", lambda db: False)
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: refreshed.append(list(ids)))
    monkeypatch.setattr(book_titles, "ask", lambda *_a, **_kw: {
        "title": "Zqrosa o świcie", "series": None, "number": None, "authors": ["Ada Zorn"], "confidence": 0.9})

    def step_aside(_ctx, rest, _db=None, before=None, _done=None, **_kw):
        if len(rest) == 1:
            if before is not None:
                before()
            raise jobs.JobYielded({jobs.REST_IDS: rest}, jobs.PAUSED_STOP)

    monkeypatch.setattr(jobs, "yield_point", step_aside)
    with session_scope() as db:
        ids = [_add(db, rows, libs, _dump(db), f"zqrosa-o-swicie-{n}-ada-zorn-ebookpoint.pdf", f"Zqrosa o swicie {n}")
               for n in (1, 2)]
        with pytest.raises(jobs.JobYielded):
            book_titles.run(db, Ctx(), {"comic_ids": ids})
    assert refreshed == [ids[:1]]


def test_ai_fill_replaces_a_slug_title_not_a_locked_one(libs):  # noqa: F811
    lib_kind = Library(name="x", path="/x", kind="book")
    comic = Comic(file_name="zqdrzwi-do-ogrodu-joe-zorn-ebookpoint.pdf", title="zqdrzwi-do-ogrodu-joe-zorn-ebookpoint",
                  series_name="zqdrzwi-do-ogrodu-joe-zorn-ebookpoint", creators_json="{}", locked_fields_json="[]")
    comic.library = lib_kind
    ai_fill.apply_book(comic, {"title": "Zqdrzwi do ogrodu. eBook. Pdf", "confidence": 0.9}, "p1")
    assert (comic.title, comic.series_name) == ("Zqdrzwi do ogrodu",) * 2
    comic.title = comic.series_name = "zqdrzwi-do-ogrodu-joe-zorn-ebookpoint"
    comic.locked_fields_json = '["title"]'
    ai_fill.apply_book(comic, {"title": "Zqdrzwi do ogrodu", "confidence": 0.9}, "p1")
    assert comic.title == "zqdrzwi-do-ogrodu-joe-zorn-ebookpoint"


def test_startup_pass_is_a_background_job_run_once(rows, libs, monkeypatch):  # noqa: F811
    """The startup only queues the job ``book_titles_pass`` (it held the write lock for the whole
    pass while the app started); the job names the books, proposes the Dump ones again and marks the pass done."""
    from app import main
    from app.models import Job

    queued = []
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: queued.append(ids))
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: False)  # other tests' jobs wait in the lanes
    with session_scope() as db:
        a = _add(db, rows, libs, _dump(db), "zqgoniec-mgiel-jan-zorn-ebookpoint.epub", "Zqgoniec mgieł. eBook",
                 authors=["Jan Zorn"])
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != book_titles.PASS_KEY])
        for job in db.scalars(select(Job).where(Job.type == book_titles.PASS_JOB)):
            db.delete(job)
    main._book_titles_once()
    main._book_titles_once()  # one waiting job is enough
    with session_scope() as db:
        assert db.get(Comic, a).title == "Zqgoniec mgieł. eBook"  # nothing renamed at startup
        waiting = list(db.scalars(select(Job.id).where(Job.type == book_titles.PASS_JOB, Job.status == "queued")))
    assert len(waiting) == 1 and not queued
    jobs._run(waiting[0])  # what the worker does
    assert queued and a in queued[0]
    with session_scope() as db:
        assert db.get(Comic, a).title == "Zqgoniec mgieł"
        assert db.get(Job, waiting[0]).status == "done"
        assert book_titles.PASS_KEY in settings_store.get_setting(db, "_startup_passes_done")
        db.get(Comic, a).title = "Zqgoniec mgieł. eBook"
    main._book_titles_once()
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == book_titles.PASS_JOB, Job.status == "queued")) is None
        assert db.get(Comic, a).title == "Zqgoniec mgieł. eBook"


def test_pass_job_commits_in_batches_steps_aside_and_resumes(rows, libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: None)
    monkeypatch.setattr(book_titles, "PASS_BATCH", 1)
    with session_scope() as db:
        books = _books_lib(db, libs)
        ids = [_add(db, rows, libs, books, f"zqtytul-{n}-jan-zorn-ebookpoint.pdf", f"Zqtytuł {n}. eBook. Pdf",
                    authors=["Jan Zorn"]) for n in ("jeden", "dwa", "trzy")]
    # only this test's books: books other tests left in the shared database (library books, and Dump books still
    # waiting for an accept, e.g. test_book_author_names' "Zqdumpbook") would change the batches
    own, library, dump = set(ids), book_titles.library_candidates, book_titles.dump_candidates
    monkeypatch.setattr(book_titles, "library_candidates", lambda *a, **k: [c for c in library(*a, **k) if c.id in own])
    monkeypatch.setattr(book_titles, "dump_candidates", lambda *a, **k: [p for p in dump(*a, **k) if p[0].id in own])
    ctx = jobs.JobContext(0, book_titles.PASS_JOB, jobs.TIER_BACKGROUND)
    calls = []

    def should_yield():
        calls.append(1)
        return len(calls) == 2  # after the first batch

    monkeypatch.setattr(ctx, "should_yield", should_yield)
    with session_scope() as db:
        with pytest.raises(jobs.JobYielded) as stepped:
            book_titles.run_pass(db, ctx, {})
    params = stepped.value.params
    assert params["phase"] == "names" and params[jobs.REST_IDS] == ids[1:]
    with session_scope() as db:  # the first batch is committed (another session sees it)
        assert [db.get(Comic, i).title for i in ids] == ["Zqtytuł jeden", "Zqtytuł dwa. eBook. Pdf",
                                                         "Zqtytuł trzy. eBook. Pdf"]
    with session_scope() as db:
        out = book_titles.run_pass(db, Ctx(), params)
        assert "2 library books renamed" in out
        assert [db.get(Comic, i).title for i in ids] == ["Zqtytuł jeden", "Zqtytuł dwa", "Zqtytuł trzy"]


def test_pass_writes_sidecars_after_the_commit(rows, libs, monkeypatch):  # noqa: F811
    from app.services import library

    written = []
    monkeypatch.setattr(library, "save_sidecar", lambda db, comic: written.append(comic.id))
    with session_scope() as db:
        books = _books_lib(db, libs)
        a = _add(db, rows, libs, books, "zqksiazka-jan-zorn-ebookpoint.pdf", "Zqksiążka. eBook", authors=["Jan Zorn"])
        steps = book_titles.Steps(db)
        assert book_titles.fix_all(db, steps=steps)["library"] == [a]
        assert written == []  # nothing on disk inside the transaction
        db.commit()
        steps.flush()
        assert written == [a]


def _xanth(db, rows, libs):
    books = _books_lib(db, libs)
    a = _add(db, rows, libs, books, "Zqlampion_1._Piesn_dla_Sowy.epub", "Zqlampion Pieśń dla Sowy",
             authors=["Piers Zorn"])
    b = _add(db, rows, libs, books, "zqlampion-7-lis-na-wiezy-piers-zorn-ebookpoint.epub", "Zqlampion Lis na wieży",
             authors=["Piers Zorn"])
    db.get(Series, db.get(Comic, b).series_id).description = "Zq the series B was alone in"
    return a, b


def test_undo_of_an_in_place_rename_leaves_a_series_another_book_joined(rows, libs):  # noqa: F811
    from app.services.library import lock, locked_fields

    with session_scope() as db:
        a, b = _xanth(db, rows, libs)
        old_a_series = db.get(Comic, a).series_id
        book_titles.fix_all(db)
        ca, cb = db.get(Comic, a), db.get(Comic, b)
        assert (ca.series_name, ca.number, cb.series_name, cb.number) == ("Zqlampion", "1", "Zqlampion", "7")
        assert ca.series_id == cb.series_id == old_a_series  # A's series renamed in place, B moved into it
        lock(ca, "year")  # a lock set after the rename
        renames = {r.comic_id: r.id for r in db.scalars(select(BookRename).where(BookRename.comic_id.in_([a, b])))}
        book_titles.undo(db, renames[a])
        db.flush()
        ca, cb = db.get(Comic, a), db.get(Comic, b)
        assert (ca.title, ca.series_name, ca.number) == ("Zqlampion Pieśń dla Sowy",) * 2 + (None,)
        series_b = db.get(Series, cb.series_id)
        assert series_b.name == "Zqlampion" and cb.series_id == old_a_series  # B's series stays as it is
        assert ca.series_id != cb.series_id and db.get(Series, ca.series_id).name == "Zqlampion Pieśń dla Sowy"
        assert {"year", "title", "series_name"} <= locked_fields(ca)  # the lock stays; the old name is the user's
        # B was moved into an existing series: its undo gets back what its old (deleted) series held
        book_titles.undo(db, renames[b])
        db.flush()
        cb = db.get(Comic, b)
        assert (cb.series_name, cb.number) == ("Zqlampion Lis na wieży", None)
        assert db.get(Series, cb.series_id).description == "Zq the series B was alone in"


@pytest.mark.parametrize("older", [False, True])
def test_a_name_with_two_spaces_can_be_undone(rows, libs, older):  # noqa: F811
    with session_scope() as db:
        comic = db.get(Comic, _add(db, rows, libs, _books_lib(db, libs), "zqport.pdf", "zqport"))
        row = book_titles.rename(db, comic, {"title": "Zqcichy  port", "series": "Zqcichy  port"}, by=None)
        assert (comic.title, comic.series_name, comic.series.name) == ("Zqcichy  port", "Zqcichy port", "Zqcichy port")
        if older:  # the name as a version before kept it
            row.new_series_name = "Zqcichy  port"
        book_titles.undo(db, row.id)
        assert (comic.title, comic.series_name, comic.series.name) == ("zqport",) * 3


@pytest.mark.parametrize("cycle_before", [False, True])
def test_the_other_formats_follow_into_the_cycle_and_back(rows, libs, cycle_before):  # noqa: F811
    """A format that keeps the old wrong title as its series would take the book out of the cycle once it is the main one."""
    from app.services import book_files

    old = "Zqcichy port (retail)"
    with session_scope() as db:
        books = _books_lib(db, libs)
        a, b, c = (_add(db, rows, libs, books, f"zqport{n}.{ext}", old, authors=["Jan Zorn"], series=old)
                   for n, ext in enumerate(("epub", "pdf", "mobi")))
        epub, pdf, mobi = (db.get(Comic, i) for i in (a, b, c))
        mobi.series_name, mobi.number, mobi.number_value = "Zqinna saga", "5", 5.0  # says a cycle of its own
        for other in (pdf, mobi):
            book_files.link(db, other, epub, "format")
        if cycle_before:  # only the title is wrong
            epub.series_name, epub.number, epub.number_value, epub.number_kind = "Zqsaga portowa", "2", 2.0, "issue"
        own = [(f.title, f.series_name, f.number, f.number_value, f.number_kind) for f in (epub, pdf, mobi)]
        row = book_titles.rename(db, epub, {"title": "Zqcichy port", "series": "Zqsaga portowa", "number": "2"}, by=None)
        assert [(f.title, f.series_name, f.number) for f in (epub, pdf, mobi)] == [
            ("Zqcichy port", "Zqsaga portowa", "2")] * 2 + [("Zqcichy port", "Zqinna saga", "5")]
        book_files.make_main(db, pdf)
        assert (pdf.series.name, pdf.number, pdf.title) == ("Zqsaga portowa", "2", "Zqcichy port")
        book_files.make_main(db, epub)
        book_titles.undo(db, row.id)
        assert [(f.title, f.series_name, f.number, f.number_value, f.number_kind) for f in (epub, pdf, mobi)] == own


def test_an_undone_name_is_not_renamed_again(rows, libs, dump_books):  # noqa: F811
    from app.services.library import locked_fields

    with session_scope() as db:
        books = _books_lib(db, libs)
        stem = "zqmapa-skarbow-jan-zorn-ebookpoint"
        a = _add(db, rows, libs, books, f"{stem}.pdf", "Zqmapa skarbów. eBook", authors=["Jan Zorn"])
        book_titles.fix_all(db)
        rename_id = db.scalar(select(BookRename.id).where(BookRename.comic_id == a))
        book_titles.undo(db, rename_id)
        db.flush()
        comic = db.get(Comic, a)
        assert comic.title == "Zqmapa skarbów. eBook"
        # the scanner's next read, the pass again, the Admin list and the AI leave the user's choice alone
        values = {"title": comic.title, "series_name": comic.series_name, "number": None}
        book_titles.scan_fix(db, comic, comic.file_name, values, ["Jan Zorn"], locked_fields(comic))
        assert values["title"] == "Zqmapa skarbów. eBook"
        again = book_titles.fix_all(db)
        assert a not in again["library"] and a not in again["review"] and a not in again["ai_wanted"]
        assert all(r["comic_id"] != a for r in book_titles.plan(db)["review"])
        assert a not in book_titles.ai_candidates(db)


def test_a_cycle_of_another_author_is_not_joined(rows, libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        for n, title in (("1", "Początek"), ("2", "Ciąg dalszy")):
            _add(db, rows, libs, books, f"Zqrobot {n}.epub", title, series="Zqrobot", number=n,
                 authors=["Yan Brink"])
        dump = _dump(db)
        other = _add(db, rows, libs, dump, "Zqrobot 4. Receptury.epub", "Zqrobot 4. Receptury",
                     authors=["Xavier Zorn"])
        same = _add(db, rows, libs, dump, "Zqrobot 3. Koniec.epub", "Zqrobot 3. Koniec", authors=["Yan Brink"])
        book_titles.fix_all(db)
        assert db.get(Comic, other).series_name == "Zqrobot 4. Receptury"  # a weak reading, another author
        assert (db.get(Comic, same).series_name, db.get(Comic, same).number) == ("Zqrobot", "3")


def test_cycles_are_linear_in_the_books():
    """Cycles must stay linear in the number of books: an older version made a pass over every book per cycle,
    working the author out again each time, which made a large library slow."""
    import time

    comics = []
    for n in range(2400):
        author = json.dumps({"author": [f"Zqauthor{n % 1200} Zorn"]})
        comics.append(Comic(id=10_000_000 + n, file_name=f"zq{n}.epub", format="book", creators_json=author,
                            title=f"Zqcykl{n % 1200} tom {n % 2 + 1} Tytuł {n}"))
    for n in range(2400):
        comics.append(Comic(id=20_000_000 + n, file_name=f"zqx{n}.epub", format="book", title=f"Zqsamotna {n}",
                            creators_json=json.dumps({"author": [f"Zqauthor{n % 1200} Zorn"]})))
    with session_scope() as db:
        started = time.process_time()  # not the clock on the wall: other work on the machine is no fault of the code
        found, _ = book_titles.cycles(db, comics)
        took = time.process_time() - started
    assert len(found) == 2400 and took < 5, took


def test_apply_reads_the_cycles_the_list_showed(rows, libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        locked = _add(db, rows, libs, books, "Zqsaga 2.epub", "Zqsaga 2. Drugi. eBook", authors=["Ola Zorn"],
                      locked=["title", "series_name"])
        _add(db, rows, libs, _dump(db), "Zqsaga 3.epub", "Zqsaga 3. Trzeci", authors=["Ola Zorn"], edited=["series"])
        row = next(r for r in book_titles.plan(db)["review"] if r["comic_id"] == locked)
        assert (row["new_title"], row["new_series"]) == ("Zqsaga 2. Drugi",) * 2  # a manually edited Dump book: no cycle
        out = book_titles.apply_owner(db, locked, row["new_title"], row["new_series"], by="zq")
        assert out["title"] == "Zqsaga 2. Drugi"


def test_ai_answer_fields_are_capped_and_clean():
    got = book_titles.clean_answer({"title": "Zq\x00Tytuł\x1f", "series": "S" * 1000, "number": "1" * 100,
                                    "authors": ["A" * 500, "Jan\x07 Zorn", 7], "confidence": 0.9}, "zq-stem")
    assert got["title"] == "Zq Tytuł" and len(got["series"]) == 255 and len(got["number"]) == 32
    assert [len(a) for a in got["authors"]] == [128, 8] and got["authors"][1] == "Jan Zorn"


def test_huge_untrusted_titles_are_fast(dump_books):
    """An EPUB dc:title can be megabytes and a PDF Title is unbounded: the cycle and magazine patterns backtrack
    quadratically, so the names are capped before they get there."""
    import time

    from app.services import magazines

    folder, _ = dump_books
    huge = "a " * 500_000 + "tom 2"
    started = time.monotonic()
    cycle_pattern(huge)
    slug_cycle("a-" * 500_000 + "ebookpoint")
    magazines.parse(huge, generic=True, bare=True)
    magazines.parse("Zz " + "x." * 500_000, generic=True, bare=True)
    assert time.monotonic() - started < 1
    path = bookfiles.make_epub(folder / "Zqhuge.epub", "Zq " + "a " * 500_000, ["Jan Zorn"])
    started = time.monotonic()
    with session_scope() as db:
        comic = import_file(db, path)
        assert len(comic.title) <= 512 and len(comic.series_name) <= 512
    assert time.monotonic() - started < 5


def test_a_locked_slug_title_with_an_ebook_tail_gets_the_cleaned_proposal(rows, libs):  # noqa: F811
    """A locked "<slug>. eBook. Pdf" was proposed as the bare slug (title and series); the
    list should offer the slug's reading, as the Dump card does."""
    slug = "zqbotanika-ogolna-notatki-ogrodnika-izabela-zorn-ebookpoint"
    with session_scope() as db:
        books = _books_lib(db, libs)
        a = _add(db, rows, libs, books, f"{slug}.pdf", f"{slug}. eBook. Pdf", authors=["Izabela Zorn"],
                 locked=["title", "series_name"])
        row = next(r for r in book_titles.plan(db)["review"] if r["comic_id"] == a)
        assert (row["new_title"], row["new_series"]) == ("Zqbotanika ogolna notatki ogrodnika",) * 2
        assert row["series"] == f"{slug}. eBook. Pdf"  # the series changes too: the list shows it
        book_titles.apply_owner(db, a, row["new_title"], row["new_series"], by="zq")
        comic = db.get(Comic, a)
        assert (comic.title, comic.series_name) == ("Zqbotanika ogolna notatki ogrodnika",) * 2
        assert all(r["comic_id"] != a for r in book_titles.plan(db)["review"])  # no second proposal


def test_a_series_name_loses_its_own_year_in_brackets(dump_books):
    """A name like "Sketchbook Vol. 2 (2019).pdf" (that name as its PDF title too) became the series
    "Sketchbook Vol. 2 (2019)" with the year 2019: the Dump showed "New series: ... (2019) (2019)". It is the second
    volume of "Sketchbook", as without the year."""
    folder, _ = dump_books
    with session_scope() as db:
        comic = import_file(db, _pdf(folder / "Zqdoodlebook Vol. 2 (2019).pdf"))
        assert (comic.series_name, comic.number, comic.year) == ("Zqdoodlebook", "2", 2019)
        item = organizer.propose(db, comic)
        assert (item.series, item.number) == ("Zqdoodlebook", "2")
