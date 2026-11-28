"""0.52: one display name per series key (``services/series_names.py``), the
Marvel/DC dictionary (``services/series_dictionary.py``), collection lines in the parser, the Dump taking the
key's name by itself (never over the owner's edit) and the library's "Tidy series names" proposals.

The spellings below are typical variants of one key (names of published comics, with arbitrary counts; no file
names or paths)."""

import itertools
import json
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app import migrations
from app.db import get_engine, session_scope
from app.models import LOCK_MERGE, LOCK_OWNER, Comic, CvCache, Job, Library, OrganizeItem, Series
from app.services import organizer, series_dictionary, series_names
from app.services.comicvine import volume_cache_key
from app.services.filename_parser import (clean_cv_series, parse_filename, plain_key, series_key,
                                          split_collection_line, tidy_punctuation)
from app.services.library import assign_series, cleanup_empty_series
from app.services.series_names import (COMICVINE, COMMON, DICTIONARY, LIBRARY, OWNER, STYLE, normalize,
                                       other_title, resolve)
from tests.test_fast_accept import H, _admin_client
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib

# --- groups of one key: spellings with file counts -> the name the key gets ---------
GROUPS = [
    ({"Marvel-Verse - Guardians of the Galaxy": 2, "Marvel-Verse: Guardians of the Galaxy": 1},
     "Marvel-Verse: Guardians of the Galaxy"),
    ({"Spider-Man-Deadpool": 3, "Spider-Man/Deadpool": 1}, "Spider-Man/Deadpool"),
    ({"Batman-Lobo - Deadly Serious": 2, "Batman/Lobo: Deadly Serious": 2}, "Batman/Lobo: Deadly Serious"),
    ({"Hitman-Lobo - That Stupid Bastich": 1, "Hitman/Lobo: That Stupid Bastich": 1}, "Hitman/Lobo: That Stupid Bastich"),
    ({"Lobo-Demon - Helloween": 1, "Lobo/Demon: Hellowe'en": 1}, "Lobo/Demon: Hellowe'en"),
    ({"Ghost Rider - Blaze - Spirits of Vengeance": 10, "Ghost Rider/Blaze: Spirits of Vengeance": 6},
     "Ghost Rider/Blaze: Spirits of Vengeance"),
    ({"Daredevil Black Widow - Abattoir": 1, "Daredevil-Black Widow - Abattoir": 1}, "Daredevil/Black Widow: Abattoir"),
    ({"Spawn - Batman": 1, "Spawn-Batman": 1}, "Spawn/Batman"),
    ({"Avengers / Iron Man: Force Works": 1, "Avengers-Iron Man - Force Works": 1}, "Avengers/Iron Man: Force Works"),
    ({"Daredevil - Dark Nights": 8, "Daredevil: Dark Nights": 1}, "Daredevil: Dark Nights"),
    ({"Lobo - A Contract on Gawd": 7, "Lobo: A Contract On Gawd": 4, "Lobo: A Contract on Gawd": 1},
     "Lobo: A Contract on Gawd"),
    ({"Doctor Strange - - The Oath": 4, "Doctor Strange - The Oath": 1}, "Doctor Strange - The Oath"),
    ({"King Spawn": 12, "kingspawn": 1}, "King Spawn"),
    ({"Gunslinger Spawn": 9, "GunSlinger Spawn": 2, "gunslingerspawn": 1}, "Gunslinger Spawn"),
    ({"What If": 20, "What If?": 1}, "What If?"),
    ({"What If Secret Wars": 1, "What If... Secret Wars": 1, "What If… Secret Wars": 1}, "What If... Secret Wars"),
    ({"What If…? Venom": 3, "What If... Venom": 2, "What If… Venom": 1}, "What If...? Venom"),
    ({"Fantastic Four - Behold... Galactus": 1, "Fantastic Four - Behold... Galactus!": 1},
     "Fantastic Four - Behold... Galactus!"),
    ({"Biker Mice from Mars": 8, "Biker Mice From Mars": 4}, "Biker Mice from Mars"),
    ({"Deadpool Vs. Carnage": 4, "Deadpool vs. Carnage": 1}, "Deadpool vs. Carnage"),
    ({"Avengers by Jason Aaron": 10, "Avengers By Jason Aaron": 1}, "Avengers by Jason Aaron"),
    ({"Ultimate Daredevil and Elektra": 5, "Ultimate Daredevil & Elektra": 3}, "Ultimate Daredevil & Elektra"),
    ({"Carnage, U.S.A": 5, "Carnage USA": 1}, "Carnage, U.S.A."),
    ({"Nick Fury, Agent of SHIELD Classic": 2, "Nick Fury, Agent of S.H.I.E.L.D. Classic": 1},
     "Nick Fury, Agent of S.H.I.E.L.D. Classic"),
    ({"Ms Marvel - The New Mutant": 1, "Ms. Marvel: The New Mutant": 1}, "Ms. Marvel: The New Mutant"),
    ({"Transformers Galaxies": 7, "Transformers - Galaxies": 1, "Transformers: Galaxies": 1}, "Transformers: Galaxies"),
    ({"Thor God of Thunder": 11, "Thor - God of Thunder": 4}, "Thor: God of Thunder"),
    ({"Black Widow The Things They Say About Her": 6, "Black Widow - The Things They Say About Her": 2},
     "Black Widow - The Things They Say About Her"),
    ({"Doctor Strange Sorcerer Supreme": 15, "Doctor Strange - Sorcerer Supreme": 10,
      "Doctor Strange: Sorcerer Supreme": 2}, "Doctor Strange, Sorcerer Supreme"),
    ({"Lobo - Unbound": 6, "Lobo Unbound": 6}, "Lobo Unbound"),
    ({"Transformers ‘84: Secrets and Lies": 4, "Transformers '84: Secrets and Lies": 1},
     "Transformers '84: Secrets and Lies"),
    ({"Deadpool & Cable Modern Era Epic Collection": 1, "Deadpool and Cable - Modern Era Epic Collection": 1},
     "Deadpool & Cable Modern Era Epic Collection"),
    ({"Marvel Masterworks - Captain America": 9, "Marvel Masterworks: Captain America": 2},
     "Marvel Masterworks: Captain America"),
    ({"Captain America - Theater Of War - The Complete Collection": 1,
      "Captain America: Theater of War: The Complete Collection": 1},
     "Captain America: Theater of War: The Complete Collection"),
]


@pytest.mark.parametrize("variants, expected", GROUPS)
def test_the_key_gets_one_name(variants, expected):
    choice = resolve(Counter(variants))
    assert choice is not None and choice.name == expected
    assert series_key(choice.name) == series_key(next(iter(variants)))  # never another series


def test_normalize_never_changes_the_key():
    names = [n for variants, _ in GROUPS for n in variants] + [
        "Dr. Strange", "Dr Doom", "Star Wars: Dr. Aphra", "Agents of Shield", "Spider-Man - Deadpool 001",
        "Marvel Verse - Thor", "Mighty Marvel Masterworks - The Amazing Spider-Man", "DC Finest - Batman",
        "Marvel Versus Capcom", "Spider-Manhunt", "Batmanlobotomy", "Marvel Masterworks"]
    for name in names:
        assert series_key(normalize(name)) == series_key(name), name


def test_style_never_picks_squashed_or_lowercase_and_keeps_title_marks():
    assert resolve(Counter({"kingspawn": 50, "King Spawn": 1})).name == "King Spawn"
    assert resolve(Counter({"transformers micromasters": 9, "Transformers Micromasters": 1})).name \
        == "Transformers Micromasters"
    assert resolve(Counter({"Quantum and Woody": 5, "Quantum and Woody!": 2})).name == "Quantum and Woody!"
    # small words lower except the first word and the first after a separator
    assert resolve(Counter({"Iron Man - The End": 1, "Iron Man the End": 1})).name == "Iron Man - The End"
    assert series_names._case_errors("Lobo: A Contract on Gawd") == 0
    assert series_names._case_errors("Lobo: A Contract On Gawd") == 1
    assert series_names._case_errors("ROM vs. Transformers: Shining Armor") == 0


def test_casing_rules_are_for_english_names_only():
    """"28 dni później" is Polish; the English title case made it "28 Dni później"."""
    polish = Counter({"28 Dni później": 3, "28 dni później": 2})
    assert resolve(polish, languages=["pl"]).name == "28 Dni później"  # the most common spelling
    assert resolve(Counter({"28 Dni później": 2, "28 dni później": 3}), languages=["pl"]).name == "28 dni później"
    assert resolve(Counter({"28 Dni później": 2, "28 dni później": 3})).name == "28 dni później"  # unknown, not ASCII
    # a tie (one file each): sentence case, not the alphabetical order
    assert resolve(Counter({"28 Dni później": 1, "28 dni później": 1}), languages=["pl"]).name == "28 dni później"
    assert resolve(Counter({"28 Dni później": 1, "28 dni później": 1})).name == "28 dni później"
    assert resolve(Counter({"Biker Mice From Mars": 4, "Biker Mice from Mars": 1}), languages=["en"]).name \
        == "Biker Mice from Mars"
    assert resolve(Counter({"Biker Mice From Mars": 4, "Biker Mice from Mars": 1}), languages=["pl", "en"]).name \
        == "Biker Mice from Mars"  # an English copy: English casing
    assert resolve(Counter({"Biker Mice From Mars": 4, "Biker Mice from Mars": 1}), languages=["de"]).name \
        == "Biker Mice From Mars"
    # separators and squashed spellings still count in every language
    assert resolve(Counter({"kajko i kokosz": 1, "kajkoikokosz": 5}), languages=["pl"]).name == "kajko i kokosz"
    assert series_names.english([], ["King Spawn"]) and not series_names.english([], ["Kajko i Kokosz: Złote"])


def test_the_library_list_keeps_a_polish_spelling(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        a = _series(db, lib, "29 dni później", 2020, 2)
        b = _series(db, lib, "29 Dni później", 2021, 1, folder="29 dni b")
        for c in db.scalars(select(Comic).where(Comic.series_id.in_([a.id, b.id]))):
            c.language = "pl"
        db.flush()
        plan = series_names.library_plan(db)
        mine = {r["id"]: r["to"] for r in plan["renames"] if r["id"] in (a.id, b.id)}
        assert mine == {b.id: "29 dni później"}


def test_a_tie_is_the_most_common_spelling():
    choice = resolve(Counter({"Punisher": 6, "The Punisher": 5}))
    assert (choice.name, choice.why) == ("Punisher", COMMON)


def test_priorities():
    variants = Counter({"Daredevil - Dark Nights": 8, "Daredevil: Dark Nights": 1})
    assert resolve(variants).why == STYLE
    # the owner's name wins over everything, as he wrote it
    assert resolve(variants, owner=["Daredevil - DARK NIGHTS"]).name == "Daredevil - DARK NIGHTS"
    assert resolve(variants, owner=["Daredevil - DARK NIGHTS"]).why == OWNER
    # the dictionary over ComicVine, ComicVine over the library and style
    thor = Counter({"Thor God of Thunder": 20})
    assert resolve(thor, cv=["Thor God Of Thunder"]).why == DICTIONARY
    assert resolve(variants, cv=["Daredevil - Dark nights"], library=["Daredevil: Dark Nights"]).why == COMICVINE
    # a ComicVine name of another key is no spelling of this one
    assert resolve(variants, cv=["Daredevil"]).why == STYLE
    # the Dump follows the library series' name (the library's own spelling is tidied by the owner's click)
    choice = resolve(Counter({"Guardians of the Galaxy": 30}), library=["Guardians Of The Galaxy"])
    assert (choice.name, choice.why) == ("Guardians Of The Galaxy", LIBRARY)
    # ... unless it is squashed or all lowercase
    choice = resolve(Counter({"Ghost Rider - The Road To Damnation": 1}), library=["Ghostrider - The Road To Damnation"])
    assert choice.name == "Ghost Rider - The Road To Damnation"


def test_different_titles_of_one_key():
    assert other_title("W.E.B. of Spider-Man", "Web of Spider-Man")
    assert not other_title("Carnage, U.S.A.", "Carnage USA")
    assert not other_title("Nick Fury, Agent of S.H.I.E.L.D.", "Nick Fury, Agent of SHIELD")


# --- the dictionary --------------------------------------------------------------------------------------------

def test_dictionary_entries_are_their_own_canonical_names():
    for name in series_dictionary.CANONICAL:
        assert normalize(name) == name, name
        assert resolve(Counter({name.lower(): 3})).name == name
    assert len({series_key(n) for n in series_dictionary.CANONICAL}) == len(series_dictionary.CANONICAL)


def test_doctor_aliases():
    for name in series_dictionary.DOCTOR_NAMES:
        assert series_key(f"Dr. {name}") == series_key(f"Doctor {name}") == series_key(f"Dr {name}")
        assert normalize(f"Dr. {name}: Something") == f"Doctor {name}: Something"
    assert series_key("Star Wars: Dr. Aphra") == series_key("Star Wars: Doctor Aphra")
    # only before the known names, as whole words
    assert series_key("Dr. Who") == "drwho"
    assert series_key("Dr. Strangelove") == "drstrangelove"
    assert plain_key("Dr. Strange") == "drstrange"


def test_team_ups_take_a_slash():
    assert normalize("Spider-Man-Deadpool") == "Spider-Man/Deadpool"
    assert normalize("Spider-Man - Deadpool") == "Spider-Man/Deadpool"
    assert normalize("Spider-Man/Deadpool Modern Era Epic Collection") == "Spider-Man/Deadpool Modern Era Epic Collection"
    assert normalize("Spider-Man Deadpool Modern Era Epic Collection") == "Spider-Man/Deadpool Modern Era Epic Collection"
    assert normalize("Ghost Rider - Blaze - Spirits of Vengeance") == "Ghost Rider/Blaze: Spirits of Vengeance"
    assert normalize("Ghost Rider - Blaze of Glory") == "Ghost Rider - Blaze of Glory"  # not the team-up
    assert normalize("Batman") == "Batman"
    assert normalize("Marvel Versus Capcom") == "Marvel Versus Capcom"


def test_lines_and_acronyms():
    assert normalize("Marvel-Verse - Guardians of the Galaxy") == "Marvel-Verse: Guardians of the Galaxy"
    assert normalize("Marvel Masterworks - The Incredible Hulk") == "Marvel Masterworks: The Incredible Hulk"
    assert normalize("Mighty Marvel Masterworks - Doctor Strange") == "Mighty Marvel Masterworks: Doctor Strange"
    assert normalize("Agents of Shield") == "Agents of S.H.I.E.L.D."
    assert normalize("The Shield") == "The Shield"  # another publisher's hero
    assert tidy_punctuation("Doctor Strange - - The Oath") == "Doctor Strange - The Oath"
    assert tidy_punctuation("What If… Venom") == "What If... Venom"


# --- collection lines in the parser ----------------------------------------------------------------------------

LINES = [
    ("Zqnauts Epic Collection: The Original Marvel Years - They Came From Under The Sea (Zqnauts",
     ("Zqnauts Epic Collection: The Original Marvel Years", None, "They Came From Under The Sea")),
    ("Zor Epic Collection: The Original Marvel Years", ("Zor Epic Collection: The Original Marvel Years", None, None)),
    ("Grey Heron Modern Era Epic Collection 03: Turmoil", ("Grey Heron Modern Era Epic Collection", "3", "Turmoil")),
    ("Tinsmith Epic Collection 22: Age of Rust", ("Tinsmith Epic Collection", "22", "Age of Rust")),
    ("Thor Epic Collection - To Wake The Golem", ("Thor Epic Collection", None, "To Wake The Golem")),
    ("Guardsmen Epic Collection 02: Enter: The Mindmen", ("Guardsmen Epic Collection", "2", "Enter: The Mindmen")),
    ("Spider-Man/Deadpool Modern Era Epic Collection 02: 'Til Dusk Do Us...",
     ("Spider-Man/Deadpool Modern Era Epic Collection", "2", "'Til Dusk Do Us...")),
    ("Deadpool and Cable - Modern Era Epic Collection", ("Deadpool and Cable Modern Era Epic Collection", None, None)),
    ("Mighty Marvel Masterworks: The Amazing Spider-Man - The Clock Maker",
     ("Mighty Marvel Masterworks: The Amazing Spider-Man", None, "The Clock Maker")),
    ("Marvel Masterworks - The Invincible Iron Man", ("Marvel Masterworks: The Invincible Iron Man", None, None)),
    ("DC Finest: Batman: Grey Skies", ("DC Finest: Batman", None, "Grey Skies")),
    # not a collection line
    ("Miles Morales Spider-Man - Harbor's Finest - Infinity Comic",
     ("Miles Morales Spider-Man - Harbor's Finest - Infinity Comic", None, None)),
    ("Epic Collection", ("Epic Collection", None, None)),
]


@pytest.mark.parametrize("name, expected", LINES)
def test_collection_lines(name, expected):
    assert split_collection_line(name) == expected


def test_epic_and_modern_era_stay_two_series():
    assert series_key(split_collection_line("Duskwatch Epic Collection: Into The Fire")[0]) \
        != series_key(split_collection_line("Duskwatch Modern Era Epic Collection: Overlord")[0])


def test_the_file_name_parser_splits_lines():
    p = parse_filename("Thor Epic Collection - The God Of Thunder (2020) (Digital).cbz")
    assert (p.series, p.title, p.year) == ("Thor Epic Collection", "The God Of Thunder", 2020)
    p = parse_filename("Major Liberty Modern Era Epic Collection 02: Death Of The Dream (2023).cbz")
    assert (p.series, p.number, p.title) == ("Major Liberty Modern Era Epic Collection", "2", "Death Of The Dream")
    p = parse_filename("Mighty Marvel Masterworks - The Amazing Spider-Man v02 - The Clock Maker (2022).cbz")
    assert (p.series, p.number, p.title) == ("Mighty Marvel Masterworks: The Amazing Spider-Man", "2", "The Clock Maker")
    p = parse_filename("Grey Heron Modern Era Epic Collection 03 - Turmoil (2023).cbz")  # as before 0.52
    assert (p.series, p.number, p.title) == ("Grey Heron Modern Era Epic Collection", "3", "Turmoil")


def test_comicvine_names_lose_the_volume_subtitle():
    assert clean_cv_series("Night Courier Epic Collection: The Trial of Max Corder") == "Night Courier Epic Collection"
    assert clean_cv_series("All-New Night Couriers by Jonathan Mark Example Omnibus") == \
        "All-New Night Couriers by Jonathan Mark Example"


# --- the Dump --------------------------------------------------------------------------------------------------

def _dump(libs, name: str):  # noqa: F811
    return make_cbz(libs / "Dump" / name)


def _proposed(db, comic) -> OrganizeItem:
    item = organizer.propose(db, comic)
    db.flush()
    return item


def test_the_dump_gives_one_frame_one_name(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, _dump(libs, "Spider-Man-Deadpool 001 (2016).cbz"))
        b = import_file(db, _dump(libs, "Spider-Man - Deadpool 002 (2016).cbz"))
        c = import_file(db, _dump(libs, "Spider-Man Deadpool 003 (2016).cbz"))
        for comic in (a, b, c):
            _proposed(db, comic)
        names = {_proposed(db, comic).series for comic in (a, b, c)}  # the second pass sees every file
        assert names == {"Spider-Man/Deadpool"}
        groups = organizer.dump_group_keys(db, [(db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == x.id)), x)
                                                for x in (a, b, c)])
        assert len(set(groups.values())) == 1


def test_the_dump_splits_a_leaked_line_name_of_an_older_scan(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, _dump(libs, "Leakline Epic Collection v01 (2020).cbz"))
        comic.series_name, comic.title, comic.number = "Leakline Epic Collection - The First One", None, None
        item = _proposed(db, comic)
        assert (item.series, item.title) == ("Leakline Epic Collection", "The First One")


def test_the_dump_never_renames_over_the_owners_edit(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, _dump(libs, "Ownerfix - Dark Nights 001 (1990).cbz"))
        b = import_file(db, _dump(libs, "Ownerfix: Dark Nights 002 (1990).cbz"))
        item_a, item_b = _proposed(db, a), _proposed(db, b)
        organizer.update_item(db, item_a, {"series": "Ownerfix - DARK nights"})
        db.flush()
        assert _proposed(db, a).series == "Ownerfix - DARK nights"
        # its frame follows the owner's spelling, not the style rules
        assert _proposed(db, b).series == "Ownerfix - DARK nights"
        # a file of the key in another frame (another language) takes the owner's spelling too
        c = import_file(db, _dump(libs, "Ownerfix: Dark Nights 001 (1990) (PL).cbz"))
        c.language = "pl"
        a.language = b.language = "en"
        assert _proposed(db, c).series == "Ownerfix - DARK nights"


def test_the_dump_keeps_a_name_the_owner_typed_on_the_comic(libs):  # noqa: F811
    from app.services.library import lock

    with session_scope() as db:
        a = import_file(db, _dump(libs, "Typedname - Reborn 001 (2010).cbz"))
        b = import_file(db, _dump(libs, "Typedname: Reborn 002 (2010).cbz"))
        _proposed(db, b)
        lock(a, "series_name")
        assert _proposed(db, a).series == "Typedname - Reborn"


def test_the_dump_follows_the_owners_library_name(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        owned = import_file(db, make_cbz(Path(lib.path) / "Pinname" / "Pinname - Rapture 001 (2011).cbz"))
        assign_series(db, owned, lib)
        db.flush()
        series = db.get(Series, owned.series_id)
        series.name, series.name_locked, series.name_locked_by = "Pinname -- RAPTURE", True, LOCK_OWNER
        dump = import_file(db, _dump(libs, "Pinname: Rapture 002 (2011).cbz"))
        assert _proposed(db, dump).series == "Pinname -- RAPTURE"


def test_the_dump_takes_the_comicvine_name(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, _dump(libs, "Cvname - The Hand 001 (2012).cbz"))
        a.cv_volume_id = 987001
        db.add(CvCache(key=volume_cache_key(987001), payload=json.dumps({"id": 987001, "name": "Cvname: The Hand"})))
        db.flush()
        item = _proposed(db, a)
        assert item.series == "Cvname: The Hand"


def test_doctor_frames_meet(libs):  # noqa: F811
    with session_scope() as db:
        a = import_file(db, _dump(libs, "Dr. Strange 001 (1974).cbz"))
        b = import_file(db, _dump(libs, "Doctor Strange 002 (1974).cbz"))
        ia, ib = _proposed(db, a), _proposed(db, b)
        assert ia.series_key == ib.series_key == "doctorstrange"
        assert {_proposed(db, a).series, _proposed(db, b).series} == {"Doctor Strange"}


def test_a_book_frame_is_left_alone(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Books52", path=str(libs / "Books52"), kind="book")
        db.add(lib)
        db.flush()
        comic = import_file(db, _dump(libs, "Bookish - a tale 001 (2010).cbz"))
        item = OrganizeItem(comic_id=comic.id, library_id=lib.id, series="bookish - a tale")
        assert series_names.dump_name(db, item, comic, "bookish - a tale") is None
        db.delete(lib)


# --- the library -----------------------------------------------------------------------------------------------

_ROWS = itertools.count(1)


def _series(db, lib, name, year, files=1, *, folder=None):
    comics = []
    for i in range(files):
        comic = import_file(db, make_cbz(Path(lib.path) / (folder or name.replace("/", "-").replace(":", ""))
                                          / f"{name.replace('/', '-').replace(':', '')} {i + 1:03d} ({year}).cbz"))
        comics.append(comic)
    series = Series(library_id=lib.id, key=series_key(name) + f"@t{year}-{next(_ROWS)}", name=name, year=year)
    db.add(series)
    db.flush()
    for comic in comics:
        comic.series_id = series.id
    db.flush()
    return series


def test_tidy_series_names_proposes_and_applies(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _comics_lib(db)
        a = _series(db, lib, "Tidyrun - Beast Wars", 2001, 3)
        b = _series(db, lib, "Tidyrun: Beast Wars", 2005, 1, folder="tidyrun b")
        pinned = _series(db, lib, "Tidypin - Lost Light", 2016, 2)
        other = _series(db, lib, "Tidypin: Lost Light", 2019, 1, folder="tidypin b")
        pinned.name_locked, pinned.name_locked_by = True, LOCK_MERGE
        dump = import_file(db, _dump(libs, "Tidyrun - Beast Wars 009 (2005).cbz"))
        organizer.propose(db, dump)
        db.flush()
        dump_id = dump.id
        ids = {"a": a.id, "b": b.id, "pinned": pinned.id, "other": other.id}
    client = _admin_client(app)
    plan = client.get("/api/admin/series-names", headers=H).json()
    mine = {r["id"]: r for r in plan["renames"] if r["id"] in ids.values()}
    assert mine[ids["a"]]["to"] == "Tidyrun: Beast Wars" and mine[ids["a"]]["why"] == STYLE
    assert ids["b"] not in mine
    assert ids["pinned"] not in mine  # the owner's merge keeps its name ...
    assert mine[ids["other"]]["to"] == "Tidypin - Lost Light" and mine[ids["other"]]["why"] == OWNER  # ... for all
    res = client.post("/api/admin/series-names/apply", headers=H, json={"items": [
        {"series_id": ids["a"], "name": "Tidyrun: Beast Wars"},
        {"series_id": ids["other"], "name": "Something else"}]}).json()
    assert res == {"applied": [ids["a"]], "skipped": [ids["other"]]}
    # the Dump files of the renamed series' key get a proposal pass at once (it takes the library's name)
    with session_scope() as db:
        assert series_names.dump_ids_of(db, {series_key("Tidyrun: Beast Wars")}) == [dump_id]
        job = db.scalar(select(Job).where(Job.type == "dump_analyze").order_by(Job.id.desc()))
        assert job is not None and dump_id in json.loads(job.params_json)["comic_ids"]
    with session_scope() as db:
        renamed = db.get(Series, ids["a"])
        assert renamed.name == "Tidyrun: Beast Wars" and not renamed.name_locked  # a spelling, not a pin
        assert db.get(Series, ids["pinned"]).name == "Tidypin - Lost Light"


def test_tidy_series_names_proposes_merges_never_does_them(libs):  # noqa: F811
    from app.main import app

    with session_scope() as db:
        lib = _comics_lib(db)
        one = _series(db, lib, "Samerun Saga", 2016, 2)
        two = _series(db, lib, "Samerun - Saga", 2016, 1, folder="samerun b")
        line = _series(db, lib, "Mergeline Epic Collection", 2020, 2)
        leak = _series(db, lib, "Mergeline Epic Collection - To Wake The Golem", 2021, 1)
        ids = {"one": one.id, "two": two.id, "line": line.id, "leak": leak.id}
        db.flush()
    client = _admin_client(app)
    plan = client.get("/api/admin/series-names", headers=H).json()
    same = [m for m in plan["merges"] if m["why"] == "same_run" and m["target"]["id"] in (ids["one"], ids["two"])]
    # the series already named as the key is named stays (no rename after the merge)
    assert len(same) == 1 and same[0]["target"]["id"] == ids["two"] and same[0]["name"] == "Samerun - Saga"
    assert [s["id"] for s in same[0]["sources"]] == [ids["one"]]
    lines = [m for m in plan["merges"] if m["why"] == "line" and m["target"]["id"] == ids["line"]]
    assert [s["id"] for s in lines[0]["sources"]] == [ids["leak"]] and lines[0]["title"] == "To Wake The Golem"
    with session_scope() as db:  # nothing merged
        assert db.get(Series, ids["two"]) is not None and db.get(Series, ids["leak"]) is not None


def test_two_titles_of_one_key_are_kept(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        _series(db, lib, "W.E.B. of Keeptest", 2021, 1)
        _series(db, lib, "Web of Keeptest", 1985, 3)
        plan = series_names.library_plan(db)
        assert not [r for r in plan["renames"] if "Keeptest" in r["name"]]
        assert [k for k in plan["kept"] if k["reason"] == "other_title" and "Web of Keeptest" in k["names"]]


# --- the migration of stored "Dr." keys ------------------------------------------------------------------------

def test_the_doctor_key_migration(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        comic = import_file(db, make_cbz(Path(lib.path) / "Drmig" / "Dr. Octopus 001 (2004).cbz"))
        series = Series(library_id=lib.id, key="droctopus@2004", name="Dr. Octopus", year=2004)
        db.add(series)
        db.flush()
        comic.series_id = series.id
        db.flush()
        cleanup_empty_series(db)  # the series the scan made under the new key: as before 0.52, only the old one
        renamed = Series(library_id=lib.id, key="droctopusoldname", name="Dr. Octopus: Out of Reach", year=2004)
        db.add(renamed)
        db.flush()
        dump = import_file(db, _dump(libs, "Dr. Octopus 002 (2004).cbz"))
        item = _proposed(db, dump)
        db.flush()
        ids = (series.id, renamed.id, item.id)
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE organize_items SET series = 'Dr. Octopus', series_key = 'droctopus' WHERE id = :id"), {"id": ids[2]})
    migrations.run(get_engine())
    migrations.run(get_engine())  # idempotent
    with session_scope() as db:
        assert db.get(Series, ids[0]).key == "doctoroctopus@2004"
        assert db.get(Series, ids[1]).key == "droctopusoldname"  # a renamed series keeps its key
        assert db.get(OrganizeItem, ids[2]).series_key == "doctoroctopus"
        comic = import_file(db, make_cbz(Path(_comics_lib(db).path) / "Drmig" / "Doctor Octopus 003 (2004).cbz"))
        assign_series(db, comic, _comics_lib(db))
        assert comic.series_id == ids[0]  # a new file of the name finds its series again


def test_a_library_comic_keeps_its_unsplit_series_on_a_rescan(libs):  # noqa: F811
    """No automatic move between series: Tidy series names proposes the merge instead."""
    from app.services import scanner

    with session_scope() as db:
        lib = _comics_lib(db)
        path = make_cbz(Path(lib.path) / "Keepleak" / "Keepleak Epic Collection - The Old Days (2019).cbz")
        comic = import_file(db, path)
        comic.series_name = "Keepleak Epic Collection - The Old Days"  # as a version before 0.52 stored it
        comic.series_id = None
        assign_series(db, comic, lib)
        db.flush()
        series_id = comic.series_id
        assert db.get(Series, series_id).key == series_key("Keepleak Epic Collection - The Old Days")
        scanner.process_file(db, lib, path, path.stat(), force=True)
        assign_series(db, comic, lib)
        db.flush()
        assert comic.series_name == "Keepleak Epic Collection - The Old Days" and comic.series_id == series_id
        # a new file of the line is filed under the line's name
        new = import_file(db, make_cbz(Path(lib.path) / "Keepleak" / "Keepleak Epic Collection - New Days (2021).cbz"))
        assert (new.series_name, new.title) == ("Keepleak Epic Collection", "New Days")
