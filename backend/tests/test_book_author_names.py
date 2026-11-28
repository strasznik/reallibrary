"""One rule for a book's authors wherever they are read (``books.people``, ``book_authors.clean_names``),
the Dump's Author field ("A, B"), and the one-time pass over stored authors (``services/book_author_names.py``).
Every name here is made up."""

import json
from pathlib import Path

from sqlalchemy import select

from app import jobs, main, settings_store
from app.db import session_scope
from app.models import Author, AuthorAlias, AuthorMerge, BookAuthor, Comic, Job, OrganizeItem
from app.services import book_author_names as ban
from app.services import book_authors, organizer
from app.services.book_authors import book_names, clean_names, join_names, split_names
from app.services.books import people
from app.services.library import lock
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


# --- the rule ---------------------------------------------------------------------------------------------------------

def test_a_list_split_on_its_commas_is_paired_again():
    hint = "Zqsilent things -- Qanna Zqkowal, Qjan Zqnowak"
    assert people(["Zqkowal", "Qanna", "Zqnowak", "Qjan"], hint=hint) == ["Qanna Zqkowal", "Qjan Zqnowak"]
    assert people(["Zqnowak", "Qjan"], hint="Zqguide -- Qjan Zqnowak -- 2020") == ["Qjan Zqnowak"]
    # the given name may be two words; a cut last name of a long list goes; an acronym stays out of the pairs
    assert people(["Zqkowal", "Qanna Maria", "Zqnowak", "Qjan"]) == ["Qanna Maria Zqkowal", "Qjan Zqnowak"]
    assert people(["Zqkowal", "Qanna", "Zqnowak", "Qjan", "Zqcut"]) == ["Qanna Zqkowal", "Qjan Zqnowak"]
    assert people(["Zqkowal", "Qanna", "Zqnowak", "Qjan", "ZQPG"]) == ["Qanna Zqkowal", "Qjan Zqnowak", "ZQPG"]
    # one string with every comma: the same people
    assert people(["Zqkowal, Qanna, Zqnowak, Qjan"]) == ["Qanna Zqkowal", "Qjan Zqnowak"]
    # two single names the file name writes apart are two people; names without spaces are never pairs
    assert people(["Zqmoku", "Zqtara"], hint="Zqmoku and Zqtara - prints") == ["Zqmoku", "Zqtara"]
    assert people(["山田花子", "田中一郎", "佐藤次郎"]) == ["山田花子", "田中一郎", "佐藤次郎"]
    assert people(["山田花子 & 田中一郎"]) == ["山田花子", "田中一郎"]


def test_family_given_is_turned_round():
    assert people(["Zqtanner, Qchloe"]) == ["Qchloe Zqtanner"]
    assert people(["Zqfennel, Qmichael Rowan"]) == ["Qmichael Rowan Zqfennel"]
    assert people(["Zqmarconi Rossetti", "Qcosimo"], hint="Zqlagoon -- Zqmarconi Rossetti, Qcosimo --") == \
        ["Qcosimo Zqmarconi Rossetti"]
    assert people(["Le Zqvorn, Qodilia K."]) == ["Qodilia K. Le Zqvorn"]
    assert people(["Qjan Zqnowak, Jr."]) == ["Qjan Zqnowak Jr."]  # a suffix is no person
    # two full names stay two people
    assert people(["Qpaulina Zqwal-Zqmat, Qmaciej Zqmat"]) == ["Qpaulina Zqwal-Zqmat", "Qmaciej Zqmat"]


def test_several_people_in_one_string():
    assert people(["Qdave Zqbake; Qsteve Zqtull"]) == ["Qdave Zqbake", "Qsteve Zqtull"]
    assert people(["Zqtokam, Qniki;Zqfenn, Qrosalind;"]) == ["Qniki Zqtokam", "Qrosalind Zqfenn"]
    assert people(["Qgene Zqlom, Qpatrick Zqdax, Qjohn Zqwade"]) == ["Qgene Zqlom", "Qpatrick Zqdax", "Qjohn Zqwade"]
    assert people(["Qbram Zqbarns, Qjoe Zqbora, Qkits Zqholt, and Qlars Zqewart"]) == \
        ["Qbram Zqbarns", "Qjoe Zqbora", "Qkits Zqholt", "Qlars Zqewart"]
    assert people(["Qrobert Zqjessop & Qchris Zqrusa"]) == ["Qrobert Zqjessop", "Qchris Zqrusa"]
    assert people(["Qchris Zqfey i Qmartin Zqnord"]) == ["Qchris Zqfey", "Qmartin Zqnord"]
    assert people(["Zqomachi, Qsanae & Zqisard, Qabner"]) == ["Qsanae Zqomachi", "Qabner Zqisard"]
    assert people(["Qjinhua Zqlu;"]) == ["Qjinhua Zqlu"]
    # a contributor goes when an author is named; a translator is no author
    assert people(["Qchris Zqodell/ słowo wstępne: Qneil Zqstrand"]) == ["Qchris Zqodell"]
    assert people(["Przedmowa: Qjudith Zqwade"]) == ["Qjudith Zqwade"]
    assert people(["Qjuliet Zqcarv (tran_)", "Qrei Zqshima"]) == ["Qrei Zqshima"]
    assert people(["Qleopold Zqholm (Author), Qw. Everard Zqslate (Author)"]) == \
        ["Qleopold Zqholm", "Qw. Everard Zqslate"]
    assert people(["dr Qandrew Zqkemp, dr Qsena Zqgast"]) == ["Qandrew Zqkemp", "Qsena Zqgast"]
    assert people(["Qhenry D: Zqsmyth"]) == ["Qhenry D. Zqsmyth"]  # a file name's "." after an initial


def test_life_years_and_role_words_go():
    assert people(["Zqbers", "Qzbysz", "1931-2007"], hint="Zqart -- Zqbers, Qzbysz, 1931-2007") == ["Qzbysz Zqbers"]
    assert people(["Zqalb", "Qjulia", "1973-"], hint="x") == ["Qjulia Zqalb"]
    assert people(["Zqweber", "Qwit (1958- )"], hint="Zqtadek -- Zqweber, Qwit (1958- )") == ["Qwit Zqweber"]
    assert people(["Zqleith", "Qpeter", "author"], hint="-- Zqleith, Qpeter, author") == ["Qpeter Zqleith"]
    assert people(["Zqhartz", "Qpaula", "1973- author"], hint="Zqeat -- Food, Zqharbour") == ["Qpaula Zqhartz"]
    assert people(["Zqbers, Qzbysz, 1931-2007"]) == ["Qzbysz Zqbers"]


def test_a_publisher_in_the_list_goes_and_acronyms_stay():
    assert people(["Qdave Zqbake; Qsteve Zqtull; Zqbyte Books"], publisher="Zqbyte Books") == \
        ["Qdave Zqbake", "Qsteve Zqtull"]
    assert people(["Qjan Zqnowak", "Zqhouse"], publisher="Zqhouse") == ["Qjan Zqnowak"]
    assert people(["Qjan Zqnowak", "ZQKRA"], publishers={"zqkra"}) == ["Qjan Zqnowak"]
    assert people(["Zqharbour"], publisher="Zqharbour") == ["Zqharbour"]  # the only author stays
    assert people(["ZQALB"]) == ["ZQALB"]
    assert people(["ZQMORK", "Qjan Zqnowak"]) == ["ZQMORK", "Qjan Zqnowak"]
    assert people(["Opracowanie zbiorowe"]) == ["Opracowanie zbiorowe"]
    assert people(["Polscy fani Zqgry, Zqforum"]) == ["Polscy fani Zqgry, Zqforum"]


def test_duplicates_go():
    assert people(["Zqsano, Qemiko; Zqsano, Qanna; Zqsano, Qanna"]) == ["Qemiko Zqsano", "Qanna Zqsano"]
    assert people(["Qkai S. Zqhurst, Qgarth Zqcobb", "Qgarth Zqcobb, Qkai S. Zqhurst"]) == ["Qkai S. Zqhurst",
                                                                                         "Qgarth Zqcobb"]
    assert people(["Qanton Zqwolm", "Qanton Zqwölm"]) == ["Qanton Zqwolm"]


def test_catalogue_capitals_follow_the_librarys_author(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        known = Comic(path=str(Path(books.path) / "zqknown.epub"), library_id=books.id, file_name="zqknown.epub",
                      file_ext=".epub", format="book", title="Zqknown", series_name="Zqknown",
                      creators_json=json.dumps({"author": ["Qnatsu Zqmori"]}))
        db.add(known)
        db.flush()
        book_authors.link(db, known)
        # the author entity decides the order; capitals become normal case
        assert clean_names(db, ["ZQMORI QNATSU"]) == ["Qnatsu Zqmori"]
        assert clean_names(db, ["Zqmori Qnatsu"]) == ["Qnatsu Zqmori"]
        # nobody known: no word order changed blindly
        assert clean_names(db, ["ZQOTHER QNAME"]) == ["Zqother Qname"]
        # a person only the Dump has: a catalogue's capitals in the file name follow another book's order
        dump = Comic(path=str(libs / "Dump" / "zqdump.epub"), library_id=_dump_lib(db).id, file_name="zqdump.epub",
                     file_ext=".epub", format="book", title="Zqdump", series_name="Zqdump",
                     creators_json=json.dumps({"author": ["Qken Zqsuki"]}))
        db.add(dump)
        db.flush()
        assert clean_names(db, ["Zqsuki Qken"], hint="Zqtitle - ZQSUKI QKEN.epub") == ["Qken Zqsuki"]
        assert clean_names(db, ["Zqsuki Qken"], hint="Zqtitle.epub") == ["Zqsuki Qken"]
        db.rollback()


def _dump_lib(db):
    from app.models import Library

    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


def test_join_names_reads_back_the_same_people():
    assert join_names(["Qanna Zqkowal", "Qjan Zqnowak"]) == "Qanna Zqkowal, Qjan Zqnowak"
    assert split_names("Qanna Zqkowal, Qjan Zqnowak") == ["Qanna Zqkowal", "Qjan Zqnowak"]
    # two single names would read back as one person: ";" between them
    assert join_names(["Zqmoku", "Zqtara"]) == "Zqmoku; Zqtara"
    assert split_names("Zqmoku; Zqtara") == ["Zqmoku", "Zqtara"]


def test_pdf_metadata_never_splits_on_every_comma(tmp_path):
    from app.services import books

    class Container:
        def __init__(self, path):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def metadata(self):
            return {"Author": "Zqkowal, Qanna, Zqnowak, Qjan"}

        def page_count(self):
            return 0

    import app.services.archive as archive
    import app.services.isbn as isbn

    original, original_in = archive.PdfContainer, isbn.pdf_in
    archive.PdfContainer, isbn.pdf_in = Container, lambda container, path: ([], [])
    try:
        info = books.read_pdf(tmp_path / "zq.pdf")
    finally:
        archive.PdfContainer, isbn.pdf_in = original, original_in
    assert info.authors == ["Qanna Zqkowal", "Qjan Zqnowak"]


def test_scan_pairs_a_split_list_with_the_file_name(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = Path(books.path) / "Zqlantern guide -- Qken Zqmoro, Qzeke Zqdovi.epub"
        bookfiles.make_epub(path, "Zqlantern guide", ["Zqmoro", "Qken", "Zqdovi", "Qzeke"])
        comic = import_file(db, path)
        assert book_names(comic) == ["Qken Zqmoro", "Qzeke Zqdovi"]
        db.rollback()


# --- the Dump's Author field ------------------------------------------------------------------------------------------

def _dump_book(db, libs, name: str, authors: list[str]):  # noqa: F811
    books = _books_lib(db, libs)
    path = libs / "Dump" / f"{name}.epub"
    bookfiles.make_epub(path, name, authors)
    comic = import_file(db, path)
    item = organizer.propose(db, comic)
    organizer.update_item(db, item, {"format": "book", "library_id": books.id})
    db.flush()
    return books, comic, item


def test_dump_author_field_takes_commas_and_shows_commas(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _b, comic, item = _dump_book(db, libs, "Zqfield book", ["Qanna Zqfield", "Qjan Zqfield"])
        db.commit()
        item_id = item.id
    r = client.patch(f"/api/dump/items/{item_id}", json={"author": "Zqtyped, Qola"}, headers=H)  # one person
    assert r.status_code in (200, 202), r.text
    assert r.json()["author"] == "Qola Zqtyped"
    assert r.json()["file_authors"] == "Qanna Zqfield, Qjan Zqfield"  # the file's own, ", " between people
    r = client.patch(f"/api/dump/items/{item_id}", json={"author": "Qola Zqtyped, Qpiotr Zqtyped"}, headers=H)
    assert r.json()["author"] == "Qola Zqtyped, Qpiotr Zqtyped"
    r = client.patch(f"/api/dump/items/{item_id}", json={"author": "Qola Zqtyped; Qpiotr Zqtyped"}, headers=H)
    assert r.json()["author"] == "Qola Zqtyped, Qpiotr Zqtyped"
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        organizer.apply_item(db, item)
        db.commit()
        comic = db.get(Comic, item.comic_id)
        assert json.loads(comic.creators_json)["author"] == ["Qola Zqtyped", "Qpiotr Zqtyped"]


# --- the one-time pass ------------------------------------------------------------------------------------------------

def _row(db, lib, name: str, authors: list[str], **kw) -> Comic:
    comic = Comic(path=str(Path(lib.path) / f"{name}.epub"), library_id=lib.id, file_name=f"{name}.epub",
                  file_ext=".epub", format="book", title=name, series_name=name,
                  creators_json=json.dumps({"author": authors}), **kw)
    db.add(comic)
    db.flush()
    book_authors.link(db, comic)
    return comic


def test_the_pass_puts_stored_authors_in_order_keeps_locks_and_is_idempotent(libs, monkeypatch):  # noqa: F811
    refreshed: list[int] = []
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: refreshed.extend(ids or []))
    with session_scope() as db:
        books = _books_lib(db, libs)
        split = _row(db, books, "Zqlantern -- Qken Zqmoro, Qzeke Zqdovi", ["Zqmoro", "Qken", "Zqdovi", "Qzeke"])
        joined = _row(db, books, "Zqjoined", ["Zqcarv, Qjuliet; Zqshima, Qrei"])
        years = _row(db, books, "Zqart -- Zqbers, Qzbysz, 1931-2007", ["Zqbers", "Qzbysz", "1931-2007"])
        locked = _row(db, books, "Zqlocked", ["Qtad Zqyoshi & Qjoe Zqcara"])
        lock(locked, "creators")
        fine = _row(db, books, "Zqfine", ["Qjan Zqfine"])
        dump = Comic(path=str(libs / "Dump" / "Zqdumpbook.epub"), library_id=_dump_lib(db).id,
                     file_name="Zqdumpbook -- Zqtann, Qchloe.epub", file_ext=".epub", format="book", title="Zqdumpbook",
                     series_name="Zqdumpbook", creators_json=json.dumps({"author": ["Zqtann, Qchloe"]}))
        db.add(dump)
        db.flush()
        item = OrganizeItem(comic_id=dump.id, library_id=books.id, series="Zqdumpbook", status="proposed",
                            author="Qa Zqone; Qb Zqtwo")
        db.add(item)
        # an AI note on a fragment of the split list: the fragment goes with it
        kenji = db.get(Author, book_authors.of_name(db, "Qken").id)
        kenji.bio, kenji.bio_source = "Zq note", "ai:zq"
        db.commit()
        ids = {"split": split.id, "joined": joined.id, "years": years.id, "locked": locked.id, "fine": fine.id,
               "dump": dump.id, "item": item.id}
        assert [r["comic_id"] for r in ban.review(db)] == [locked.id]

    with session_scope() as db:
        message = ban.run_pass(db, object(), {})
    assert message.startswith("Book authors: 3 library books and 1 Dump books put in order")
    assert "1 locked authors to review" in message
    assert refreshed == [ids["dump"]]
    with session_scope() as db:
        assert book_names(db.get(Comic, ids["split"])) == ["Qken Zqmoro", "Qzeke Zqdovi"]
        assert book_names(db.get(Comic, ids["joined"])) == ["Qjuliet Zqcarv", "Qrei Zqshima"]
        assert book_names(db.get(Comic, ids["years"])) == ["Qzbysz Zqbers"]
        assert book_names(db.get(Comic, ids["dump"])) == ["Qchloe Zqtann"]
        assert book_names(db.get(Comic, ids["locked"])) == ["Qtad Zqyoshi & Qjoe Zqcara"]  # the manual lock
        assert db.get(OrganizeItem, ids["item"]).author == "Qa Zqone, Qb Zqtwo"
        linked = [db.get(Author, r.author_id).name for r in db.scalars(
            select(BookAuthor).where(BookAuthor.comic_id == ids["split"]).order_by(BookAuthor.position))]
        assert linked == ["Qken Zqmoro", "Qzeke Zqdovi"]
        for fragment in ("Qken", "Zqmoro", "1931-2007", "Zqbers"):  # stray authors are gone, the AI note too
            assert book_authors.of_name(db, fragment) is None, fragment
        assert ban.PASS_KEY in settings_store.get_setting(db, "_startup_passes_done")
        # idempotent: nothing left but the manual lock
        assert [c for c in ban.candidate_ids(db) if ban.target(db, db.get(Comic, c))] == [ids["locked"]]
    with session_scope() as db:
        again = ban.run_pass(db, object(), {})
    assert again.startswith("Book authors: 0 library books and 0 Dump books put in order, 0 authors merged, "
                            "0 stray names removed, 1 locked authors")
    # an "Apply" on the locked row keeps the lock
    client = _admin()
    assert [r["proposed"] for r in client.get("/api/admin/book-authors", headers=H).json()["locked"]] == \
        [["Qtad Zqyoshi", "Qjoe Zqcara"]]
    r = client.post(f"/api/admin/book-authors/{ids['locked']}/apply", headers=H)
    assert r.status_code == 200, r.text
    with session_scope() as db:
        comic = db.get(Comic, ids["locked"])
        assert book_names(comic) == ["Qtad Zqyoshi", "Qjoe Zqcara"]
        assert "creators" in json.loads(comic.locked_fields_json)
    assert client.get("/api/admin/book-authors", headers=H).json()["locked"] == []


def test_an_author_that_reads_as_another_is_merged_with_undo(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids=None: None)
    with session_scope() as db:
        books = _books_lib(db, libs)
        _row(db, books, "Zqmerge one", ["Qandrew Zqkemp"])
        titled = _row(db, books, "Zqmerge two", ["dr Qandrew Zqkemp"])
        old = book_authors.of_name(db, "dr Qandrew Zqkemp")
        new = book_authors.of_name(db, "Qandrew Zqkemp")
        assert old.id != new.id
        old.bio, old.bio_source = "Zq note", "ai:zq"
        db.commit()
        old_id, new_id, titled_id = old.id, new.id, titled.id
    with session_scope() as db:
        out = ban.fix_all(db, None, {})
        assert out["merged"] == 1
        assert db.get(Author, old_id) is None
        target = db.get(Author, new_id)
        assert target.name == "Qandrew Zqkemp" and target.bio == "Zq note"
        row = db.scalar(select(AuthorMerge).where(AuthorMerge.source_id == old_id))
        assert row is not None and row.target_id == new_id
        assert db.scalar(select(AuthorAlias.author_id).where(AuthorAlias.spelling == "dr Qandrew Zqkemp")) == new_id
        db.commit()
    with session_scope() as db:  # an Undo brings the old entry back
        restored = book_authors.undo_merge(db, db.scalar(select(AuthorMerge).where(AuthorMerge.source_id == old_id)))
        db.commit()
        assert db.get(Author, restored.id) is not None
        assert book_names(db.get(Comic, titled_id)) == ["Qandrew Zqkemp"]


def test_the_pass_is_queued_once_and_replaces_the_old_start_pass(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [k for k in done if k != ban.PASS_KEY])
        for job in db.scalars(select(Job).where(Job.type == ban.PASS_JOB)):
            db.delete(job)
    main._book_authors_once()
    main._book_authors_once()
    with session_scope() as db:
        assert len(list(db.scalars(select(Job).where(Job.type == ban.PASS_JOB, Job.status == "queued")))) == 1
        for job in db.scalars(select(Job).where(Job.type == ban.PASS_JOB)):
            db.delete(job)
    assert ban.PASS_JOB in jobs.AUTO_RESUME
    assert '("book_author_people"' not in Path(main.__file__).read_text()


# --- 0.90 fixes -------------------------------------------------------------------------------------------

def test_dotted_initials_are_given_names_not_an_acronym():
    assert people(["Zqtollard, J.R.R."]) == ["J.R.R. Zqtollard"]
    assert people(["Zqrawley, J.K."]) == ["J.K. Zqrawley"]
    assert people(["Zqtollard, J.R.R.; Zqlowry, C.S."]) == ["J.R.R. Zqtollard", "C.S. Zqlowry"]
    assert people(["Zqtollard, J. R. R."]) == ["J. R. R. Zqtollard"]
    assert people(["ZQAJALT"]) == ["ZQAJALT"]  # an acronym stays one


def test_a_translator_after_a_comma_goes_alone():
    assert people(["Qolena Zqtoman, Qjessamy Zqcrane (Translator)"]) == ["Qolena Zqtoman"]
    assert people(["Qjan Zqnowak, tłum. Qanna Zqkowal"]) == ["Qjan Zqnowak"]
    assert people(["Zqnowak, Qjan, Qanna Zqkowal (Translator)"]) == ["Qjan Zqnowak"]
    assert people(["Zqcarver, Qjuliet Summers (tran_)"]) == []  # the whole pair is the translator
    assert people(["Qjan Zqnowak tłum."]) == []  # as "(tłum.)": a translator


def test_titles_others_and_editor_words_go():
    assert people(["prof. dr hab. Qjan Zqnowak"]) == ["Qjan Zqnowak"]
    assert people(["dr hab. Qjan Zqnowak"]) == ["Qjan Zqnowak"]
    for raw in ("Qjan Zqnowak et al", "Qjan Zqnowak et al.", "Qjan Zqnowak, et al.", "Qjan Zqnowak i inni",
                "Qjan Zqnowak i in.", "red. Qjan Zqnowak", "Qjan Zqnowak red."):
        assert people([raw]) == ["Qjan Zqnowak"], raw


def test_a_suffix_stays_after_the_family_name():
    assert people(["Zqknoll, Qmartin Ambrose, Jr."]) == ["Qmartin Ambrose Zqknoll Jr."]
    assert people(["Qmartin Ambrose Zqknoll, Jr."]) == ["Qmartin Ambrose Zqknoll Jr."]


def _people_corpus() -> list[tuple[list, dict]]:
    """Every literal ``people(...)`` call of this file (the rule's examples)."""
    import ast

    calls = []
    for node in ast.walk(ast.parse(Path(__file__).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "people" and node.args:
            try:
                calls.append((ast.literal_eval(node.args[0]),
                              {k.arg: ast.literal_eval(k.value) for k in node.keywords}))
            except ValueError:
                continue
    return calls


def test_people_is_idempotent_over_the_examples():
    corpus = _people_corpus()
    assert len(corpus) >= 50
    for names, kw in corpus:
        once = people(names, **kw)
        assert people(once, **kw) == once, names
