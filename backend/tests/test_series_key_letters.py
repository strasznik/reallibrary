"""Series keys keep every letter: "ł", "ø", "ß" count as "l", "o", "ss", a title in another script is keyed by its own
letters. The migration brings stored keys over without merging anything."""

import json
import re
import string

import pytest
from sqlalchemy import text

from app import migrations, settings_store
from app.db import get_engine, session_scope
from app.models import (
    KIND_BOOK,
    KIND_MANGA,
    Comic,
    DumpPublisherAnswer,
    Library,
    OrganizeItem,
    Publisher,
    PublisherFix,
    Series,
    SeriesRename,
    TagSuggestion,
)
from app.services import publisher_names, publishers
from app.services.dump_publishers import fingerprint
from app.services.filename_parser import ascii_key, series_key
from app.services.library import assign_series


@pytest.mark.parametrize("a, b", [
    ("Słowa nocy", "Slowa nocy"), ("ŁÓDKA", "Lodka"), ("Ørken", "Orken"), ("Straße", "Strasse"), ("Ærlig", "Aerlig"),
    ("Œuvre", "oeuvre"), ("Đorđe", "Dorde"), ("Þing", "Thing"), ("Kırmızı", "Kirmizi"), ("ᴘʀᴏ Paint", "Pro Paint"),
    ("ﾈｺﾉﾏﾁ", "ネコノマチ"), ("猫の町 １２", "猫の町 12"), ("The Łąka", "Laka"), ("Ночной кот Vol. 3", "ночной кот"),
])
def test_one_name_one_key(a, b):
    assert series_key(a) == series_key(b)


@pytest.mark.parametrize("a, b", [
    ("Słowa", "Sowa"), ("Łuk", "Uk"),
    ("C", "C++"), ("C", "C#"), ("C++", "C#"), ("Learning C++", "Learning C"),
    ("22世紀の猫", "22世紀の犬"), ("猫の町:re", "犬の町:re"), ("Кот 2050", "Дом 2050"), ("कमल 2", "कमाल 2"),
])
def test_two_names_two_keys(a, b):
    assert series_key(a) != series_key(b)


def test_latin_names_keep_their_key():
    """Names without such letters, and Latin titles with a few foreign ones, are keyed as before."""
    for name in ("Rocket Mole", "The Paper Crane!", "Dr. Strange", "Daredevil Masterworks", "Paper & Crane vol. 3",
                 "Pokémon Café", "Paper Crane - ツル", "Paper Crane ツル 2", "Żółć", "X-Θ", "100%", "...", ""):
        assert series_key(name) == ascii_key(name) or "ł" in name.lower(), name
    assert series_key("Paper Crane - ツル") == "papercrane"
    for name in ("Rocket Mole #3", "A+", "Channel++ Z", "Ab++", "C+", "#C", "C ++", "1#2"):  # no name of a language
        assert series_key(name) == ascii_key(name), name
    letters = string.ascii_letters + string.digits + string.punctuation + " "
    for i in range(len(letters)):
        name = f"{letters[i:]} The {letters[:i]} v2"
        assert series_key(name) == ascii_key(name)
    assert re.fullmatch(r"[a-z0-9]+", series_key("Zażółć gęślą jaźń"))


def _old(db, row, **values) -> None:
    """The columns as an install up to 1.15 stored them."""
    db.flush()
    sets = ", ".join(f"{k} = :{k}" for k in values)
    db.execute(text(f"UPDATE {row.__tablename__} SET {sets} WHERE id = :id"), values | {"id": row.id})


@pytest.fixture()
def libs(tmp_path):
    with session_scope() as db:
        manga = Library(name="Letters M", path=str(tmp_path / "m"), kind=KIND_MANGA)
        books = Library(name="Letters B", path=str(tmp_path / "b"), kind=KIND_BOOK)
        dump = Library(name="Letters D", path=str(tmp_path / "d"), kind=KIND_MANGA, is_dump=True)
        db.add_all([manga, books, dump])
        db.flush()
        ids = manga.id, books.id, dump.id
    yield ids
    with session_scope() as db:
        for lib in ids:
            db.delete(db.get(Library, lib))
        for table in (DumpPublisherAnswer, PublisherFix, SeriesRename):
            db.query(table).delete()
        db.query(Publisher).filter(Publisher.name.in_(["Słowo", "Sowo"])).delete()
        for key in (publishers.ALIASES, publishers.BOOK_ALIASES, publisher_names.DECLINED):
            settings_store.set_setting(db, key, [] if key == publisher_names.DECLINED else {})


def _comic(db, lib: int, name: str, series: Series | None = None, series_name: str = "Letters", number: str = "1"):
    comic = Comic(library_id=lib, path=f"/letters/{lib}/{name}", file_name=name, file_ext=".cbz", number=number,
                  number_value=float(number), format="manga", series_name=series_name, series=series, page_count=180)
    db.add(comic)
    db.flush()
    return comic


def _migrate() -> None:
    migrations.run(get_engine())
    migrations.run(get_engine())  # a no-op once done


def test_the_migration_brings_stored_keys_over(libs):
    manga, _books, dump = libs
    with session_scope() as db:
        rows = {
            "plain": Series(library_id=manga, key="sowanocy", name="Słowa nocy", year=2001),
            "run": Series(library_id=manga, key="sowanocy@2010", name="Słowa nocy", year=2010),
            "script": Series(library_id=manga, key="22", name="22世紀の猫", year=2003),
            "renamed": Series(library_id=manga, key="ukitara", name="Bow and guitar", year=2004, name_locked=True),
            "chosen": Series(library_id=manga, key="somethingelse", name="Słoń", year=2005),
            "ascii": Series(library_id=manga, key="papercrane", name="Paper Crane", year=2006),
            "signs": Series(library_id=manga, key="lampsinc", name="Lamps in C++", year=2007),
            "number": Series(library_id=manga, key="rocketmole3", name="Rocket Mole #3", year=2008),
        }
        db.add_all(rows.values())
        db.flush()
        _comic(db, manga, "Łuk i tara 01.cbz", rows["renamed"], "Łuk i tara")
        waiting = _comic(db, dump, "Słowa nocy 03.cbz", None, "Słowa nocy", "3")
        nameless = _comic(db, dump, "Słońce 01.cbz", None, "Słońce", "1")
        items = [OrganizeItem(comic_id=waiting.id, library_id=manga, series="Słowa nocy"),
                 OrganizeItem(comic_id=nameless.id, library_id=manga)]
        tag = TagSuggestion(tag_name="Błękit", tag_key="bekit", comic_id=waiting.id)
        answer = DumpPublisherAnswer(fingerprint=fingerprint(manga, "sowanocy", "pl"), library_id=manga,
                                     series_key="sowanocy", language="pl", series="Słowa nocy", publisher="Example Press",
                                     source="library")
        rename = SeriesRename(series_id=rows["plain"].id, library_id=manga, old_name="Słowa nocy Omnibus",
                              old_key="sowanocyomnibus", new_name="Słowa nocy", new_key="sowanocy")
        db.add_all([*items, tag, answer, rename])
        _old(db, items[0], series_key="sowanocy")
        _old(db, items[1], series_key="sonce")
        ids = {k: s.id for k, s in rows.items()}
        more = [i.id for i in items], tag.id, answer.id, rename.id
    _migrate()
    with session_scope() as db:
        assert {k: db.get(Series, i).key for k, i in ids.items()} == {
            "plain": "slowanocy", "run": "slowanocy@2010", "script": "22世紀の猫", "renamed": "lukitara",
            "chosen": "somethingelse", "ascii": "papercrane", "signs": "lampsincplusplus", "number": "rocketmole3"}
        assert [db.get(OrganizeItem, i).series_key for i in more[0]] == ["slowanocy", "slonce"]
        assert db.get(TagSuggestion, more[1]).tag_key == "blekit"
        kept = db.get(DumpPublisherAnswer, more[2])
        assert (kept.series_key, kept.fingerprint) == ("slowanocy", fingerprint(manga, "slowanocy", "pl"))
        assert db.get(SeriesRename, more[3]).new_key == "slowanocy"  # the rename can still be undone
        # a new file finds its series, a new title of the same digits does not
        lib = db.get(Library, manga)
        new = _comic(db, manga, "Slowa nocy 02.cbz", None, "Slowa nocy", "2")
        new.year = 2001
        other = _comic(db, manga, "22 inu 01.cbz", None, "22世紀の犬")
        assign_series(db, new, lib)
        assign_series(db, other, lib)
        assert new.series_id == ids["plain"] and other.series_id not in ids.values()


def test_series_whose_keys_meet_stay_two(libs):
    """"Słowa" and "Slowa" of one library: never merged by the migration, and no later scan moves the comics."""
    manga = libs[0]
    with session_scope() as db:
        a = Series(library_id=manga, key="sowa", name="Słowa", year=2004)
        b = Series(library_id=manga, key="slowa", name="Slowa", year=2004)
        db.add_all([a, b])
        db.flush()
        first = _comic(db, manga, "Słowa 01.cbz", a, "Słowa")
        second = _comic(db, manga, "Slowa 02.cbz", b, "Slowa", "2")
        ids = a.id, b.id, first.id, second.id
    _migrate()
    with session_scope() as db:
        assert db.get(Series, ids[0]).key == "slowa@2004" and db.get(Series, ids[1]).key == "slowa"
        lib = db.get(Library, manga)
        for comic_id, series_id in ((ids[2], ids[0]), (ids[3], ids[1])):
            comic = db.get(Comic, comic_id)
            assign_series(db, comic, lib)
            assert comic.series_id == series_id
        from app.services.series_names import library_plan

        merges = [m for m in library_plan(db)["merges"] if {m["target"]["id"], *(s["id"] for s in m["sources"])} == set(ids[:2])]
        assert len(merges) == 1  # Tidy series names proposes it to the user


def test_publisher_merges_and_answers_survive(libs):
    with session_scope() as db:
        db.add(Publisher(name="Słowo"))
        # the user merged "Wydawnictwo Łuk" into "Bow Press": the merged name is gone from the library
        settings_store.set_setting(db, publishers.ALIASES, {"wydawnictwouk": "Bow Press"})
        # the book pass wrote "Słowo" for its own group; a proposal was dismissed
        settings_store.set_setting(db, publishers.BOOK_ALIASES, {"sowo": "Słowo", "bowpress": "Bow Press"})
        settings_store.set_setting(db, publisher_names.DECLINED, ["merge:sowo>bowpress", "comics:Sowo", "similar:sowo|swo"])
        fix = PublisherFix(key="auto:sowo", kind="same", name="Słowo", changes_json=json.dumps(
            {"comics": [], "items": [], "series": [], "aliases": {"sowo": None}}))
        db.add(fix)
        db.flush()
        fix_id = fix.id
    _migrate()
    with session_scope() as db:
        assert settings_store.get_setting(db, publishers.BOOK_ALIASES) == {"slowo": "Słowo", "bowpress": "Bow Press"}
        assert publisher_names.declined(db) == {"merge:slowo>bowpress", "comics:Sowo", "similar:slowo|swo"}
        assert db.get(PublisherFix, fix_id).key == "auto:slowo"
        assert publishers.canonical(db, "Wydawnictwo Łuk", listed=False) == "Bow Press"
        assert publishers.canonical(db, "SŁOWO", book=True, listed=False) == "Słowo"
        assert publishers.canonical(db, "Sowo", book=True, listed=False) == "Sowo"  # another publisher
        publisher_names.undo(db, fix_id)
        assert settings_store.get_setting(db, publishers.BOOK_ALIASES) == {"bowpress": "Bow Press"}


def test_two_known_publishers_of_one_old_key(libs):
    """"Sowo" is a publisher of its own: the key both had stays with it."""
    with session_scope() as db:
        db.add_all([Publisher(name="Słowo"), Publisher(name="Sowo")])
        settings_store.set_setting(db, publishers.BOOK_ALIASES, {"sowo": "Sowo"})
    _migrate()
    with session_scope() as db:
        assert settings_store.get_setting(db, publishers.BOOK_ALIASES) == {"sowo": "Sowo"}
