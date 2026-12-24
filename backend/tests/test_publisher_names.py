"""Book publisher
names cleaned on input (``publishers.clean_name``, ``canonical(book=True)``) and the one-time pass with its review list
(services/publisher_names.py). Every publisher, street, phone and address below is made up in the shapes the real ones
have; "zq" keeps them apart from the other tests' names in the shared test database."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Publisher, PublisherFix, Series
from app.services import data_lists, organizer, publisher_names
from app.services.library import assign_series, get_or_create_publisher
from app.services.publishers import calm, canonical, clean_name, shouty
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

CONTACT = "ZQPUBCO S.A., ul. Zqowa 1c, 00-100 ZQMIASTO, tel.: 00 123 45 67, 00 765 43 21, e-mail: zq@zqpubco.pl"
CONTACT2 = "ZQPUBCO S.A. ul. Zqowa 1c, 00-100 ZQMIASTO tel. 00 123 45 67, 00 765 43 21 e-mail: zq@zqpubco.pl"
ONLY_CONTACT = '"tel.: 00 123 45 67, 00 765 43 21, e-mail: zq@zqpubco.pl"'


# --- cleaning on input ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    # capitals that lost a legal form or contact data calm
    ("ZQPUBCO SA", "Zqpubco"),
    ("ZQPUBCO S.A.", "Zqpubco"),
    ("ZQPUBCO S.A", "Zqpubco"),
    ("Zqpubco S.A.", "Zqpubco"),
    ("Zqpubco SA", "Zqpubco"),
    (CONTACT, "Zqpubco"),
    (CONTACT2, "Zqpubco"),
    (f'"{CONTACT}"', "Zqpubco"),
    ("ZQPWN SA", "Zqpwn"),
    ("PWN SA", "PWN"),  # a word of three letters is no shouting
    ("ZQ BOOKS LTD", "ZQ Books"),
    # came clean: stays as written (an acronym, a name in capitals with nothing taken off)
    ("ZQAJALT", "ZQAJALT"),
    ("ZQPUBCO", "ZQPUBCO"),
    ('"ZQZNAK"', "ZQZNAK"),
    ("Wydawnictwo ZQNASZA KSIĘGARNIA sp. z o.o.", "Wydawnictwo ZQNASZA KSIĘGARNIA"),  # not all capitals: the pass's
    (ONLY_CONTACT, ""),
    ("www.zqpubco.pl", ""),
    ("Wydawnictwo Internetowe Zq-bookowo]", "Wydawnictwo Internetowe Zq-bookowo"),
    ("Zqdorling Publishing, Incorporated", "Zqdorling Publishing"),
    ("Zqreaktion Books, Limited", "Zqreaktion Books"),
    ("Zqscribe Publications Pty Ltd", "Zqscribe Publications"),
    ("Zqnippan IPS Co , Ltd.", "Zqnippan IPS"),
    ("Zqalbatros Sp. z o.o.", "Zqalbatros"),
    ("Zqszkolne PWN sp. z o.o.", "Zqszkolne PWN"),
    ("Zqbuch GmbH", "Zqbuch"),
    ("Zqspolka s.c.", "Zqspolka"),
    ("Zqankele Publishing,LLC", "Zqankele Publishing"),
    ("  Zqmany   spaces  ", "Zqmany spaces"),
    # kept: an imprint in brackets, a name that only looks like a form, "& Co.", a phone-less "Tel", "Wydawnictwo"
    ("Zqpubco (Zqsensus)", "Zqpubco (Zqsensus)"),
    ("Zqsmith & Co.", "Zqsmith & Co."),
    ("Tel Zqaviv University Press", "Tel Zqaviv University Press"),
    ("Zqmensa", "Zqmensa"),
    ("Zqsource Inc. (Tier 3)", "Zqsource Inc. (Tier 3)"),
    ("Wydawnictwo Zqnasza", "Wydawnictwo Zqnasza"),
    ("Inc.", "Inc."),
    # a copyright notice in the publisher field
    ("Copyright © Zqexample Press 2010", "Zqexample Press"),
    ("(c) 2015 by Zqexample Press", "Zqexample Press"),
    ("© 2001, 2003 Zqexample Press Ltd.", "Zqexample Press"),
    ("Copyright Zqclearance Center", "Copyright Zqclearance Center"),
    ("© 2010", "© 2010"),
])
def test_clean_name(raw, clean):
    assert clean_name(raw) == clean


def test_shouty_and_calm():
    assert shouty("ZQPUBCO") and shouty("Wydawnictwo ZQNASZA KSIĘGARNIA")
    assert not shouty("W.A.B.") and not shouty("Wydawnictwo MAG") and not shouty("SuperNOWA")
    assert calm("Dom Wydawniczy ZQREBIS") == "Dom Wydawniczy Zqrebis"
    assert calm("ZQNASZA KSIĘGARNIA") == "Zqnasza Księgarnia"


def test_canonical_book_cleans_and_takes_the_library_spelling(libs):  # noqa: F811
    with session_scope() as db:
        assert canonical(db, CONTACT, book=True) == "Zqpubco"  # nothing known yet: only cleaned (and calmed)
        assert canonical(db, ONLY_CONTACT, book=True) is None
        assert canonical(db, CONTACT) == CONTACT  # comics: as before (ComicVine names, folders)
        get_or_create_publisher(db, "Zqcanon")
        db.flush()
        assert canonical(db, "ZQCANON S.A.", book=True) == "Zqcanon"  # a clean book publisher of that key
        settings_store.set_setting(db, publisher_names.BOOK_ALIASES, {"wydawnictwozqcanon": "Zqcanon"})
        assert canonical(db, "Wydawnictwo Zqcanon Sp. z o.o.", book=True) == "Zqcanon"  # an approved merge
        settings_store.set_setting(db, publisher_names.BOOK_ALIASES, {})
        db.rollback()


def test_scan_and_assign_clean_a_book_publisher_but_not_a_locked_one(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        free = Comic(path=str(Path(books.path) / "zqfree.epub"), library_id=books.id, file_name="zqfree.epub",
                     file_ext=".epub", format="book", title="Zqfree", series_name="Zqfree", publisher_name=CONTACT2)
        owned = Comic(path=str(Path(books.path) / "zqowned.epub"), library_id=books.id, file_name="zqowned.epub",
                      file_ext=".epub", format="book", title="Zqowned", series_name="Zqowned",
                      publisher_name="Zqowned Ltd", locked_fields_json=json.dumps(["publisher_name"]))
        db.add_all([free, owned])
        db.flush()
        assign_series(db, free, books)
        assign_series(db, owned, books)
        assert free.publisher_name == "Zqpubco"
        assert owned.publisher_name == "Zqowned Ltd"  # the manual (or an applied proposal's) value: kept
        db.rollback()


# --- the pass ------------------------------------------------------------------------------------------------------

@pytest.fixture
def made(libs):  # noqa: F811
    """Comics and proposals the test adds; removed afterwards (the database is shared by all tests)."""
    ids: list[int] = []
    yield ids
    with session_scope() as db:
        for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(ids))):
            db.delete(item)
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids))):
            db.delete(comic)
        db.flush()
        for series in db.scalars(select(Series).where(Series.name.like("Zq%"))):
            if db.scalar(select(Comic.id).where(Comic.series_id == series.id).limit(1)) is None:
                db.delete(series)
        for pub in db.scalars(select(Publisher).where(Publisher.name.ilike("%zq%"))):
            db.delete(pub)
        for fix in db.scalars(select(PublisherFix)):
            db.delete(fix)
        settings_store.set_setting(db, publisher_names.BOOK_ALIASES, {})
        settings_store.set_setting(db, publisher_names.DECLINED, [])


def _dump_lib(db) -> Library:
    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


def _book(db, made, publisher, *, n=[0], locked=False, title=None):  # noqa: B006 (a counter for unique names)
    books = db.scalar(select(Library).where(Library.kind == "book"))
    n[0] += 1
    name = f"zqpub-book-{n[0]}.epub"
    comic = Comic(path=str(Path(books.path) / name), library_id=books.id, file_name=name, file_ext=".epub",
                  format="book", title=title or f"Zqbook {n[0]}", series_name=title or f"Zqbook {n[0]}",
                  publisher_name=publisher, locked_fields_json=json.dumps(["publisher_name"] if locked else []))
    db.add(comic)
    db.flush()
    # assign_series would clean the name already (the input rule); the pass is for names stored before it
    series = Series(library_id=books.id, name=comic.series_name, key=f"zq{comic.id}")
    db.add(series)
    db.flush()
    comic.series_id = series.id
    made.append(comic.id)
    return comic.id


def _dump_book(db, made, publisher, *, item_publisher=None, edited=False, n=[0]):  # noqa: B006
    dump, books = _dump_lib(db), db.scalar(select(Library).where(Library.kind == "book"))
    n[0] += 1
    name = f"zqpub-dump-{n[0]}.epub"
    comic = Comic(path=str(Path(dump.path) / name), library_id=dump.id, file_name=name, file_ext=".epub",
                  format="book", title=f"Zqdump {n[0]}", series_name=f"Zqdump {n[0]}", publisher_name=publisher)
    db.add(comic)
    db.flush()
    item = OrganizeItem(comic_id=comic.id, library_id=books.id, series=comic.series_name, title=comic.title,
                        format="book", status="proposed",
                        publisher=publisher if item_publisher is None else item_publisher,
                        edited_json=json.dumps(["publisher"] if edited else []))
    db.add(item)
    db.flush()
    made.append(comic.id)
    return comic.id, item.id


def _mine(groups_or_rows, prefix="zq"):
    return [g for g in groups_or_rows if any(prefix in (v["name"] or "").lower() for v in g["variants"])]


def test_pass_publisher_family_contact_only_lock_imprint_and_idempotent(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        family = ["ZQPUBCO SA"] * 4 + ["Zqpubco"] * 2 + ["ZQPUBCO S.A.", "ZQPUBCO S.A", "Zqpubco S.A.",
                                                             "Zqpubco SA", CONTACT, CONTACT2, f'"{CONTACT}"']
        ids = [_book(db, made, name) for name in family]
        dump_id, item_id = _dump_book(db, made, CONTACT)
        only = _book(db, made, ONLY_CONTACT)
        locked = _book(db, made, "ZQPUBCO SA", locked=True)
        imprint = _book(db, made, "Zqpubco (Zqsensus)")
        edited_comic, edited_item = _dump_book(db, made, "Zqpubco", item_publisher="ZQPUBCO SA (typed)", edited=True)
        # a book series pointing at a variant publisher row
        variant_pub = get_or_create_publisher(db, "ZQPUBCO SA")
        db.get(Series, db.get(Comic, ids[0]).series_id).publisher_id = variant_pub.id
        db.commit()

        plan = publisher_names.plan(db)
        auto = {g["name"]: g for g in _mine(plan["auto"])}
        assert set(auto) >= {"Zqpubco"}
        assert auto["Zqpubco"]["changes"] == len(family) - 2 + 2  # all but the two "Zqpubco", plus the Dump pair
        assert [r for r in plan["locked"] if r["comic_id"] == locked][0]["proposed"] == "Zqpubco"

        out = publisher_names.fix_all(db, by="test")
        assert out["groups"] >= 2 and out["items"] >= 1
        db.expire_all()
        assert {db.get(Comic, cid).publisher_name for cid in ids} == {"Zqpubco"}
        assert db.get(Comic, dump_id).publisher_name == "Zqpubco"
        assert db.get(OrganizeItem, item_id).publisher == "Zqpubco"
        assert db.get(Comic, only).publisher_name is None  # only contact data: emptied
        assert db.get(Comic, locked).publisher_name == "ZQPUBCO SA"  # locked: only listed
        assert db.get(Comic, imprint).publisher_name == "Zqpubco (Zqsensus)"  # an imprint stays apart
        assert db.get(OrganizeItem, edited_item).publisher == "ZQPUBCO SA (typed)"  # the manual edit stays
        series = db.get(Series, db.get(Comic, ids[0]).series_id)
        assert db.get(Publisher, series.publisher_id).name == "Zqpubco"
        assert db.scalar(select(Publisher).where(Publisher.name == "ZQPUBCO SA")) is None  # the empty variant row
        # new books of that publisher come in with the library's spelling
        assert canonical(db, "ZQPUBCO S.A.", book=True) == "Zqpubco"
        dump_item = organizer.propose(db, db.get(Comic, dump_id))
        assert dump_item.publisher == "Zqpubco"

        again = publisher_names.fix_all(db, by="test")
        assert again == {"groups": 0, "comics": 0, "items": 0}  # idempotent
        assert not _mine(publisher_names.plan(db)["auto"])

        # the locked one is applied by hand: the lock stays, the name follows
        key = [r["key"] for r in publisher_names.plan(db)["locked"] if r["comic_id"] == locked][0]
        publisher_names.approve(db, key, by="admin")
        db.commit()
        comic = db.get(Comic, locked)
        assert comic.publisher_name == "Zqpubco" and "publisher_name" in json.loads(comic.locked_fields_json)


def test_prefix_merge_needs_a_click_and_picks_the_calm_name_then_undo(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        long = [_book(db, made, "Wydawnictwo ZQNASZA KSIĘGARNIA") for _ in range(5)]
        short = [_book(db, made, "Zqnasza Księgarnia") for _ in range(2)]
        db.commit()
        publisher_names.fix_all(db, by="test")  # "Wydawnictwo X" is never merged on its own
        db.expire_all()
        assert {db.get(Comic, c).publisher_name for c in long} == {"Wydawnictwo ZQNASZA KSIĘGARNIA"}
        merges = _mine(publisher_names.plan(db)["merges"])
        merge = [m for m in merges if m["name"] == "Zqnasza Księgarnia"]
        assert merge and merge[0]["rule"] == "prefix" and merge[0]["changes"] == 5
        out = publisher_names.approve(db, merge[0]["key"], by="admin")
        db.commit()
        assert {db.get(Comic, c).publisher_name for c in long + short} == {"Zqnasza Księgarnia"}
        assert canonical(db, "Wydawnictwo Zqnasza Księgarnia Sp. z o.o.", book=True) == "Zqnasza Księgarnia"
        assert not [m for m in _mine(publisher_names.plan(db)["merges"]) if m["name"] == "Zqnasza Księgarnia"]

        publisher_names.undo(db, out["fix_id"], by="admin")
        db.commit()
        db.expire_all()
        assert {db.get(Comic, c).publisher_name for c in long} == {"Wydawnictwo ZQNASZA KSIĘGARNIA"}
        assert all("publisher_name" in json.loads(db.get(Comic, c).locked_fields_json) for c in long)
        assert {db.get(Comic, c).publisher_name for c in short} == {"Zqnasza Księgarnia"}
        assert canonical(db, "Wydawnictwo Zqnasza Księgarnia", book=True) == "Wydawnictwo Zqnasza Księgarnia"
        assert not [m for m in _mine(publisher_names.plan(db)["merges"]) if m["name"] == "Zqnasza Księgarnia"]
        with pytest.raises(ValueError):
            publisher_names.undo(db, out["fix_id"])


def test_same_name_group_display_and_undo_keeps_it_out_of_the_pass(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        caps = [_book(db, made, "Dom Wydawniczy ZQREBIS") for _ in range(3)]
        calm_ = _book(db, made, "Dom Wydawniczy Zqrebis")
        single = _book(db, made, "ZQMUZA SA")
        lone = _book(db, made, "ZQ-CLIO")  # written one way, already clean: stays as it is
        db.commit()
        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert {db.get(Comic, c).publisher_name for c in caps + [calm_]} == {"Dom Wydawniczy Zqrebis"}
        assert db.get(Comic, single).publisher_name == "Zqmuza"
        assert db.get(Comic, lone).publisher_name == "ZQ-CLIO"
        fix = db.scalar(select(PublisherFix).where(PublisherFix.name == "Dom Wydawniczy Zqrebis"))
        publisher_names.undo(db, fix.id)
        db.commit()
        assert {db.get(Comic, c).publisher_name for c in caps} == {"Dom Wydawniczy ZQREBIS"}
        assert publisher_names.fix_all(db, by="test")["groups"] == 0  # undone: never applied again
        assert not [r for r in publisher_names.plan(db)["locked"] if r["comic_id"] in caps]


def test_fuzzy_pair_only_listed_and_suffix_merge_listed(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        qua = [_book(db, made, "Zqsine Qua Non") for _ in range(3)]
        que = _book(db, made, "Zqsine Que Non")
        media, _media2 = _book(db, made, "Zqinsignis Media"), _book(db, made, "Zqinsignis Media")
        bare = _book(db, made, "Zqinsignis")  # the less used name joins the more used one
        db.commit()
        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert db.get(Comic, que).publisher_name == "Zqsine Que Non"  # never merged on spelling alone
        assert db.get(Comic, media).publisher_name == "Zqinsignis Media"
        plan = publisher_names.plan(db)
        similar = [g for g in _mine(plan["similar"]) if g["name"] == "Zqsine Qua Non"]
        assert similar and similar[0]["changes"] == 1
        suffix = [g for g in _mine(plan["merges"]) if {v["name"] for v in g["variants"]} == {"Zqinsignis Media",
                                                                                             "Zqinsignis"}]
        assert suffix and suffix[0]["rule"] == "suffix"
        # hiding removes the proposal for good
        publisher_names.dismiss(db, similar[0]["key"])
        db.commit()
        assert not [g for g in _mine(publisher_names.plan(db)["similar"]) if g["name"] == "Zqsine Qua Non"]
        publisher_names.approve(db, suffix[0]["key"], by="admin")
        db.commit()
        assert {db.get(Comic, c).publisher_name for c in (media, bare)} == {"Zqinsignis Media"}
        assert {db.get(Comic, c).publisher_name for c in qua} == {"Zqsine Qua Non"}
        with pytest.raises(ValueError):
            publisher_names.approve(db, similar[0]["key"])  # gone: 409


@pytest.mark.parametrize("a, b, same", [
    ("Wydawnictwo Zqrunabook", "Agencja Wydawnicza ZQRUNABOOK", True),  # one name, other company words
    ("Zqgamehouse", "Zqgamehouse Wydawnictwo", True),
    ("Zqsine Qua Non", "Zqsine Que Non", True),  # a letter
    ("Zqsecuritmu", "Zqsecuritum", True),  # two letters swapped
    ("Wydawnictwo Zqalfa", "Wydawnictwo Zqalga Nova", False),  # only the company word in common
    ("Wydawnictwo Zqkora", "Wydawnictwo Zqkura", True),
    ("Zqstudio 84", "Zqstudio 85", False),  # a digit is no typing error
    ("Zqoak Press", "Zqoar Press", False),  # short names have too many neighbours
    ("Northern Zqlights Books", "Southern Zqlights Books", False),
])
def test_similar_compares_the_own_word_of_the_names(a, b, same):
    groups = {publisher_names.key_of(n): publisher_names.Group(
        {publisher_names.key_of(n)}, [publisher_names.Row("comic", i, i, n, False, n)]) for i, n in enumerate((a, b))}
    assert len(groups) == 2
    assert bool(publisher_names._similar_keys(groups)) is same


def test_two_publishers_of_the_shared_list_are_never_one():
    # "Znak" and "Znak Emotikon" are two entries; two names of one entry are the list's business, not a typing error
    for a, b in (("Znak", "Znak Koncept"), ("Czarne", "Czarna")):
        assert publisher_names._two_publishers(
            *(publisher_names.Group({n}, [publisher_names.Row("comic", 1, 1, n, False, n)]) for n in (a, b))) \
            is (a == "Znak")
    names = [e.name for e in data_lists.shipped("publisher_aliases")]
    groups = {publisher_names.key_of(n): publisher_names.Group(
        {publisher_names.key_of(n)}, [publisher_names.Row("comic", i, i, n, False, n)]) for i, n in enumerate(names)}
    assert all(publisher_names._two_publishers(groups[a], groups[b])
               for a, b in publisher_names._similar_keys(groups))


def test_a_merge_takes_the_shared_lists_name(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        for _ in range(3):
            _book(db, made, "Literackie")  # more books than the full name
        _book(db, made, "Wydawnictwo Literackie")
        db.commit()
        merges = [m for m in publisher_names.plan(db)["merges"] if "Literackie" in {v["name"] for v in m["variants"]}]
        assert [m["name"] for m in merges] == ["Wydawnictwo Literackie"]


def test_comics_untouched_by_the_pass(made, libs):  # noqa: F811
    with session_scope() as db:
        comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        comic = Comic(path=str(Path(comics.path) / "zqcomic.cbz"), library_id=comics.id, file_name="zqcomic.cbz",
                      file_ext=".cbz", format="issue", series_name="Zqcomic", publisher_name="ZQCOMICS Inc.")
        db.add(comic)
        db.flush()
        made.append(comic.id)
        db.commit()
        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert db.get(Comic, comic.id).publisher_name == "ZQCOMICS Inc."


def test_admin_endpoints_and_job(made, libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.models import Job

    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: False)  # jobs other tests left in the lane
    with session_scope() as db:
        _books_lib(db, libs)
        a = _book(db, made, "Wydawnictwo Zqotwarte")
        b = _book(db, made, "Zqotwarte")
        c = _book(db, made, "ZQOTWARTE S.A.")
        db.commit()
    with _admin() as client:
        r = client.post("/api/admin/publisher-names/run", headers=H)
        assert r.status_code == 200
        job_id = r.json()["job_id"]
        assert client.post("/api/admin/publisher-names/run", headers=H).json() == {"job_id": job_id, "already": True}
    jobs._run(job_id)  # what the worker does, synchronously
    with session_scope() as db:
        job = db.get(Job, job_id)
        assert job.status == "done", job.message
        assert job.message.startswith("Publisher names: ")
        assert db.get(Comic, c).publisher_name == "Zqotwarte"
        assert publisher_names.PASS_KEY in settings_store.get_setting(db, "_startup_passes_done")
    with _admin() as client:
        plan = client.get("/api/admin/publisher-names").json()
        merge = [m for m in plan["merges"] if m["name"] in ("Zqotwarte", "Wydawnictwo Zqotwarte")]
        assert merge and merge[0]["rule"] == "prefix"
        r = client.post("/api/admin/publisher-names/apply", json={"key": merge[0]["key"]}, headers=H)
        assert r.status_code == 200, r.text
        assert client.post("/api/admin/publisher-names/apply", json={"key": merge[0]["key"]},
                           headers=H).status_code == 409
        fixes = client.get("/api/admin/publisher-names").json()["fixes"]
        assert client.post(f"/api/admin/publisher-names/{fixes[0]['id']}/undo", headers=H).status_code == 200
    with session_scope() as db:
        assert db.get(Comic, a).publisher_name == "Wydawnictwo Zqotwarte"
        assert db.get(Comic, b).publisher_name == "Zqotwarte"


# --- 0.90 fixes -------------------------------------------------------------------------------------------

def _comic_series(db, made, publisher: Publisher, name: str) -> Series:
    comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
    series = Series(library_id=comics.id, name=name, key=name.lower().replace(" ", ""), publisher_id=publisher.id)
    db.add(series)
    db.flush()
    comic = Comic(path=str(Path(comics.path) / f"{name}.cbz"), library_id=comics.id, file_name=f"{name}.cbz",
                  file_ext=".cbz", format="issue", series_name=name, series_id=series.id)
    db.add(comic)
    db.flush()
    made.append(comic.id)
    return series


def test_a_publisher_row_the_comics_or_comicvine_use_is_never_renamed(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        shared = get_or_create_publisher(db, "ZQSHAREDPUB")
        comics_series = _comic_series(db, made, shared, "Zqshared Comic")
        cv = Publisher(name="ZQCVPUB", cv_id=990001)
        db.add(cv)
        db.flush()
        books = [_book(db, made, "Zqsharedpub"), _book(db, made, "Zqsharedpub"), _book(db, made, "ZQSHAREDPUB SA")]
        cv_books = [_book(db, made, "Zqcvpub"), _book(db, made, "ZQCVPUB S.A.")]
        for cid in books:
            db.get(Series, db.get(Comic, cid).series_id).publisher_id = shared.id
        for cid in cv_books:
            db.get(Series, db.get(Comic, cid).series_id).publisher_id = cv.id
        db.commit()
        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert db.get(Publisher, shared.id).name == "ZQSHAREDPUB"  # the comics' folder stays
        assert db.get(Series, comics_series.id).publisher_id == shared.id
        assert db.get(Publisher, cv.id).name == "ZQCVPUB"
        assert {db.get(Comic, c).publisher_name for c in books} == {"Zqsharedpub"}
        for cid in books:
            pub = db.get(Publisher, db.get(Series, db.get(Comic, cid).series_id).publisher_id)
            assert pub.name == "Zqsharedpub" and pub.id != shared.id  # the books' own row
        for cid in cv_books:
            assert db.get(Series, db.get(Comic, cid).series_id).publisher_id != cv.id
        # the comics still go to their folder
        from app.services import reorganize

        moves = [i for i in reorganize.plan(db, comics_series.library_id) if "Zqshared Comic" in i["from"]]
        assert moves and all(i["to"].startswith("ZQSHAREDPUB/") for i in moves)
        # undo: the book series get exactly the old spelling back (the shared row)
        fix = db.scalar(select(PublisherFix).where(PublisherFix.name == "Zqsharedpub"))
        publisher_names.undo(db, fix.id)
        db.commit()
        for cid in books:
            assert db.get(Series, db.get(Comic, cid).series_id).publisher_id == shared.id


def test_the_library_spelling_wins_whenever_the_key_matches(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        known = get_or_create_publisher(db, "ZqKnown Press")
        _comic_series(db, made, known, "Zqknown Comic")
        ids = [_book(db, made, "Zqknown Press") for _ in range(3)]
        db.commit()
        group = publisher_names.groups(db)[publisher_names.key_of("Zqknown Press")]
        assert group.known == "ZqKnown Press" and group.display == "ZqKnown Press"
        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert {db.get(Comic, c).publisher_name for c in ids} == {"ZqKnown Press"}
        assert db.get(Publisher, known.id).name == "ZqKnown Press"


def test_undo_gives_a_book_series_its_old_publisher_spelling(made, libs):  # noqa: F811
    """A lookup by key found the group's row again ("ZQUNDOPUB" stayed "Zqundopub"); the undo now takes the exact old
    spelling (a row of its own when the pass removed it)."""
    with session_scope() as db:
        _books_lib(db, libs)
        calm_pub = get_or_create_publisher(db, "Zqundopub")
        loud = Publisher(name="ZQUNDOPUB")
        db.add(loud)
        db.flush()
        ids = [_book(db, made, "Zqundopub"), _book(db, made, "Zqundopub"), _book(db, made, "ZQUNDOPUB")]
        db.get(Series, db.get(Comic, ids[0]).series_id).publisher_id = calm_pub.id
        series_id = db.get(Comic, ids[2]).series_id
        db.get(Series, series_id).publisher_id = loud.id
        db.commit()
        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert db.get(Series, series_id).publisher_id == calm_pub.id
        assert db.scalar(select(Publisher).where(Publisher.name == "ZQUNDOPUB")) is None  # the empty variant row
        fix = db.scalar(select(PublisherFix).where(PublisherFix.name == "Zqundopub"))
        publisher_names.undo(db, fix.id)
        db.commit()
        db.expire_all()
        assert db.get(Publisher, db.get(Series, series_id).publisher_id).name == "ZQUNDOPUB"
        assert db.get(Comic, ids[2]).publisher_name == "ZQUNDOPUB"


def test_the_pass_steps_aside_between_two_names(libs, made, monkeypatch):  # noqa: F811
    """It held the main lane for its whole run: every name reads the publishers of the library again."""
    from app import jobs
    from app.models import Job

    with session_scope() as db:
        _books_lib(db, libs)
        ids = [_book(db, made, name) for name in ("Zqasidea", "ZQASIDEA SA", "Zqasideb", "ZQASIDEB SA")]
        kept = settings_store.get_setting(db, "_startup_passes_done")
    applied: list[str] = []
    apply = publisher_names.apply_group
    monkeypatch.setattr(publisher_names, "apply_group", lambda db, group, **kw: applied.append(kw["key"])
                        or apply(db, group, **kw))
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda _ctx: len(applied) == 1)
    job_id = jobs.enqueue(publisher_names.PASS_JOB, {}, dedupe=False)
    try:
        jobs._run(job_id)
        with session_scope() as db:
            job = db.get(Job, job_id)
            assert (job.status, len(applied)) == ("queued", 1), job.message
        applied.append("the urgent job")
        jobs._run(job_id)
        with session_scope() as db:
            job = db.get(Job, job_id)
            assert job.status == "done" and int(job.message.split()[2]) == len(applied) - 1, job.message
            assert [db.get(Comic, i).publisher_name for i in ids] == ["Zqasidea"] * 2 + ["Zqasideb"] * 2
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "_startup_passes_done", kept)
