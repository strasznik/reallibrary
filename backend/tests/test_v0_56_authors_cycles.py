"""0.56 (books part 1, authors and cycles): authors of books as entities (services/book_authors.py),
book cycles on the existing Series (services/book_cycles.py), the author notes job (services/author_bio.py) and the
Dump's Author / Cycle + Volume fields. Made-up names (surnames start with "Zz" so other test modules never meet them)."""

import json
import sys
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Author, AuthorAlias, BookAuthor, Comic, OrganizeItem, ReadProgress, Series, User
from app.services import ai_fill, author_bio, book_authors, book_cycles, organizer
from app.services.authors import author_key
from app.services.books import parse_book_filename, read_epub
from app.services.library import lock, locked_fields
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


def _book(db, libs, folder: str, title: str, authors: list[str], **kw) -> Comic:  # noqa: F811
    books = _books_lib(db, libs)
    path = Path(books.path) / folder / f"{title}.epub"
    bookfiles.make_epub(path, title, authors, **kw)
    comic = import_file(db, path)
    db.flush()
    return comic


def _author_of(db, comic: Comic) -> list[Author]:
    ids = list(db.scalars(select(BookAuthor.author_id).where(BookAuthor.comic_id == comic.id)
                          .order_by(BookAuthor.position)))
    return [db.get(Author, i) for i in ids]


# --- normalisation ----------------------------------------------------------------------------------------------

def test_one_key_for_order_case_comma_and_polish_diacritics():
    same = ["Andrzej Sapkowski", "Sapkowski, Andrzej", "SAPKOWSKI Andrzej", "Andrzej Sapkówski", "sapkowski andrzej"]
    assert len({author_key(n) for n in same}) == 1
    assert author_key("Łukasz Orbitowski") == author_key("Lukasz ORBITOWSKI") == author_key("Orbitowski, Łukasz")
    assert author_key("Stanisław Lem") == author_key("Lem Stanislaw")
    assert author_key("Zbigniew Żółć") == author_key("Zolc, Zbigniew")
    assert author_key("A. Sapkowski") == author_key("Sapkowski A.")  # initials: one spelling of its own
    assert author_key("A. Sapkowski") != author_key("Andrzej Sapkowski")


def test_compat_initials_surname_and_other_people():
    c = book_authors.compat
    assert c("A. Sapkowski", "Andrzej Sapkowski") == book_authors.INITIALS
    assert c("Sapkowski A.", "Sapkowski, Andrzej") == book_authors.INITIALS
    assert c("J. R. R. Tolkien", "John Ronald Reuel Tolkien") == book_authors.INITIALS
    assert c("Sapkowski", "Andrzej Sapkowski") == book_authors.SURNAME  # weak: never automatic
    assert c("Anna Sapkowski", "Andrzej Sapkowski") is None  # two given names: two people
    assert c("J. Smith", "K. Smith") is None
    assert c("B. Sapkowski", "Andrzej Sapkowski") is None
    assert c("Andrzej Sapkowski", "Sapkówski, Andrzej") == book_authors.SAME


def test_display_form_reads_given_name_first():
    d = book_authors.display_form
    assert d("Sapkowski, Andrzej") == "Andrzej Sapkowski"
    assert d("Sapkowski A.") == "A. Sapkowski"
    # ("Piers Anthony" must not become "Anthony Piers"): a given name in second place is no reason to
    # turn a name round; only a comma, or the family name of an author the library has (``db``)
    assert d("Sapkowski Andrzej") == "Sapkowski Andrzej"
    assert d("Piers Anthony") == "Piers Anthony"
    assert d("Ursula K. Le Guin") == "Ursula K. Le Guin"


def test_split_names_turns_family_given_round_and_drops_duplicates():
    # "Family, Given" is one person, given name first; "," or ";" between people
    assert book_authors.split_names("Sapkowski, Andrzej; Neil Gaiman ; andrzej sapkowski;") == \
        ["Andrzej Sapkowski", "Neil Gaiman"]


# --- linking ----------------------------------------------------------------------------------------------------

def test_variants_become_one_author_and_initials_join_the_only_match(libs):  # noqa: F811
    with session_scope() as db:
        a = _book(db, libs, "Zzsap", "Zz056 Ostatnie", ["Andrzej Zzsapkowski"])
        b = _book(db, libs, "Zzsap", "Zz056 Miecz", ["Zzsapkowski, Andrzej"])
        c = _book(db, libs, "Zzsap", "Zz056 Krew", ["ZZSAPKOWSKI Andrzej"])
        d = _book(db, libs, "Zzsap", "Zz056 Czas", ["A. Zzsapkowski"])
        e = _book(db, libs, "Zzsap", "Zz056 Wieza", ["Zzsapkowski A."])
        f = _book(db, libs, "Zzsap", "Zz056 Pani", ["Andrzej Zzsapkówski"])
        db.commit()
        assert all(x.authors_dirty for x in (a, b, c, d, e, f))  # the attribute events marked them
        book_authors.sync_all(db)
        ids = {_author_of(db, x)[0].id for x in (a, b, c, d, e, f)}
        assert len(ids) == 1
        author = db.get(Author, ids.pop())
        assert author.name == "Andrzej Zzsapkowski"  # the fullest spelling, given name first
        assert not any(x.authors_dirty for x in (a, b, c, d, e, f))
        spellings = set(db.scalars(select(AuthorAlias.spelling).where(AuthorAlias.author_id == author.id)))
        assert {"A. Zzsapkowski", "Andrzej Zzsapkowski"} <= spellings


def test_two_possible_people_never_merge_automatically(libs):  # noqa: F811
    with session_scope() as db:
        anna = _book(db, libs, "Zzlem", "Zz056 Anna One", ["Anna Zzlemka"])
        adam = _book(db, libs, "Zzlem", "Zz056 Adam One", ["Adam Zzlemka"])
        db.commit()
        book_authors.sync_all(db)
        short = _book(db, libs, "Zzlem", "Zz056 Short One", ["A. Zzlemka"])
        db.commit()
        book_authors.sync_all(db)
        a1, a2, a3 = (_author_of(db, x)[0].id for x in (anna, adam, short))
        assert len({a1, a2, a3}) == 3  # "A." could be Anna or Adam: its own author
        rows = [r for r in book_authors.merge_proposals(db) if a3 in (r["target"]["id"], r["source"]["id"])]
        assert len(rows) == 2 and all(r["ambiguous"] for r in rows)
        assert all(r["target"]["id"] in (a1, a2) and r["source"]["id"] == a3 for r in rows)  # fuller name stays
        assert not [r for r in book_authors.merge_proposals(db)
                    if {r["target"]["id"], r["source"]["id"]} == {a1, a2}]  # Anna and Adam: never proposed


def test_surname_alone_is_only_proposed(libs):  # noqa: F811
    with session_scope() as db:
        full = _book(db, libs, "Zzsur", "Zz056 Surname Full", ["Henryk Zzsurnamer"])
        bare = _book(db, libs, "Zzsur", "Zz056 Surname Bare", ["Zzsurnamer"])
        db.commit()
        book_authors.sync_all(db)
        x, y = _author_of(db, full)[0].id, _author_of(db, bare)[0].id
        assert x != y
        row = next(r for r in book_authors.merge_proposals(db) if {r["target"]["id"], r["source"]["id"]} == {x, y})
        assert row["why"] == book_authors.SURNAME and row["target"]["id"] == x


def test_merge_list_merge_undo_and_different_people(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        one = _book(db, libs, "Zzmer", "Zz056 Merge One", ["Tadeusz Zzmerger"])
        two = _book(db, libs, "Zzmer", "Zz056 Merge Two", ["Zzmerger"])
        db.commit()
        book_authors.sync_all(db)
        target, source = _author_of(db, one)[0].id, _author_of(db, two)[0].id
        one_id, two_id = one.id, two.id
    rows = client.get("/api/books/author-merges", headers=H).json()["proposals"]
    assert any(r["target"]["id"] == target and r["source"]["id"] == source for r in rows)
    r = client.post("/api/books/authors/merge", json={"target_id": target, "source_id": source}, headers=H)
    assert r.status_code == 200, r.text
    merge_id = r.json()["merge_id"]
    assert r.json()["target"]["books"] == 2
    with session_scope() as db:
        assert db.get(Author, source) is None
        assert _author_of(db, db.get(Comic, two_id))[0].id == target
        db.get(Comic, two_id).authors_dirty = True  # an automatic relink never splits the owner's merge
        db.get(Comic, one_id).authors_dirty = True
        db.commit()
        book_authors.sync_all(db)
        assert _author_of(db, db.get(Comic, two_id))[0].id == target
    works = client.get("/api/authors/works?name=Zzmerger", headers=H).json()
    assert works["entity"]["id"] == target and works["total"] == 2 and works["name"] == "Tadeusz Zzmerger"
    r = client.post(f"/api/books/author-merges/{merge_id}/undo", headers=H)
    assert r.status_code == 200, r.text
    with session_scope() as db:
        assert _author_of(db, db.get(Comic, two_id))[0].id != target
        assert _author_of(db, db.get(Comic, one_id))[0].id == target
        back = _author_of(db, db.get(Comic, two_id))[0].id
    assert client.post(f"/api/books/author-merges/{merge_id}/undo", headers=H).status_code == 409
    r = client.post("/api/books/authors/different", json={"a_id": target, "b_id": back}, headers=H)
    assert r.status_code == 200
    rows = client.get("/api/books/author-merges", headers=H).json()["proposals"]
    assert not any({r["target"]["id"], r["source"]["id"]} == {target, back} for r in rows)


def test_rename_and_canonical_spelling_are_kept(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        one = _book(db, libs, "Zzren", "Zz056 Rename One", ["Zzrenamer, Piotr"])
        db.commit()
        book_authors.sync_all(db)
        aid = _author_of(db, one)[0].id
        assert db.get(Author, aid).name == "Piotr Zzrenamer"
    r = client.patch(f"/api/books/authors/{aid}", json={"name": "Zzrenamer, Piotr"}, headers=H)
    assert r.status_code == 200 and r.json()["name"] == "Zzrenamer, Piotr" and r.json()["name_locked"]
    assert client.patch(f"/api/books/authors/{aid}", json={"name": "  "}, headers=H).status_code == 400
    with session_scope() as db:
        _book(db, libs, "Zzren", "Zz056 Rename Two", ["Piotr Zzrenamer"])
        db.commit()
        book_authors.sync_all(db)
        assert db.get(Author, aid).name == "Zzrenamer, Piotr"  # the owner's spelling stays
    r = client.patch(f"/api/books/authors/{aid}", json={"bio": "Own words."}, headers=H)
    assert r.json()["bio"] == "Own words." and r.json()["bio_source"] == "owner"


def test_separate_a_spelling(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        full = _book(db, libs, "Zzsep", "Zz056 Sep Full", ["Marek Zzseparat"])
        short = _book(db, libs, "Zzsep", "Zz056 Sep Short", ["M. Zzseparat"])
        db.commit()
        book_authors.sync_all(db)
        aid = _author_of(db, full)[0].id
        assert _author_of(db, short)[0].id == aid  # the one initials match
        short_id = short.id
    key = author_key("M. Zzseparat")
    r = client.post(f"/api/books/authors/{aid}/separate", json={"key": key}, headers=H)
    assert r.status_code == 200, r.text
    with session_scope() as db:
        assert _author_of(db, db.get(Comic, short_id))[0].id == r.json()["id"] != aid
        db.get(Comic, short_id).authors_dirty = True
        db.commit()
        book_authors.sync_all(db)
        assert _author_of(db, db.get(Comic, short_id))[0].id != aid  # kept apart for good
        rows = book_authors.merge_proposals(db)
        assert not any({x["target"]["id"], x["source"]["id"]} == {aid, r.json()["id"]} for x in rows)


def test_filter_books_by_author(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        one = _book(db, libs, "Zzfil", "Zz056 Filter One", ["Ewa Zzfiltrowa"])
        _book(db, libs, "Zzfil", "Zz056 Filter Other", ["Jan Zzinny"])
        db.commit()
        book_authors.sync_all(db)
        aid = _author_of(db, one)[0].id
        one_id, series_id, lib = one.id, one.series_id, one.library_id
    comics = client.get(f"/api/comics?author_id={aid}&library_id={lib}", headers=H).json()
    items = comics["items"] if isinstance(comics, dict) else comics
    assert [c["id"] for c in items] == [one_id]
    series = client.get(f"/api/series?author_id={aid}&library_id={lib}", headers=H).json()
    assert [s["id"] for s in series] == [series_id]
    listing = client.get("/api/books/authors?q=zzfiltrowa", headers=H).json()
    assert listing == [{"id": aid, "name": "Ewa Zzfiltrowa", "books": 1}]
    assert "Ewa Zzfiltrowa" in client.get("/api/suggest/author", headers=H).json()


def test_a_trashed_or_format_row_loses_its_links(libs):  # noqa: F811
    with session_scope() as db:
        one = _book(db, libs, "Zztr", "Zz056 Trash One", ["Olga Zztrasher"])
        db.commit()
        book_authors.sync_all(db)
        assert _author_of(db, one)
        one.trashed = True
        db.commit()
        assert one.authors_dirty
        book_authors.sync_all(db)
        assert _author_of(db, one) == []
        assert db.scalar(select(AuthorAlias).where(AuthorAlias.key == author_key("Olga Zztrasher"))) is None  # pruned


def test_set_book_authors_from_a_source_never_over_the_owner(libs):  # noqa: F811
    with session_scope() as db:
        bare = _book(db, libs, "Zzsrc", "Zz056 Source Bare", [])
        bare.creators_json = "{}"
        owned = _book(db, libs, "Zzsrc", "Zz056 Source Owned", [])
        owned.creators_json = "{}"
        lock(owned, "creators")
        db.flush()
        assert book_authors.set_book_authors(db, bare, ["Zofia Zzsource"], "isbn") is True
        assert _author_of(db, bare)[0].name == "Zofia Zzsource" and "creators" not in locked_fields(bare)
        assert book_authors.set_book_authors(db, owned, ["Zofia Zzsource"], "isbn") is False
        assert book_authors.set_book_authors(db, bare, ["Other Zzname"], "isbn") is False  # has authors already
        db.commit()


# --- cycles -----------------------------------------------------------------------------------------------------

def test_volumes_ranges_and_missing():
    assert book_cycles.volumes_of("3") == [3]
    assert book_cycles.volumes_of("1-6") == [1, 2, 3, 4, 5, 6]
    assert book_cycles.volumes_of("2.5") == [] and book_cycles.volumes_of(None) == []
    s = Series(name="Zz Cycle", book_total=None)
    books = [Comic(id=1, number="1", title="A"), Comic(id=2, number="4", title="D")]
    assert book_cycles.missing(s, books) == [2, 3]  # gaps below the highest
    s.book_total = 6
    assert book_cycles.missing(s, books) == [2, 3, 5, 6]  # and up to the total
    assert book_cycles.missing(s, [Comic(id=3, number="1-6", title="Omni")]) == []
    ph = book_cycles.placeholders(s, books)
    assert [(p["number"], p["source"]) for p in ph] == [("2", "gap"), ("3", "gap"), ("5", "total"), ("6", "total")]


def test_missing_volumes_make_sense():
    def missing(numbers, total=None, titles=()):
        books = [Comic(number=n, title=f"Part {i}") for i, n in enumerate(numbers)] + [Comic(title=t) for t in titles]
        return book_cycles.missing(Series(name="Winter Gardens", book_total=total), books)

    # one book numbered 227 does not miss 226 others; a cycle's volume 3, or a known total, does
    assert missing(["227"]) == [] and missing(["227", "229"]) == [228] and missing([]) == []
    assert missing(["3"]) == [1, 2] and missing(["11"], total=12) == [*range(1, 11), 12]
    assert missing(["12", "13", "15"]) == [*range(1, 12), 14]
    # the first volume is often named like the cycle, without a number
    assert missing(["3"], titles=["Winter gardens"]) == [2]
    assert missing([], total=3, titles=["Winter Gardens"]) == [2, 3]
    assert missing(["3"], titles=["Winter Gardens: a Guide"]) == [1, 2]
    s = Series(name="Winter Gardens", book_total=3)
    assert book_cycles.view(s, [Comic(id=1, title="Winter Gardens"), Comic(id=2, number="2", title="Snow")], {})["owned"] == 2


def test_cycle_order_next_unread_and_stand_in():
    s = Series(name="Zz Saga")
    books = [Comic(id=10, number="3", title="C"), Comic(id=11, number="1", title="A"), Comic(id=12, number="2", title="B")]
    assert [b.id for b in book_cycles.ordered(books)] == [11, 12, 10]
    progress = {11: ReadProgress(completed=True)}
    assert book_cycles.next_unread(books, progress).id == 12
    assert book_cycles.is_cycle(s, books)
    alone = Series(name="Lonely Title")
    assert not book_cycles.is_cycle(alone, [Comic(id=1, title="Lonely Title")])
    assert book_cycles.is_cycle(alone, [Comic(id=1, title="Other", number=None)])


def test_total_owner_lock_and_validation():
    s = Series(name="Zz T")
    assert book_cycles.set_total(s, 5, book_cycles.AI) and s.book_total == 5
    assert not book_cycles.set_total(s, 7, "isbn")  # never over a total that is there
    assert book_cycles.set_total(s, 8, book_cycles.OWNER) and (s.book_total, s.book_total_source) == (8, "owner")
    assert not book_cycles.set_total(s, 9, book_cycles.AI) and s.book_total == 8
    book_cycles.set_total(s, None, book_cycles.OWNER)
    assert s.book_total is None and s.book_total_source is None
    assert book_cycles.valid_total("6") == 6 and book_cycles.valid_total("") is None
    for bad in (0, 501, 2.5, "x", True):
        with pytest.raises(ValueError):
            book_cycles.valid_total(bad)


def test_series_page_shows_the_cycle_and_the_owner_sets_the_total(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        b1 = _book(db, libs, "Zzcyc", "Zz056 Cycle One", ["Ida Zzcycler"], series="Zz056 Wiedzmin", index="1")
        b3 = _book(db, libs, "Zzcyc", "Zz056 Cycle Three", ["Ida Zzcycler"], series="Zz056 Wiedzmin", index="3")
        db.commit()
        assert b1.series_id == b3.series_id
        sid, ids = b1.series_id, (b1.id, b3.id)
    page = client.get(f"/api/series/{sid}", headers=H).json()
    assert page["cycle"]["is_cycle"] and page["cycle"]["missing"] == [2] and page["cycle"]["order"] == list(ids)
    assert page["cycle"]["next_id"] == ids[0] and page["next_comic_id"] == ids[0]
    assert [m["number"] for m in page["missing"]] == ["2"]
    r = client.put(f"/api/books/cycles/{sid}/total", json={"total": 5}, headers=H)
    assert r.json() == {"total": 5, "total_source": "owner"}
    assert client.put(f"/api/books/cycles/{sid}/total", json={"total": 0}, headers=H).status_code == 400
    page = client.get(f"/api/series/{sid}", headers=H).json()
    assert page["cycle"]["missing"] == [2, 4, 5] and page["cycle"]["total"] == 5
    with session_scope() as db:
        comic = db.get(Comic, ids[0])
        assert not book_cycles.apply_ai_total(db, comic, {"cycle_total": 9})  # never over the owner's
        assert db.get(Series, sid).book_total == 5
    assert "Zz056 Wiedzmin" in client.get("/api/suggest/cycle", headers=H).json()


def test_set_from_source_fills_a_book_without_a_cycle_only(libs):  # noqa: F811
    with session_scope() as db:
        free = _book(db, libs, "Zzsrc2", "Zz056 Free Book", ["Ola Zzsrc"])
        owned = _book(db, libs, "Zzsrc2", "Zz056 Owned Book", ["Ola Zzsrc"])
        lock(owned, "series_name")
        db.flush()
        assert book_cycles.stand_in(free.series_name, free.title)
        filled = book_cycles.set_from_source(db, free, cycle="Zz056 Source Saga", volume="2", total=4, source="isbn")
        assert filled == ["cycle", "volume", "total"]
        saga = db.get(Series, free.series_id)
        assert saga.name == "Zz056 Source Saga" and free.number == "2"
        assert (saga.book_total, saga.book_total_source) == (4, "isbn")
        assert "series_name" not in locked_fields(free)
        assert book_cycles.set_from_source(db, owned, cycle="Zz056 Source Saga", volume="3", source="isbn") == []
        assert book_cycles.set_from_source(db, free, cycle="Another", volume="9", source="isbn") == []  # has one
        db.commit()


def test_ai_fill_takes_an_existing_cycles_spelling_and_never_the_owners(libs):  # noqa: F811
    with session_scope() as db:
        _book(db, libs, "Zzai", "Zz056 AI One", ["Kuba Zzai"], series="Zz056 Kroniki Diuny", index="1")
        new = _book(db, libs, "Zzai", "Zz056 AI Two", ["Kuba Zzai"])
        db.commit()
        data = {"series": "zz056 kroniki DIUNY", "number": "2", "confidence": 0.9, "writer": [], "cycle_total": 6}
        assert "series" in ai_fill.apply_book(new, data, "p1")
        assert new.series_name == "Zz056 Kroniki Diuny" and new.number == "2"
        owned = _book(db, libs, "Zzai", "Zz056 AI Three", ["Kuba Zzai"])
        lock(owned, "series_name")
        assert "series" not in ai_fill.apply_book(owned, data, "p1")
        assert owned.series_name == owned.title
        db.commit()


def test_ai_book_prompt_lists_existing_cycles(libs, monkeypatch):  # noqa: F811
    from app.services import ai

    seen = {}

    def fake(settings, prompt, cover, system, schema, plan):
        seen["prompt"], seen["schema"] = prompt, schema
        return {"confidence": 0.1}

    monkeypatch.setattr(ai, "_ask_web", fake)
    monkeypatch.setattr(ai, "_cover_jpeg", lambda comic: None)
    with session_scope() as db:
        _book(db, libs, "Zzpr", "Zz056 Prompt One", ["Lena Zzprompt"], series="Zz056 Prompt Saga", index="1")
        two = _book(db, libs, "Zzpr", "Zz056 Prompt Two", ["Lena Zzprompt"])
        db.commit()
        ai.suggest({"_language": "Polish"}, two)
    assert "Zz056 Prompt Saga" in seen["prompt"] and "existing_cycles" in seen["prompt"]
    assert "cycle_total" in seen["schema"]["required"]


# --- EPUB series metadata and file names ------------------------------------------------------------------------

def test_epub3_belongs_to_collection_is_read(tmp_path):
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="id">x</dc:identifier><dc:title>Krew elfów</dc:title><dc:creator>Andrzej Sapkowski</dc:creator>
<dc:language>pl</dc:language>
<meta property="belongs-to-collection" id="c1">Wiedźmin</meta>
<meta refines="#c1" property="collection-type">series</meta>
<meta refines="#c1" property="group-position">3</meta>
</metadata>
<manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="ch1"/></spine></package>"""
    path = tmp_path / "krew.epub"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                    'full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("content.opf", opf)
        zf.writestr("ch1.xhtml", "<html><body><p>x</p></body></html>")
    info = read_epub(path)
    assert (info.series, info.series_index, info.authors) == ("Wiedźmin", "3", ["Andrzej Sapkowski"])
    calibre = bookfiles.make_epub(tmp_path / "c.epub", "Mort", ["T. P."], series="Discworld", index="4.0")
    assert (read_epub(calibre).series, read_epub(calibre).series_index) == ("Discworld", "4")


@pytest.mark.parametrize("stem,series,number,title,author", [
    ("Andrzej Sapkowski - Wiedźmin, tom 3 - Krew elfów", "Wiedźmin", "3", "Krew elfów", "Andrzej Sapkowski"),
    ("Krew elfów (Wiedźmin #3)", "Wiedźmin", "3", "Krew elfów", None),
    ("Sapkowski Andrzej - Krew elfów [Wiedźmin, tom 3] (1994)", "Wiedźmin", "3", "Krew elfów", "Andrzej Sapkowski"),
    ("Frank Herbert - Diuna 1-6 - Kroniki Diuny", "Diuna", "1-6", "Kroniki Diuny", "Frank Herbert"),
    ("Dune (Dune Chronicles, Book 1) - Frank Herbert", "Dune Chronicles", "1", "Dune", "Frank Herbert"),
    ("Some Title (2001)", None, None, "Some Title", None),
])
def test_file_names_with_cycles(stem, series, number, title, author):
    p = parse_book_filename(stem)
    assert (p["series"], p["number"], p["title"], p["author"]) == (series, number, title, author)


# --- Dump fields ------------------------------------------------------------------------------------------------

def _dump_book(db, libs, name: str, authors: list[str], **kw):  # noqa: F811
    books = _books_lib(db, libs)
    path = libs / "Dump" / f"{name}.epub"
    bookfiles.make_epub(path, name, authors, **kw)
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    organizer.update_item(db, item, {"format": "book", "library_id": books.id})
    db.flush()
    return books, comic, item


def test_dump_author_and_cycle_fields(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, _c, plain = _dump_book(db, libs, "Zz056 Dump Plain", ["Rafal Zzdumper"])
        _b, _c, cyc = _dump_book(db, libs, "Zz056 Dump Cyc", ["Rafal Zzdumper"], series="Zz056 Dump Saga", index="2")
        db.commit()
        plain_id, cyc_id = plain.id, cyc.id
    r = client.patch(f"/api/dump/items/{plain_id}", json={"author": "Zzdumper, Rafał ; Nina Zzdumper"}, headers=H)
    assert r.status_code in (200, 202), r.text
    body = r.json()
    assert body["author"] == "Rafał Zzdumper, Nina Zzdumper" and "author" in body["edited"]
    assert body["file_authors"] == "Rafal Zzdumper" and body["book_cycle"] is None
    r = client.patch(f"/api/dump/items/{cyc_id}", json={"number": "3"}, headers=H)
    assert r.json()["book_cycle"] == "Zz056 Dump Saga" and r.json()["number"] == "3"
    with session_scope() as db:
        item = db.get(OrganizeItem, plain_id)
        organizer.propose(db, item.comic)  # a proposal pass keeps the owner's author
        assert item.author == "Rafał Zzdumper, Nina Zzdumper"
        db.commit()
    r = client.patch(f"/api/dump/items/{plain_id}", json={"author": ""}, headers=H)
    assert r.json()["author"] is None and "author" not in r.json()["edited"]


def test_dump_accept_sets_the_owners_author_and_cycle_locked(libs):  # noqa: F811
    with session_scope() as db:
        books, comic, item = _dump_book(db, libs, "Zz056 Accept Book", ["Wrong Zzname"])
        organizer.update_item(db, item, {"author": "Zzakceptor, Bogdan", "series": "Zz056 Accept Saga",
                                         "number": "4"})
        organizer.apply_item(db, item)
        db.commit()
        assert comic.library_id == books.id
        assert json.loads(comic.creators_json)["author"] == ["Bogdan Zzakceptor"]
        assert {"creators", "series_name", "number"} <= set(locked_fields(comic))
        saga = db.get(Series, comic.series_id)
        assert saga.name == "Zz056 Accept Saga" and comic.number == "4"
        authors = _author_of(db, comic)
        assert [a.name for a in authors] == ["Bogdan Zzakceptor"]
        page = book_cycles.view(saga, [comic], {})
        assert page["missing"] == [1, 2, 3]
        side = json.loads(Path(comic.path + ".comicvine.json").read_text())
        assert "creators" in (side.get("locked_fields") or [])


def test_dump_without_author_keeps_the_files_authors(libs):  # noqa: F811
    with session_scope() as db:
        _books, comic, item = _dump_book(db, libs, "Zz056 Keep Author", ["Hanna Zzkeeper"])
        organizer.apply_item(db, item)
        db.commit()
        assert json.loads(comic.creators_json)["author"] == ["Hanna Zzkeeper"]
        assert "creators" not in locked_fields(comic)
        book_authors.sync_all(db)
        assert [a.name for a in _author_of(db, comic)] == ["Hanna Zzkeeper"]


# --- author notes -----------------------------------------------------------------------------------------------

def _providers(monkeypatch):
    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "p1", "ai_provider": "local"}])


def test_background_notes_cap_owner_text_and_unknown(libs, monkeypatch):  # noqa: F811
    _providers(monkeypatch)
    asked = []

    def fake_ask(settings, info, web):
        asked.append((info["author"], web))
        if "Unknown" in info["author"]:
            return {"bio": "Guess.", "confidence": 0.2}
        return {"bio": f"About {info['author']}.", "confidence": 0.9}

    monkeypatch.setattr(author_bio, "ask", fake_ask)
    with session_scope() as db:
        for name in ("Bio Zzwriter", "Unknown Zzwriter", "Owned Zzwriter"):
            _book(db, libs, "Zzbio", f"Zz056 Bio {name}", [name])
        db.commit()
        book_authors.sync_all(db)
        owned = book_authors.of_name(db, "Owned Zzwriter")
        book_authors.set_bio(db, owned, "Mine.")
        for a in db.scalars(select(Author).where(Author.bio_source.is_(None))):
            if "Zzwriter" not in a.name:
                a.bio_source = "none"  # other modules' authors: not this test's
        settings_store.set_setting(db, author_bio.DAILY, 1)
        settings_store.set_setting(db, author_bio.USED, None)
        db.commit()
        out = author_bio.run(db, Ctx())
        assert "1 written" in out and "continues tomorrow" in out and len(asked) == 1
        settings_store.set_setting(db, author_bio.DAILY, 5)
        db.commit()
        author_bio.run(db, Ctx())
        assert {n for n, _ in asked} == {"Bio Zzwriter", "Unknown Zzwriter"} and not any(w for _, w in asked)
        assert book_authors.of_name(db, "Bio Zzwriter").bio == "About Bio Zzwriter."
        unknown = book_authors.of_name(db, "Unknown Zzwriter")
        assert unknown.bio is None and unknown.bio_source == "none"
        assert book_authors.of_name(db, "Owned Zzwriter").bio == "Mine."
        asked.clear()
        author_bio.run(db, Ctx())
        assert asked == []  # nobody asked twice in the background
        # the owner's click asks again (with the web step), also for one the AI did not know
        author_bio.run(db, Ctx(), {"author_ids": [unknown.id], "owner": True})
        assert asked == [("Unknown Zzwriter", True)]
        settings_store.set_setting(db, author_bio.DAILY, 20)
        db.commit()


def test_background_notes_step_aside_when_paused(libs, monkeypatch):  # noqa: F811
    _providers(monkeypatch)
    monkeypatch.setattr(author_bio, "ask", lambda *a: pytest.fail("asked while paused"))
    monkeypatch.setattr(jobs, "held_by_pause", lambda ctx: True)
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **k: queued.append(t))
    with session_scope() as db:
        _book(db, libs, "Zzbio2", "Zz056 Paused Book", ["Paused Zzwriter"])
        db.commit()
        book_authors.sync_all(db)
        out = author_bio.run(db, Ctx())
    assert jobs.PAUSED_BACKGROUND in out and queued == ["author_bio"]


def test_bio_job_is_registered_as_background_ai_work():
    assert "author_bio" in jobs.AI_LANE and "author_bio" in jobs.BACKGROUND_AI_JOBS
    assert "author_bio" in jobs.AUTO_RESUME and "author_bio" not in jobs.FILE_CHANGING
    assert jobs.lane_of("author_bio") == "ai"


def test_owner_click_queues_the_owners_tier(libs, monkeypatch):  # noqa: F811
    client = _admin()
    _providers(monkeypatch)
    calls = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, params=None, **k: calls.append((t, params, k)) or 7)
    with session_scope() as db:
        one = _book(db, libs, "Zzbio3", "Zz056 Click Book", ["Click Zzwriter"])
        db.commit()
        book_authors.sync_all(db)
        aid = _author_of(db, one)[0].id
    r = client.post(f"/api/books/authors/{aid}/bio", headers=H)
    assert r.json() == {"job_id": 7}
    assert calls == [("author_bio", {"author_ids": [aid], "owner": True}, {"by_owner": True})]


def test_one_time_migration_marks_books_once(libs):  # noqa: F811
    from app.db import get_engine
    from app.migrations import AUTHORS_MIGRATION, _link_book_authors

    with session_scope() as db:
        one = _book(db, libs, "Zzmig", "Zz056 Mig Book", ["Mig Zzrator"])
        db.commit()
        book_authors.sync_all(db)
        one_id = one.id
    from sqlalchemy import text

    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM settings WHERE key = :k"), {"k": AUTHORS_MIGRATION})
        _link_book_authors(conn)
        _link_book_authors(conn)  # idempotent: the marker
    with session_scope() as db:
        assert db.get(Comic, one_id).authors_dirty
        book_authors.sync_all(db)
        assert [a.name for a in _author_of(db, db.get(Comic, one_id))] == ["Mig Zzrator"]
    with get_engine().begin() as conn:
        assert conn.execute(text("SELECT 1 FROM settings WHERE key = :k"), {"k": AUTHORS_MIGRATION}).first()


def test_a_given_family_name_is_filed_as_written_from_card_to_folder(libs):  # noqa: F811
    """The Dump card shows "Books: Piers Anthony/..." and the accept files the book there, never under
    "Anthony Piers" (the new author entity's name turned round because "Anthony" is also a given name)."""
    from app.services import book_folders

    with session_scope() as db:
        books = _books_lib(db, libs)
        path = bookfiles.make_epub(libs / "Dump" / "Books" / "Zqxanth Spell.epub", "Zqxanth Spell", ["Piers Anthony"])
        comic = import_file(db, path)
        item = organizer.propose(db, comic)
        db.flush()
        assert Path(item.dest_path).relative_to(books.path).parts[0] == "Piers Anthony"
        organizer.apply_item(db, item)
        db.commit()
        db.refresh(comic)
        assert Path(comic.path).relative_to(books.path).parts[0] == "Piers Anthony"
        book_authors.sync_all(db)
        db.flush()
        assert book_folders.first_author(db, comic) == "Piers Anthony"  # Tidy up keeps it there
    assert book_authors.display_form("Piers Anthony") == "Piers Anthony"
    # a family name the library knows is no reason either ("Sample Author" must not become "Author
    # Sample" next to "Doc Sample"); "Zqsapkowski Andrzej" still joins "Andrzej Zqsapkowski" by its key (the alias)
    assert book_authors.display_form("Zqsapkowski Andrzej") == "Zqsapkowski Andrzej"


def test_a_known_family_name_in_first_place_never_turns_a_name_round(libs):  # noqa: F811
    """"Sample Author" must not become "Author Sample" in the start step because "Doc Sample" exists; a new
    "Thomas Harris" must not flip next to "Dylan Thomas" either."""
    from app.services import book_author_names

    with session_scope() as db:
        _book(db, libs, "Dylan Zqthomas", "Zqmilk Wood", ["Dylan Zqthomas"])
        _book(db, libs, "Doc Zqsample", "Zqsample Notes", ["Doc Zqsample"])
        book_authors.sync_all(db)
        harris = _book(db, libs, "Zqthomas Harris", "Zqred Dragon", ["Zqthomas Harris"])
        sample = _book(db, libs, "Zqsample Author", "Zqsample Story", ["Zqsample Author"])
        book_authors.sync_all(db)
        assert [a.name for a in _author_of(db, harris)] == ["Zqthomas Harris"]
        assert [a.name for a in _author_of(db, sample)] == ["Zqsample Author"]
        # the names stay as written in the book, and the authors pass reads them the same
        assert book_authors.book_names(harris) == ["Zqthomas Harris"]
        assert book_author_names.target(db, harris) is None
        assert book_author_names.target(db, sample) is None
        assert book_authors.clean_names(db, ["Zqthomas Harris"]) == ["Zqthomas Harris"]
        # a spelling family name first still joins the author by its key, shown as the library writes it
        other = _book(db, libs, "x", "Zqsilence", ["Harris Zqthomas"])
        book_authors.sync_all(db)
        assert [a.name for a in _author_of(db, other)] == ["Zqthomas Harris"]
        # a tie of two word orders keeps the author's current name
        flipped = _book(db, libs, "y", "Zqsample Later", ["Author Zqsample"])
        book_authors.sync_all(db)
        assert [a.name for a in _author_of(db, flipped)] == ["Zqsample Author"]
        b_book = _book(db, libs, "z", "Zqb One", ["Abel Zqb"])
        book_authors.sync_all(db)
        two = _book(db, libs, "z", "Zqb Two", ["Abel Zqb"])
        # stored by an older build in the other order (a scan writes the entity's order): the alphabet alone would
        # pick it
        two.creators_json = json.dumps({"author": ["Zqb Abel"]})
        two.authors_dirty = True
        book_authors.sync_all(db)
        assert book_authors.book_names(two) == ["Zqb Abel"]
        assert [a.name for a in _author_of(db, b_book)] == ["Abel Zqb"]
        db.rollback()
