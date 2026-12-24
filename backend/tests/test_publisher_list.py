"""The shared publisher list wired into the publisher cleaning (services/publisher_list.py, publishers.canonical) and
its review in Admin -> Tools -> Publisher names (publisher_names.listed, listed_comics).

The resolution tests use the shipped list (well-known public names); the tests that write comics use a list of made-up
"Zq" publishers loaded from a temporary data folder, so names other tests leave in the shared database never meet them."""

import json
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, Publisher, PublisherFix, Series
from app.services import data_lists, filename_parser, organizer, publisher_list, publisher_names
from app.services.library import assign_series, get_or_create_publisher
from app.services.publishers import ALIASES, SPELLINGS, canonical, clean_name
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

ZQ = [
    {"name": "Zqmarvel", "aliases": ["Zqmarvel Comics", "Zqmarvel Worldwide", "ゼットキュー"], "country": "US",
     "kinds": ["comics"], "source": "https://example.org/zqmarvel"},
    {"name": "Zqvertigo", "aliases": ["Zqmarvel Vertigo"], "parent": "Zqmarvel", "kinds": ["comics"],
     "source": "https://example.org/zqvertigo"},
    {"name": "Zqdynamite", "aliases": ["Zqdynamite Entertainment"], "source": "https://example.org/zqdynamite"},
    {"name": "Zqznak", "aliases": ["Wydawnictwo Zqznak", "Społeczny Instytut Wydawniczy Zqznak"], "country": "PL",
     "kinds": ["books"], "source": "https://example.org/zqznak"},
    {"name": "Zqsensus", "parent": "Zqznak", "kinds": ["books"], "source": "https://example.org/zqsensus"},
]


@pytest.fixture
def zqlist(tmp_path):
    """The shipped data files with a made-up publisher list instead of the real one."""
    folder = tmp_path / "data"
    shutil.copytree(data_lists.DATA_DIR, folder)
    raw = json.loads((folder / "publisher_aliases.json").read_text(encoding="utf-8"))
    raw["publishers"] = ZQ
    (folder / "publisher_aliases.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    data_lists.load_all(folder)
    yield
    data_lists.load_all()


@pytest.fixture
def made(libs):  # noqa: F811
    """Comics, proposals and settings the test adds; removed afterwards (the database is shared by all tests)."""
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
        for key in (publisher_names.BOOK_ALIASES, ALIASES, SPELLINGS):
            settings_store.set_setting(db, key, {})
        settings_store.set_setting(db, publisher_names.DECLINED, [])
        for key in ("extra_publisher_aliases", "extra_non_publishers"):
            settings_store.set_setting(db, key, [])
    data_lists.invalidate()


def _comic(db, made, publisher, *, locked=False, n=[0]):  # noqa: B006 (a counter for unique names)
    lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
    n[0] += 1
    name = f"zqlist-{n[0]}.cbz"
    comic = Comic(path=str(Path(lib.path) / "Zq" / name), library_id=lib.id, file_name=name, file_ext=".cbz",
                  series_name=f"Zqseries {n[0]}", publisher_name=publisher,
                  locked_fields_json=json.dumps(["publisher_name"] if locked else []))
    db.add(comic)
    db.flush()
    made.append(comic.id)
    return comic, lib


def _book(db, made, publisher, *, n=[0]):  # noqa: B006
    books = db.scalar(select(Library).where(Library.kind == "book"))
    n[0] += 1
    name = f"zqlist-book-{n[0]}.epub"
    comic = Comic(path=str(Path(books.path) / name), library_id=books.id, file_name=name, file_ext=".epub",
                  format="book", title=f"Zqlistbook {n[0]}", series_name=f"Zqlistbook {n[0]}",
                  publisher_name=publisher)
    db.add(comic)
    db.flush()
    series = Series(library_id=books.id, name=comic.series_name, key=f"zqlist{comic.id}")
    db.add(series)
    db.flush()
    comic.series_id = series.id
    made.append(comic.id)
    return comic.id


# --- the shipped files ----------------------------------------------------------------------------------------------

def test_the_shipped_list_is_big_checked_and_every_parent_is_listed():
    data_lists.load_all()
    entries = data_lists.shipped("publisher_aliases")
    names = {e.name for e in entries}
    assert len(entries) >= 300
    imprints = [e for e in entries if e.parent]
    assert imprints and all(e.parent in names for e in imprints)
    assert all(e.source.startswith("https://") for e in entries)
    kinds = {k for e in entries for k in e.kinds}
    assert kinds == set(publisher_list.KINDS)  # every area has publishers
    assert any(e.adult for e in entries)
    # one spelling belongs to one publisher (the loader refuses a file that breaks it; checked here as well)
    keys = [publisher_list.publisher_key(s) for e in entries for s in (e.name, *e.aliases)]
    assert len(keys) == len(set(keys))
    # no name carries a legal form (rule L1: the short brand name)
    assert all(publisher_list.strip_legal(e.name) == e.name for e in entries)


@pytest.mark.parametrize("spelling, name", [
    ("Marvel Comics", "Marvel"),
    ("MARVEL WORLDWIDE, INC.", "Marvel"),  # case and a legal form
    ("DC Comics", "DC"),
    ("Dark Horse Comics", "Dark Horse"),
    ("Kodansha USA", "Kodansha"),
    ("講談社", "Kodansha"),  # native script
    ("Kōdansha", "Kodansha"),  # a romanisation with a macron
    ("Egmont Polska sp. z o.o.", "Egmont"),  # a national branch with a Polish legal form
    ("Wydawnictwo Znak", "Znak"),
    ("Les Humanoïdes Associés", None),  # resolved to its own entry below
])
def test_spellings_of_the_shipped_list(spelling, name):
    entry = publisher_list.resolve(spelling)
    assert entry is not None, spelling
    if name:
        assert entry.name == name


def test_imprints_stay_apart_from_their_parent():
    for imprint, parent in (("Vertigo", "DC"), ("Top Cow", "Image"), ("Sensus", "Helion")):
        entry = publisher_list.resolve(imprint)
        assert entry is not None and entry.name == imprint and entry.parent == parent
        assert publisher_list.resolve(parent).name == parent


@pytest.mark.parametrize("text, one", [
    # a listed company and one of its imprints: the imprint (a publisher of its own), whichever is written first
    ("Scholastic - Graphix", "Graphix"),
    ("Helion (Sensus)", "Sensus"),
    ("Top Cow - Image", "Top Cow"),
    # a second name the list does not know, or knows as no imprint of the first: the company named first
    ("Image - Zqexample Studio", "Image"),
    ("Egmont Polska (Zqtop Komiks)", "Egmont Polska"),
    ("Marvel – Penguin", "Marvel"),
    # the first name is unknown, no spaced dash, a listed name of its own: as written
    ("Zqunknown House - Marvel", "Zqunknown House - Marvel"),
    ("Image-Zqexample", "Image-Zqexample"),
    ("Wiley-Blackwell", "Wiley-Blackwell"),
    ("Zqsmith & Sons", "Zqsmith & Sons"),
])
def test_company_and_imprint_in_one_text(text, one):
    assert publisher_list.split(text) == one


@pytest.mark.parametrize("name, none", [
    ("Lightning Source Inc. (Tier 3)", True), ("reader0427", True), ("Organization", True), ("Publisher", True),
    ("University of", True),
    ("QW2010", False), ("press1999", False), ("Studio 404", False), ("Zqhouse (Tier 3)", False),
    ("University of Zqexample", False), ("Wydawnictwo Zqexample", False), ("zqrozpisani.pl", False),
])
def test_more_values_that_name_no_publisher(name, none):
    assert publisher_list.is_non_publisher(name) is none


def test_a_very_long_text_costs_no_time():
    import time

    start = time.monotonic()
    for text in ("Zq" + "," * 50_000 + "x", "Zq" + " " * 50_000 + "x", "Zq, x " * 10_000, "Ltd " * 10_000,
                 "(" * 50_000, " - " * 20_000):
        for read in (clean_name, publisher_list.publisher_key, publisher_list.split, publisher_list.is_non_publisher):
            read(text)
    assert time.monotonic() - start < 3


def test_publisher_key_ignores_case_diacritics_punctuation_article_and_legal_form():
    key = publisher_list.publisher_key
    assert key("Marvel Comics, Inc.") == key("marvel comics") == "marvelcomics"
    assert key("Drawn & Quarterly") == key("Drawn and Quarterly")
    assert key("The Pragmatic Bookshelf") == key("Pragmatic Bookshelf")
    assert key("Prószyński i S-ka") == "proszynskiiska"
    assert key("Znak sp. z o.o. sp.k.") == "znak"
    assert key("講談社") == "講談社" and key("-") == "" and key("Smith & Co.") == "smithandco"


def test_non_publishers_and_the_split_of_two_companies():
    assert all(publisher_list.is_non_publisher(v) for v in (
        "Unknown", "UNKNOWN PUBLISHER", "[s.n.]", "n/a", "-", "?", "Nieznany", "Independently published",
        "CreateSpace Independent Publishing Platform", "Virtualo"))
    assert not publisher_list.is_non_publisher("Marvel") and not publisher_list.is_non_publisher("")
    split = publisher_list.split
    assert split("Marvel Comics / Dynamite Entertainment") == "Marvel Comics"
    assert split("DC Comics/Dark Horse") == "DC Comics"
    assert split("Simon & Schuster") == "Simon & Schuster"  # one listed name with "&"
    assert split("Zqsmith & Zqsons") == "Zqsmith & Zqsons"  # unknown parts: one name
    assert split("Marvel Comics / Zqunknown") == "Marvel Comics / Zqunknown"  # only when every part is listed


# --- publishers.canonical with the list -----------------------------------------------------------------------------

def test_new_names_take_the_list_name_imprints_stay_and_placeholders_go(zqlist, made):
    with session_scope() as db:
        assert canonical(db, "Zqmarvel Comics") == "Zqmarvel"
        assert canonical(db, "ZQMARVEL WORLDWIDE, Inc.") == "Zqmarvel"
        assert canonical(db, "ゼットキュー") == "Zqmarvel"
        assert canonical(db, "Zqvertigo") == "Zqvertigo"  # an imprint is never its parent
        assert canonical(db, "Zqmarvel Vertigo") == "Zqvertigo"
        assert canonical(db, "Unknown") is None and canonical(db, "Self-Published") is None
        assert canonical(db, "Zqmarvel Comics / Zqdynamite Entertainment") == "Zqmarvel"  # the first company
        assert canonical(db, "Zqunlisted Comics, LLC") == "Zqunlisted Comics"  # a legal form goes, the word stays
        # books: the same list after the book cleaning (contact data, legal form)
        assert canonical(db, "Wydawnictwo ZQZNAK sp. z o.o., ul. Zqowa 1, 00-100 Zqmiasto", book=True) == "Zqznak"
        assert canonical(db, "Zqsensus", book=True) == "Zqsensus"
        # a name the user locked: only their own merges change it (listed=False)
        assert canonical(db, "Zqmarvel Comics", listed=False) == "Zqmarvel Comics"
        assert canonical(db, "Unknown", listed=False) == "Unknown"


def test_the_users_merges_and_picks_win_over_the_list(zqlist, made):
    with session_scope() as db:
        # the user merged the list's name into another spelling: that spelling stays the publisher's name
        settings_store.set_setting(db, ALIASES, {filename_parser.series_key("Zqmarvel"): "Zqmarvel Comics"})
        assert canonical(db, "Zqmarvel") == "Zqmarvel Comics"
        assert canonical(db, "Zqmarvel Worldwide") == "Zqmarvel Comics"  # another spelling follows the user's pick
        assert canonical(db, "Zqmarvel Comics") == "Zqmarvel Comics"
        # a book publisher pick (Admin -> Tools -> Publisher names) the same way
        settings_store.set_setting(db, publisher_names.BOOK_ALIASES,
                                   {filename_parser.series_key("Zqznak"): "Wydawnictwo Zqznak"})
        assert canonical(db, "Społeczny Instytut Wydawniczy Zqznak", book=True) == "Wydawnictwo Zqznak"


def test_the_library_spelling_is_kept_until_the_admin_merges(zqlist, made):
    with session_scope() as db:
        get_or_create_publisher(db, "Zqdynamite Entertainment")  # an existing install's spelling
        db.flush()
        assert canonical(db, "Zqdynamite") == "Zqdynamite Entertainment"  # no second folder for one publisher
        get_or_create_publisher(db, "Zqdynamite")
        db.flush()
        assert canonical(db, "Zqdynamite Entertainment") == "Zqdynamite"  # the list's name once the library has it


def test_assign_series_uses_the_list_but_never_over_a_locked_name(zqlist, made):
    with session_scope() as db:
        comic, lib = _comic(db, made, "Zqmarvel Worldwide")
        assign_series(db, comic, lib)
        assert comic.publisher_name == "Zqmarvel"
        mine, lib = _comic(db, made, "Zqmarvel Worldwide", locked=True)
        assign_series(db, mine, lib)
        assert mine.publisher_name == "Zqmarvel Worldwide"  # the user's own name
        empty, lib = _comic(db, made, "n/a")
        assign_series(db, empty, lib)
        assert empty.publisher_name is None


def test_a_dump_proposal_gets_the_list_name_unless_the_publisher_is_locked(zqlist, made):
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        for locked, expected in ((False, "Zqmarvel"), (True, "Zqmarvel Comics")):
            comic = Comic(path=str(Path(dump.path) / f"zqlist-dump-{locked}.cbz"), library_id=dump.id,
                          file_name=f"zqlist-dump-{locked}.cbz", file_ext=".cbz", series_name="Zqdumpseries",
                          publisher_name="Zqmarvel Comics",
                          locked_fields_json=json.dumps(["publisher_name"] if locked else []))
            db.add(comic)
            db.flush()
            made.append(comic.id)
            assert organizer.propose(db, comic).publisher == expected


def test_overlay_lines_win_for_the_spellings_they_name(zqlist, made):
    with session_scope() as db:
        settings_store.set_setting(db, "extra_publisher_aliases",
                                   ["Zqmarvel: Zqmarvel Print", "Zqmarvel Comics: Zqmc", "Zqnew House: Zqnew Hs"])
        settings_store.set_setting(db, "extra_non_publishers", ["Zqshop"])
    data_lists.invalidate()
    with session_scope() as db:
        assert canonical(db, "Zqmarvel Print") == "Zqmarvel"  # added to a listed publisher
        assert canonical(db, "Zqmarvel Worldwide") == "Zqmarvel"  # its other spellings stay
        assert canonical(db, "Zqmc") == "Zqmarvel Comics"  # the install made a spelling its own publisher
        assert canonical(db, "Zqmarvel Comics") == "Zqmarvel Comics"
        assert canonical(db, "Zqnew Hs") == "Zqnew House"  # a whole new publisher
        assert canonical(db, "Zqshop") is None
    with pytest.raises(ValueError, match="no letter or digit"):
        data_lists.clean_overlay("extra_non_publishers", ["--"])


def test_clean_name_strips_the_wider_legal_forms():
    assert clean_name("Zqkado Corporation") == "Zqkado"
    assert clean_name("Zqfuture plc") == "Zqfuture"
    assert clean_name("Zqbuch Verlag GmbH & Co. KG") == "Zqbuch Verlag GmbH & Co."  # "& Co." keeps its word
    assert clean_name("Zqznak sp. z o.o. sp.k.") == "Zqznak"


# --- existing names: proposals in Admin -> Tools -> Publisher names -------------------------------------------------

def test_existing_book_names_are_only_proposed_and_can_be_undone(zqlist, made, libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        ids = [_book(db, made, "Wydawnictwo Zqznak") for _ in range(2)]
        imprint = _book(db, made, "Zqsensus")
        db.commit()
        out = publisher_names.fix_all(db, by="test")  # the automatic pass never applies the list
        db.expire_all()
        assert {db.get(Comic, cid).publisher_name for cid in ids} == {"Wydawnictwo Zqznak"}
        plan = publisher_names.plan(db)
        listed = [m for m in plan["merges"] if m["rule"] == "list" and m["name"] == "Zqznak"]
        assert len(listed) == 1 and listed[0]["changes"] == 2, (out, plan["merges"])
        assert not [m for m in plan["merges"] if m["name"] == "Zqznak" and m["rule"] != "list"]
        assert not [m for m in plan["merges"] if "Zqsensus" in {v["name"] for v in m["variants"]}]
        result = publisher_names.approve(db, listed[0]["key"], by="test")
        db.commit()
        db.expire_all()
        assert {db.get(Comic, cid).publisher_name for cid in ids} == {"Zqznak"}
        assert db.get(Comic, imprint).publisher_name == "Zqsensus"
        publisher_names.undo(db, result["fix_id"], by="test")
        db.commit()
        db.expire_all()
        assert {db.get(Comic, cid).publisher_name for cid in ids} == {"Wydawnictwo Zqznak"}
        assert not [m for m in publisher_names.plan(db)["merges"] if m["rule"] == "list" and m["name"] == "Zqznak"]


def test_existing_comic_publishers_are_listed_for_the_merge(zqlist, made):
    with session_scope() as db:
        for _ in range(3):
            _comic(db, made, "Zqmarvel Comics")
        _comic(db, made, "Zqmarvel Vertigo")
        _comic(db, made, "Zqvertigo")
        db.commit()
        rows = {r["name"]: r for r in publisher_names.listed_comics(db)}
        assert rows["Zqmarvel Comics"]["target"] == "Zqmarvel" and rows["Zqmarvel Comics"]["comics"] == 3
        assert rows["Zqmarvel Vertigo"]["target"] == "Zqvertigo"  # to the imprint, never its parent
        assert rows["Zqmarvel Vertigo"]["parent"] == "Zqmarvel"
        assert "Zqvertigo" not in rows
        publisher_names.dismiss(db, rows["Zqmarvel Comics"]["key"])
        db.commit()
        assert "Zqmarvel Comics" not in {r["name"] for r in publisher_names.listed_comics(db)}


# --- publisher folders already on disk ------------------------------------------------------------------------------
# A library pointed at an existing "<Publisher>/<Series>/" tree whose publisher folder is another spelling of a listed
# publisher: the list never rewrites those files' publisher (their folder would no longer match it) and never sends a
# new volume of their series to a second folder; its name is only proposed in Admin -> Tools -> Publisher names.

@pytest.fixture
def zqtree(libs):  # noqa: F811
    """The test's own publisher folders in the Comics and Dump libraries, removed afterwards."""
    roots = [libs / "Comics" / name for name in ("Zqdynamite Entertainment", "Zqdynamite", "Zqmarvel Comics",
                                                   "Zqmarvel")]
    roots += [libs / "Dump" / name for name in ("Zqdump",)]
    yield libs
    for root in roots:
        shutil.rmtree(root, ignore_errors=True)


def _scan(db, made, path: Path) -> Comic:
    comic = import_file(db, make_cbz(path))
    made.append(comic.id)
    return comic


def test_a_first_scan_keeps_the_folder_spelling_and_proposes_the_list_name(zqlist, made, zqtree):
    from app.services import reorganize

    folder = zqtree / "Comics" / "Zqdynamite Entertainment" / "Zqtree Saga"
    with session_scope() as db:
        assert db.scalar(select(Publisher).where(Publisher.name.ilike("%zqdynamite%"))) is None  # a fresh install
        first = _scan(db, made, folder / "Zqtree Saga 001 (2020).cbz")
        second = _scan(db, made, folder / "Zqtree Saga 002 (2020).cbz")
        db.commit()
        for comic in (first, second):
            assert comic.publisher_name == "Zqdynamite Entertainment"  # the folder's spelling, not the list's
            assert comic.series.publisher.name == "Zqdynamite Entertainment"
            # nothing proposes moving the files to a folder of the list's spelling
            assert reorganize._folder_parts(db, comic, "{publisher}/{series}")[0] == "Zqdynamite Entertainment"
        assert first.series_id == second.series_id
        rows = {r["name"]: r for r in publisher_names.listed_comics(db)}
        assert rows["Zqdynamite Entertainment"]["target"] == "Zqdynamite"  # the list's name: a proposal
        assert rows["Zqdynamite Entertainment"]["comics"] == 2


def test_a_dump_volume_joins_its_series_under_the_folder_spelling(zqlist, made, zqtree):
    """Also when the library holds both spellings: the series' own publisher and folder win on the join path."""
    with session_scope() as db:
        in_lib = _scan(db, made, zqtree / "Comics" / "Zqdynamite Entertainment" / "Zqjoin Saga"
                       / "Zqjoin Saga 001 (2020).cbz")
        other = _scan(db, made, zqtree / "Comics" / "Zqdynamite" / "Zqother Saga" / "Zqother Saga 001 (2021).cbz")
        db.commit()
        assert in_lib.series.publisher.name == "Zqdynamite Entertainment"
        assert other.series.publisher.name == "Zqdynamite"  # both spellings are publishers here
        waiting = _scan(db, made, zqtree / "Dump" / "Zqdump" / "Zqjoin Saga 002 (2021).cbz")
        item = organizer.propose(db, waiting)
        assert (item.library_id, item.series, item.publisher) == (in_lib.library_id, "Zqjoin Saga",
                                                                  "Zqdynamite Entertainment")
        assert "/Zqdynamite Entertainment/Zqjoin Saga/" in item.dest_path.replace("\\", "/")
        db.commit()
        organizer.apply_item(db, item)
        db.commit()
        db.expire_all()
        joined = db.get(Comic, waiting.id)
        assert joined.series_id == in_lib.series_id
        assert joined.publisher_name == "Zqdynamite Entertainment"  # not rewritten to the list's name on accept
        assert "/Zqdynamite Entertainment/Zqjoin Saga/" in joined.path.replace("\\", "/")


def test_a_new_publisher_still_gets_the_list_name(zqlist, made, zqtree):
    with session_scope() as db:
        assert db.scalar(select(Publisher).where(Publisher.name.ilike("%zqmarvel%"))) is None
        waiting = _scan(db, made, zqtree / "Dump" / "Zqdump" / "Zqmarvel Comics" / "Zqnew Saga"
                        / "Zqnew Saga 001 (2022).cbz")
        item = organizer.propose(db, waiting)
        assert item.publisher == "Zqmarvel"
        db.commit()
        organizer.apply_item(db, item)
        db.commit()
        db.expire_all()
        filed = db.get(Comic, waiting.id)
        assert filed.publisher_name == "Zqmarvel" and filed.series.publisher.name == "Zqmarvel"
        assert "/Zqmarvel/Zqnew Saga/" in filed.path.replace("\\", "/")
        # a library file of another listed publisher with no folder of it on its path: the list's name
        loose, lib = _comic(db, made, "Zqdynamite Entertainment")
        assign_series(db, loose, lib)
        assert loose.publisher_name == "Zqdynamite"


def test_the_users_decisions_win_over_the_folder_spelling(zqlist, made, zqtree):
    folder = zqtree / "Comics" / "Zqmarvel Comics" / "Zqmine Saga"
    with session_scope() as db:
        # the user merged the folder's spelling into the list's name: new files follow the merge
        settings_store.set_setting(db, ALIASES, {filename_parser.series_key("Zqmarvel Comics"): "Zqmarvel"})
        merged = _scan(db, made, folder / "Zqmine Saga 001 (2020).cbz")
        assert merged.publisher_name == "Zqmarvel"
        # the user picked another spelling of the publisher: it wins over the folder and the list
        settings_store.set_setting(db, ALIASES, {filename_parser.series_key("Zqmarvel Comics"): "Zqmarvel Worldwide"})
        picked = _scan(db, made, folder / "Zqmine Saga 002 (2020).cbz")
        assert picked.publisher_name == "Zqmarvel Worldwide"
        settings_store.set_setting(db, ALIASES, {})
        # a name the user locked stays as they wrote it, whatever the folder or the list say
        mine = _scan(db, made, folder / "Zqmine Saga 003 (2020).cbz")
        mine.publisher_name = "Zqmarvel Worldwide"
        mine.locked_fields_json = json.dumps(["publisher_name"])
        assign_series(db, mine, mine.library)
        assert mine.publisher_name == "Zqmarvel Worldwide"


def test_an_accepted_volume_keeps_its_series_spelling_when_both_spellings_are_publishers(zqlist, made, zqtree):
    """An install whose series was filed under one spelling before the list's name became a publisher of its own
    (another series, ComicVine): the accept files the new volume with its series and keeps that spelling."""
    with session_scope() as db:
        get_or_create_publisher(db, "Zqdynamite Entertainment")  # the only spelling when the series was filed
        db.flush()
        in_lib = _scan(db, made, zqtree / "Comics" / "Zqdynamite Entertainment" / "Zqboth Saga"
                       / "Zqboth Saga 001 (2020).cbz")
        assert in_lib.series.publisher.name == "Zqdynamite Entertainment"
        get_or_create_publisher(db, "Zqdynamite")  # the list's name arrives later
        db.commit()
        waiting = _scan(db, made, zqtree / "Dump" / "Zqdump" / "Zqboth Saga 002 (2021).cbz")
        item = organizer.propose(db, waiting)
        assert item.publisher == "Zqdynamite Entertainment"  # the series decides
        db.commit()
        organizer.apply_item(db, item)
        db.commit()
        db.expire_all()
        joined = db.get(Comic, waiting.id)
        assert joined.series_id == in_lib.series_id
        assert joined.publisher_name == "Zqdynamite Entertainment"
        assert "/Zqdynamite Entertainment/Zqboth Saga/" in joined.path.replace("\\", "/")
