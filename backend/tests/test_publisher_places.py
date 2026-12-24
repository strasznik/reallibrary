"""The place of publication and a second publisher out of book publisher names
(services/publisher_places.py, part of ``publishers.clean_name``; the publisher names pass with its
marker; unclear names listed in Admin -> Tools -> Publisher names)."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs, main, settings_store
from app.db import session_scope
from app.models import Comic, Job, Library, OrganizeItem, Publisher, PublisherFix, Series
from app.services import publisher_names
from app.services.books import _annas_archive, parse_book_filename
from app.services.library import get_or_create_publisher
from app.services.publisher_places import all_places, review, tidy
from app.services.publishers import canonical, clean_name
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

PRESTEL = "Munich ; New York Prestel"
CONSTABLE = "London. Constable, imprint of Little, Brown Book Group"
AVALON = "Avalon Publishing; Moon Travel"
JAPANESE = "ゼットキュー出版 ; ゼットキュー社 (発売)"
PLACE_ONLY = "Princeton"
SERIES = "Routledge advances in ethnography, Abingdon, New"
STAY = ("Tokyopop", "London Lamp Studios")
# Publisher rows the pass may create (removed after each test: the database is shared by all tests)
CREATED = ("Prestel", "Constable", "Avalon Publishing", "ゼットキュー出版", "Routledge", PLACE_ONLY, SERIES,
           PRESTEL, CONSTABLE, AVALON, JAPANESE, "Zqtyped University Press", *STAY)


# --- the rule (every input of a book's publisher) ------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    # catalogue shapes
    (PRESTEL, "Prestel"),
    (CONSTABLE, "Constable"),
    (AVALON, "Avalon Publishing"),
    (JAPANESE, "ゼットキュー出版"),
    # unclear: never guessed, only listed
    (PLACE_ONLY, PLACE_ONLY),
    (SERIES, SERIES),
    # a place word that is part of the publisher's own name
    ("Tokyopop", "Tokyopop"),
    ("London Lamp Studios", "London Lamp Studios"),
    ("Cambridge University Press", "Cambridge University Press"),
    ("New York Review Books", "New York Review Books"),
    ("Tel Aviv University Press", "Tel Aviv University Press"),
    ("東京創元社", "東京創元社"),
    # catalogue forms
    ("Munich ; New York : Prestel", "Prestel"),
    ("Oxford ; New York : Oxford University Press", "Oxford University Press"),
    ("London ; Oxford University Press", "Oxford University Press"),  # "Oxford" starts the name here
    ("Hoboken, NJ : Zqwiley", "Zqwiley"),
    ("Cambridge, Mass. : Zqmit Press", "Zqmit Press"),
    ("Cambridge, Mass. Zqmit Press", "Zqmit Press"),
    ("Warszawa : Wydawnictwo Naukowe Zqpwn", "Wydawnictwo Naukowe Zqpwn"),
    ("Kraków : Zqznak", "Zqznak"),
    ("Gliwice : ZQPUBCO S.A.", "Zqpubco"),
    ("[S.l.] : Zqpub", "Zqpub"),
    ("Berlin [u.a.] : Zqspringer", "Zqspringer"),
    ("東京 : 講談社", "講談社"),
    ("Zqphaidon Press, London", "Zqphaidon Press"),
    ("Zqwiley, Hoboken, N.J.", "Zqwiley"),
    ("Zqbloomsbury Publishing, London, UK", "Zqbloomsbury Publishing"),
    ("Wydawnictwo Zqczarne, Wołowiec", "Wydawnictwo Zqczarne"),
    # a second publisher, a role in brackets
    ("ゼットキュー社 (発売) ; ゼットキュー出版", "ゼットキュー出版"),
    ("Zqfirst (distributor) ; Zqsecond", "Zqsecond"),
    ("Zqwydawca ; Zqhurt (dystrybucja)", "Zqwydawca"),
    ("Zqpubco (Zqsensus)", "Zqpubco (Zqsensus)"),  # an imprint in brackets stays (0.79)
    # a place alone (also two) stays as it is
    ("Princeton ; Oxford", "Princeton ; Oxford"),
])
def test_clean_name_takes_off_places_and_a_second_publisher(raw, clean):
    assert clean_name(raw) == clean
    assert clean_name(clean) == clean  # idempotent


def test_tidy_never_leaves_only_a_place():
    for value in ("London", "London ; New York", "Hoboken, NJ", "Paris :", "Kraków; Warszawa"):
        assert tidy(value) == value
    assert all_places("Hoboken, NJ") and all_places("[S.l.]") and not all_places("London Lamp Studios")


def test_review_lists_unclear_names_with_an_obvious_proposal():
    assert review(PLACE_ONLY) == {"reason": "place", "proposal": None}
    assert review(SERIES) == {"reason": "places", "proposal": "Routledge"}
    assert review("Zqtaylor & Francis, Abingdon, New") == {"reason": "places", "proposal": "Zqtaylor & Francis"}
    assert review("Zqsomewhere : Zqpub") == {"reason": "place", "proposal": "Zqpub"}  # a place the list does not know
    assert review("London, Zqpub") == {"reason": "place", "proposal": "Zqpub"}  # a comma only: not clearly a place
    assert review("Zqcrown Publishing Group, The") is None  # an article at the end, no cut "The Hague"
    for name in ("Prestel", "Constable", "Tokyopop", "London Lamp Studios", "Zqpubco (Zqsensus)", "Avalon Publishing"):
        assert review(name) is None, name
    # a known publisher at the start of a name with cut places
    assert review("Zqspringer Zqreihe, Berlin, Frankfurt am", {"zqspringer": "Zqspringer"})["proposal"] == "Zqspringer"


def test_canonical_book_input_comes_in_clean(libs):  # noqa: F811
    with session_scope() as db:
        assert canonical(db, PRESTEL, book=True) == "Prestel"
        assert canonical(db, CONSTABLE, book=True) == "Constable"
        assert canonical(db, AVALON, book=True) == "Avalon Publishing"
        assert canonical(db, JAPANESE, book=True) == "ゼットキュー出版"
        assert canonical(db, PLACE_ONLY, book=True) == PLACE_ONLY
        assert canonical(db, SERIES, book=True) == SERIES
        assert canonical(db, PRESTEL) == PRESTEL  # comics keep the old behaviour


def test_annas_archive_name_keeps_the_catalogue_colon():
    """An Anna's Archive file name writes the catalogue's ":" as "_" ("Munich ; New York _ Prestel"): the reading
    keeps it as ":" (else the publisher reads "Munich ; New York Prestel"), and the rule keeps "Prestel"."""
    stem = ("Zqtitle now -- Zqauthor, Zqanna -- Munich, New York, Germany, 2015 -- Munich ; New York _ Prestel -- "
            "isbn13 9780000000040 -- 0123456789abcdef0123456789abcdef -- Anna’s Archive")
    assert _annas_archive(stem)["publisher"] == "Munich ; New York : Prestel"
    assert clean_name(parse_book_filename(stem)["publisher"]) == "Prestel"
    stem2 = ("Zqtitle -- Zqauthor -- London, 2020 -- London_ Constable, imprint of Little, Brown Book Group -- "
             "9780000000057 -- 0123456789abcdef0123456789abcdef -- Anna’s Archive")
    assert clean_name(parse_book_filename(stem2)["publisher"]) == "Constable"
    stem3 = "Zq -- Zqa -- 2001 -- Zqczerwonak _ -- 9780000000057 -- 0123456789abcdef0123456789abcdef -- Anna’s Archive"
    assert _annas_archive(stem3)["publisher"] == "Zqczerwonak"  # a ":" with nothing after it still goes


# --- the pass and the review list ----------------------------------------------------------------------------------

@pytest.fixture
def made(libs):  # noqa: F811
    ids: list[int] = []
    yield ids
    with session_scope() as db:
        for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id.in_(ids))):
            db.delete(item)
        series_ids = {c.series_id for c in db.scalars(select(Comic).where(Comic.id.in_(ids)))}
        for comic in db.scalars(select(Comic).where(Comic.id.in_(ids))):
            db.delete(comic)
        db.flush()
        for series in db.scalars(select(Series).where(Series.id.in_(series_ids))):
            db.delete(series)
        db.flush()
        for pub in db.scalars(select(Publisher).where(Publisher.name.in_(CREATED))):
            if db.scalar(select(Series.id).where(Series.publisher_id == pub.id).limit(1)) is None:
                db.delete(pub)
        for fix in db.scalars(select(PublisherFix)):
            db.delete(fix)
        settings_store.set_setting(db, publisher_names.BOOK_ALIASES, {})
        settings_store.set_setting(db, publisher_names.DECLINED, [])


def _book(db, made, publisher, *, n=[0], locked=False):  # noqa: B006 (a counter for unique names)
    books = db.scalar(select(Library).where(Library.kind == "book"))
    n[0] += 1
    name = f"zqplace-book-{n[0]}.epub"
    comic = Comic(path=str(Path(books.path) / name), library_id=books.id, file_name=name, file_ext=".epub",
                  format="book", title=f"Zqplace {n[0]}", series_name=f"Zqplace {n[0]}", publisher_name=publisher,
                  locked_fields_json=json.dumps(["publisher_name"] if locked else []))
    db.add(comic)
    db.flush()
    series = Series(library_id=books.id, name=comic.series_name, key=f"zqplace{comic.id}",
                    publisher_id=get_or_create_publisher(db, publisher).id)
    db.add(series)
    db.flush()
    comic.series_id = series.id
    made.append(comic.id)
    return comic.id


def _dump_book(db, made, publisher, *, n=[0]):  # noqa: B006
    dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
    books = db.scalar(select(Library).where(Library.kind == "book"))
    n[0] += 1
    name = f"zqplace-dump-{n[0]}.pdf"
    comic = Comic(path=str(Path(dump.path) / name), library_id=dump.id, file_name=name, file_ext=".pdf",
                  format="book", title=f"Zqplacedump {n[0]}", series_name=f"Zqplacedump {n[0]}",
                  publisher_name=publisher)
    db.add(comic)
    db.flush()
    item = OrganizeItem(comic_id=comic.id, library_id=books.id, series=comic.series_name, title=comic.title,
                        format="book", status="proposed", publisher=publisher, edited_json="[]")
    db.add(item)
    db.flush()
    made.append(comic.id)
    return comic.id, item.id


def _unclear(plan, names):
    return {u["name"]: u for u in plan["unclear"] if u["name"] in names}


def test_pass_cleans_the_typical_cases_lists_the_unclear_and_is_idempotent(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        prestel = _book(db, made, PRESTEL)
        dump_id, item_id = _dump_book(db, made, PRESTEL)
        constable = _book(db, made, CONSTABLE)
        avalon = _book(db, made, AVALON)
        avalon_clean = _book(db, made, "Avalon Publishing")
        japanese = _book(db, made, JAPANESE)
        place = _book(db, made, PLACE_ONLY)
        series = _book(db, made, SERIES)
        stay = [_book(db, made, name) for name in STAY]
        locked = _book(db, made, PRESTEL, locked=True)
        db.commit()

        plan = publisher_names.plan(db)
        unclear = _unclear(plan, {PLACE_ONLY, SERIES})
        assert unclear[PLACE_ONLY]["proposal"] is None and unclear[PLACE_ONLY]["reason"] == "place"
        assert unclear[SERIES]["proposal"] == "Routledge" and unclear[SERIES]["books"] == 1
        assert not _unclear(plan, {"Prestel", *STAY})
        assert [r for r in plan["locked"] if r["comic_id"] == locked][0]["proposed"] == "Prestel"

        publisher_names.fix_all(db, by="test")
        db.expire_all()
        assert db.get(Comic, prestel).publisher_name == "Prestel"
        assert db.get(Comic, dump_id).publisher_name == "Prestel"
        assert db.get(OrganizeItem, item_id).publisher == "Prestel"
        assert db.get(Comic, constable).publisher_name == "Constable"
        assert {db.get(Comic, avalon).publisher_name, db.get(Comic, avalon_clean).publisher_name} == {
            "Avalon Publishing"}
        assert db.get(Comic, japanese).publisher_name == "ゼットキュー出版"
        assert db.get(Comic, place).publisher_name == PLACE_ONLY  # unclear: not changed
        assert db.get(Comic, series).publisher_name == SERIES  # unclear: not changed
        assert [db.get(Comic, cid).publisher_name for cid in stay] == list(STAY)
        assert db.get(Comic, locked).publisher_name == PRESTEL  # locked: only listed
        assert db.get(Publisher, db.get(Series, db.get(Comic, prestel).series_id).publisher_id).name == "Prestel"
        # new books of that publisher come in clean, and the Dump proposal again reads "Prestel"
        assert canonical(db, PRESTEL, book=True) == "Prestel"

        assert publisher_names.fix_all(db, by="test") == {"groups": 0, "comics": 0, "items": 0}  # idempotent
        plan = publisher_names.plan(db)
        assert set(_unclear(plan, {PLACE_ONLY, SERIES})) == {PLACE_ONLY, SERIES}  # still listed
        assert [r for r in plan["locked"] if r["comic_id"] == locked]  # still listed


def test_unclear_apply_typed_name_dismiss_and_undo(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        series = _book(db, made, SERIES)
        series_locked = _book(db, made, SERIES, locked=True)
        place = _book(db, made, PLACE_ONLY)
        db.commit()
        keys = {u["name"]: u["key"] for u in _unclear(publisher_names.plan(db), {PLACE_ONLY, SERIES}).values()}

        # the proposal with one click: every book of that name, a locked one too (its lock stays), and its series
        out = publisher_names.approve(db, keys[SERIES], by="admin")
        db.commit()
        db.expire_all()
        assert db.get(Comic, series).publisher_name == "Routledge"
        locked_comic = db.get(Comic, series_locked)
        assert locked_comic.publisher_name == "Routledge"
        assert "publisher_name" in json.loads(locked_comic.locked_fields_json)
        assert db.get(Publisher, db.get(Series, db.get(Comic, series).series_id).publisher_id).name == "Routledge"
        assert canonical(db, SERIES, book=True) == SERIES  # no alias: the next such name is listed, never guessed
        assert not _unclear(publisher_names.plan(db), {SERIES})

        # a place only has no proposal: nothing without a typed name
        with pytest.raises(ValueError) as err:
            publisher_names.approve(db, keys[PLACE_ONLY], by="admin")
        assert getattr(err.value, "status", None) == 400
        publisher_names.approve(db, keys[PLACE_ONLY], by="admin", name="  Zqtyped   University Press ")
        db.commit()
        db.expire_all()
        assert db.get(Comic, place).publisher_name == "Zqtyped University Press"

        # Undo puts the names back (locked) and keeps them out of the list
        publisher_names.undo(db, out["fix_id"], by="admin")
        db.commit()
        db.expire_all()
        comic = db.get(Comic, series)
        assert comic.publisher_name == SERIES and "publisher_name" in json.loads(comic.locked_fields_json)
        assert not _unclear(publisher_names.plan(db), {SERIES})
        with pytest.raises(ValueError) as err:
            publisher_names.approve(db, keys[SERIES], by="admin")
        assert getattr(err.value, "status", None) == 409


def test_unclear_endpoints(made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        place = _book(db, made, PLACE_ONLY)
        series = _book(db, made, SERIES)
        db.commit()
    with _admin() as client:
        plan = client.get("/api/admin/publisher-names").json()
        rows = {u["name"]: u for u in plan["unclear"]}
        assert rows[SERIES]["proposal"] == "Routledge" and rows[SERIES]["comic_id"] == series
        r = client.post("/api/admin/publisher-names/apply", json={"key": rows[PLACE_ONLY]["key"]}, headers=H)
        assert r.status_code == 400, r.text
        r = client.post("/api/admin/publisher-names/dismiss", json={"key": rows[PLACE_ONLY]["key"]}, headers=H)
        assert r.status_code == 200
        r = client.post("/api/admin/publisher-names/apply", json={"key": rows[SERIES]["key"], "name": "Routledge"},
                        headers=H)
        assert r.status_code == 200, r.text
        plan = client.get("/api/admin/publisher-names").json()
        assert not {u["name"] for u in plan["unclear"]} & {PLACE_ONLY, SERIES}
        assert plan["fixes"][0]["kind"] == "place"
    with session_scope() as db:
        assert db.get(Comic, place).publisher_name == PLACE_ONLY  # hidden, not changed
        assert db.get(Comic, series).publisher_name == "Routledge"


def test_new_marker_queues_the_pass_once_on_the_next_start(made, libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(jobs.JobContext, "should_yield", lambda self: False)  # jobs other tests left in the lane
    assert publisher_names.PASS_KEY == "publisher_names_2026_11_18"
    with session_scope() as db:
        _books_lib(db, libs)
        prestel = _book(db, made, PRESTEL)
        # an install where the earlier pass is done and this one is not
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done",
                                   [k for k in done if k != publisher_names.PASS_KEY] + ["publisher_names_2026_11_17"])
        for job in db.scalars(select(Job).where(Job.type == publisher_names.PASS_JOB)):
            db.delete(job)
        db.commit()
        assert publisher_names.pending(db)
    main._publisher_names_once()
    main._publisher_names_once()
    with session_scope() as db:
        queued = list(db.scalars(select(Job.id).where(Job.type == publisher_names.PASS_JOB, Job.status == "queued")))
    assert len(queued) == 1
    jobs._run(queued[0])
    with session_scope() as db:
        job = db.get(Job, queued[0])
        assert job.status == "done", job.message
        assert " unclear names to review" in job.message
        assert db.get(Comic, prestel).publisher_name == "Prestel"
        assert publisher_names.PASS_KEY in settings_store.get_setting(db, "_startup_passes_done")
        assert not publisher_names.pending(db)
    main._publisher_names_once()  # done: nothing queued again
    with session_scope() as db:
        assert db.scalar(select(Job.id).where(Job.type == publisher_names.PASS_JOB, Job.status == "queued")) is None


# --- 0.90 fixes -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("Zqsimon &amp; Zqschuster", "Zqsimon & Zqschuster"),
    ("Zqsimon &amp;amp; Zqschuster", "Zqsimon & Zqschuster"),  # escaped twice
    ("Wydawnictwo &quot;Zqznak&quot;", "Wydawnictwo Zqznak"),
    ("University of California, Berkeley", "University of California, Berkeley"),  # a campus is part of the name
    ("University of California Press, Berkeley", "University of California Press"),
    ("Zqbellona SA, Warszawa 2012", "Zqbellona"),
    ("Zqbellona, Warszawa 2012", "Zqbellona"),
    ("Zqznak, Kraków, 2019", "Zqznak"),
    ("Zqwiley, 2012", "Zqwiley"),
    ("Zqstudio 2012", "Zqstudio 2012"),  # a year in the name without a comma stays
])
def test_entities_campus_and_a_trailing_year(raw, clean):
    assert clean_name(raw) == clean
    assert clean_name(clean) == clean
    assert tidy("Warszawa 2012") == "Warszawa 2012"  # never a place alone
