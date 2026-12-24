"""Shipped name-recognition lists (app/data/*.json, services/data_lists.py) and the per-install overlays on top:
the loader's checks, the merge, and every consumer using shipped + overlay."""

import json
import shutil
from pathlib import Path

import pytest
from fastapi import HTTPException

from app import settings_store
from app.db import session_scope
from app.models import Setting
from app.services import books, data_lists, dump_book_frames, filename_parser, magazines, tag_filter

ROOT = Path(__file__).resolve().parents[2]
SRC = "https://example.org/zq"  # the page that would confirm a made-up publisher


@pytest.fixture
def overlays():
    """Sets overlay settings for one test and takes them away after it."""
    keys: list[str] = []

    def put(key: str, value):
        keys.append(key)
        with session_scope() as db:
            settings_store.set_setting(db, key, value)
        data_lists.invalidate()

    yield put
    with session_scope() as db:
        for key in keys:
            row = db.get(Setting, key)
            if row is not None:
                db.delete(row)
    data_lists.invalidate()


def test_every_shipped_file_loads_and_explains_itself():
    data_lists.load_all()
    for name, spec in data_lists.SPECS.items():
        raw = json.loads((data_lists.DATA_DIR / spec.file).read_text(encoding="utf-8"))
        assert "pull request" in raw["_about"] and len(raw["_about"]) > 80, name
        assert data_lists.shipped(name), name
    assert len(data_lists.shipped("book_tags_en")) == len(data_lists.shipped("book_tags_pl")) == 20
    assert set(data_lists.OVERLAY_KEYS) <= set(settings_store._defaults())


def test_the_default_book_types_of_both_languages():
    en, pl = data_lists.shipped("book_types_en"), data_lists.shipped("book_types_pl")
    assert len(en) == len(pl) == 12  # the same types in the same order, one file per language
    assert (en[0], en[1], en[-1]) == ("Fiction", "IT", "Art and crafts")
    assert (pl[0], pl[1], pl[-1]) == ("Beletrystyka", "IT", "Sztuka i rękodzieło")
    from app.services import book_types

    for names in (en, pl):  # valid type names: one line, within the length limit, no repeats once folded
        assert all(book_types.clean_name(n) == n for n in names)
        assert len({book_types.fold(n) for n in names}) == len(names) <= book_types.MAX_TYPES
    # the setting itself is the install's list: no overlay
    assert data_lists.SPECS["book_types_en"].overlay is None and data_lists.overlay("book_types_pl") == ()
    assert data_lists.merged("book_types_pl") == pl


def test_the_image_ships_the_data_folder():
    assert data_lists.DATA_DIR == ROOT / "backend" / "app" / "data"
    assert "COPY backend/app ./app" in (ROOT / "Dockerfile").read_text()
    # ".dockerignore" patterns are relative to the context root: its "data" is the runtime folder, not app/data
    lines = set((ROOT / ".dockerignore").read_text().split())
    assert not lines & {"**/data", "backend/app/data", "backend/app", "**/*.json", "*.json", "backend/**/*.json"}


def _broken(tmp_path: Path, name: str, content: str) -> Path:
    folder = tmp_path / "data"
    shutil.copytree(data_lists.DATA_DIR, folder)
    (folder / data_lists.SPECS[name].file).write_text(content, encoding="utf-8")
    return folder


@pytest.mark.parametrize("name, content, message", [
    ("shop_suffixes", "{not json", "not readable JSON"),
    ("shop_suffixes", json.dumps({"items": ["a"]}), "'_about'"),
    ("tag_markers", json.dumps({"_about": "x", "items": ["A", "a"]}), "twice"),
    ("scan_words", json.dumps({"_about": "x", "items": ["ok", 3]}), "entry 2"),
    ("edition_words", json.dumps({"_about": "x", "collection": ["omnibus"]}), "'behind' must be a list"),
    ("genre_names", json.dumps({"_about": "x", "genres": [{"en": ["History"]}]}), "needs its names in each language"),
    ("source_tags", json.dumps({"_about": "x", "groups": [], "sites": [], "editions": [],
                                "patterns": [{"regex": "(", "meaning": "m"}]}), "regular expression"),
    ("source_tags", json.dumps({"_about": "x", "groups": []}), "'patterns' is missing"),
    ("publisher_aliases", json.dumps({"_about": "x", "items": {"Marvel": []}}), "'publishers' must be a list"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [
        {"source": SRC, "name": "Zq One", "aliases": ["Zq"]}, {"source": SRC, "name": "Zq Two", "aliases": ["ZQ."]}]}), "a spelling of 'Zq One'"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [
        {"source": SRC, "name": "Zq One"}, {"source": SRC, "name": "Zq Imprint", "parent": "Zq Nobody"}]}), "is not a publisher's name"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [
        {"source": SRC, "name": "Zq One", "parent": "Zq Two"}, {"source": SRC, "name": "Zq Two", "parent": "Zq One"}]}), "circle"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [{"source": SRC, "name": "Zq", "kinds": ["comic"]}]}), "'kinds'"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [{"source": SRC, "name": "Zq", "country": "usa"}]}), "'country'"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [{"source": SRC, "name": "Zq", "colour": 1}]}), "unknown field"),
    ("non_publishers", json.dumps({"_about": "x", "placeholders": ["Unknown"], "self_publishing": [],
                                   "shops": ["UNKNOWN!"]}), "the same name"),
    ("non_publishers", json.dumps({"_about": "x", "placeholders": []}), "'self_publishing' is missing"),
    ("publisher_aliases", json.dumps({"_about": "x", "publishers": [{"name": "Zq"}]}), "'source'"),
    ("volume_words", json.dumps({"_about": "x", "volume": ["vol"]}), "'volume' must be an object"),
    ("volume_words", json.dumps({"_about": "x", "volume": {"en": ["vol"]}, "chapter": {"en": ["ch"]},
                                 "ordinary": {"band": ["dash"]}}), "'band' is no volume or chapter word"),
    ("volume_words", json.dumps({"_about": "x", "volume": {"en": ["vol"]}, "chapter": {"en": ["ch"]},
                                 "ordinary": {"ch": ["end"]}}), "must be some of dash"),
    ("volume_words", json.dumps({"_about": "x", "volume": {"en": ["vol"]}, "chapter": {"en": ["ch"]},
                                 "ordinary": {}, "counters": {"ordinal": ["no"]}}), "single signs"),
    ("magazine_words", json.dumps({"_about": "x"}), "'languages' must be an object"),
    ("magazine_words", json.dumps({"_about": "x", "languages": {"xx": {"months": ["a"] * 11}}}), "twelve texts"),
    ("magazine_words", json.dumps({"_about": "x", "languages": {"xx": {"months": list("abcdefghijka")}}}), "already month 1"),
    ("magazine_words", json.dumps({"_about": "x", "languages": {"xx": {"months": list("abcdefghijkl"), "day": "x"}}}), "only the fields"),
    ("magazine_words", json.dumps({"_about": "x", "languages": {"xx": {"months": list("abcdefghijkl"), "seasons": ["x"]}}}), "one text of words"),
    ("languages", json.dumps({"_about": "x", "names": {"polish": ["pl"]}}), "two-letter language code"),
    ("languages", json.dumps({"_about": "x", "names": {"en": ["zq"], "pl": ["ZQ"]}}), "for 'en' and 'pl'"),
    ("number_words", json.dumps({"_about": "x", "units": ["book"], "numbers": ["one"]}), "'numbers' must be an object"),
    ("number_words", json.dumps({"_about": "x", "units": ["book"], "numbers": {"1": ["one"], "2": ["two", "ONE"]}}),
     "'one' has another meaning"),
])
def test_a_broken_file_stops_the_start_with_its_name(tmp_path, name, content, message):
    folder = _broken(tmp_path, name, content)
    with pytest.raises(data_lists.DataFileError) as exc:
        data_lists.load_all(folder)
    assert data_lists.SPECS[name].file in str(exc.value) and message in str(exc.value)
    data_lists.load_all()  # the real files again


def test_a_missing_file_is_named(tmp_path):
    folder = _broken(tmp_path, "scan_words", "{}")
    (folder / "scan_words.json").unlink()
    with pytest.raises(data_lists.DataFileError, match="scan_words.json: the file is missing"):
        data_lists.load_all(folder)
    data_lists.load_all()


def test_a_fresh_install_has_empty_overlays():
    with session_scope() as db:
        assert all(settings_store.get_setting(db, k) == [] for k in data_lists.OVERLAY_KEYS)
    for name in data_lists.SPECS:
        assert data_lists.overlay(name) == ()
    assert data_lists.merged("shop_suffixes") == data_lists.shipped("shop_suffixes")


def test_overlay_values_are_cleaned():
    assert data_lists.clean_overlay("extra_scan_words", " a \n\nb\nA\n") == ["a", "b"]
    assert data_lists.clean_overlay("extra_scan_words", None) == []
    with pytest.raises(ValueError):
        data_lists.clean_overlay("extra_scan_words", {"a": 1})
    with pytest.raises(ValueError):
        data_lists.clean_overlay("extra_scan_words", ["x" * 200])
    with pytest.raises(ValueError, match="Name to use"):
        data_lists.clean_overlay("extra_publisher_aliases", ["Marvel Comics"])
    assert data_lists.clean_overlay("extra_publisher_aliases", ["Example Press: Example Pr., ExPress"]) == \
        ["Example Press: Example Pr., ExPress"]


def test_the_settings_api_checks_and_stores_an_overlay():
    from app.api import admin

    with session_scope() as db:
        with pytest.raises(HTTPException) as exc:
            admin.save_settings({"extra_publisher_aliases": ["no colon"]}, db)
        assert exc.value.status_code == 400
        db.rollback()
    with session_scope() as db:
        admin.save_settings({"extra_scan_words": "zzripword\nzzripword\n"}, db)
        assert settings_store.get_setting(db, "extra_scan_words") == ["zzripword"]
        db.rollback()
    data_lists.invalidate()
    assert "extra_scan_words" in admin.shipped_lists() and "c2c" in admin.shipped_lists()["extra_scan_words"]


def test_shop_suffixes_shipped_and_added(overlays):
    assert books.read_slug("ksiazka-o-czyms-anna-nowak-helion")["shop"] == "helion"
    assert books.read_slug("ksiazka-o-czyms-anna-nowak-zzshop")["shop"] is None
    assert dump_book_frames.name_info("Some Title - zzshop.epub").norm != "some title"
    overlays("extra_shop_suffixes", ["zzshop"])
    assert books.read_slug("ksiazka-o-czyms-anna-nowak-zzshop")["shop"] == "zzshop"
    assert dump_book_frames.name_info("Some Title - zzshop.epub").norm == "some title"


def test_markers_and_scan_words_shipped_and_added(overlays):
    assert tag_filter.junk_reason("CVDBSKIP", "genre") == tag_filter.MARKER
    assert tag_filter.junk_reason("ZZMARK", "genre") is None
    assert tag_filter.junk_reason("example-hero-c2c") == tag_filter.NUMBERED
    assert tag_filter.junk_reason("example-hero-zzrip") is None
    overlays("extra_tag_markers", ["zzmark"])
    overlays("extra_scan_words", ["ZZRIP"])
    assert tag_filter.junk_reason("ZZMARK", "genre") == tag_filter.MARKER  # stored upper case
    assert tag_filter.junk_reason("example-hero-zzrip") == tag_filter.NUMBERED  # stored lower case


def test_stop_words_shipped_and_added(overlays):
    from app.services import autotag

    assert not autotag._usable("legends")  # a plain word is never a tag suggestion
    assert autotag._usable("zzword")
    overlays("extra_tag_stop_words", ["ZZWord"])
    assert not autotag._usable("zzword")


def test_source_tags_shipped_and_added(overlays):
    parse = filename_parser.parse_filename
    assert parse("Example Hero 001 (2020) (Someone-Novus).cbz").tags == []
    assert parse("Example Hero 001 (2020) (AI-Upscaled).cbz").tags == []
    assert parse("Example Hero 001 (2020) (Zzgroup).cbz").tags == ["Zzgroup"]
    overlays("extra_source_tags", ["Zzgroup"])
    assert parse("Example Hero 001 (2020) (Zzgroup).cbz").tags == []
    assert parse("Example Hero 001 (2020) (Someone-Zzgroup).cbz").tags == []
    # edition and content information is never dropped by the data file's rules
    table = data_lists.source_tags()
    assert table.is_edition("Fan Made") and not table.is_source("Fan Made")
    assert parse("Example Hero 001 (Fan Made).cbz").tags == ["Fan Made"]
    # a site outside brackets is not part of the series
    assert parse("Example Hero 004 (2021) getcomics.info.cbz").series == "Example Hero"
    # magazines take the data file's sites, never its groups (a magazine may be called "Empire")
    assert "getcomics" in magazines.site_tags() and "empire" not in magazines.site_tags()
    assert not magazines.is_site_tag("Empire")


def test_publisher_aliases_shipped_and_added(overlays):
    # the list is wired in (services/publisher_list.py); the overlay lines win for the spellings they name
    shipped = data_lists.publisher_aliases()
    assert "Marvel Comics" in shipped["Marvel"] and len(shipped) >= 10
    overlays("extra_publisher_aliases", ["Marvel: Zq Marvel Print", "Example Press: Ex Press"])
    merged = data_lists.publisher_aliases()
    assert merged["Marvel"][-1] == "Zq Marvel Print" and "Marvel Comics" in merged["Marvel"]
    assert merged["Example Press"] == ("Ex Press",)


def test_starter_book_tags_and_their_overlay(overlays):
    from app.services import book_tags

    assert book_tags.starter_tags()[:3] == ["Fantasy", "Science fiction", "Crime"]
    overlays("extra_book_tags", ["Zz Graphic memoir", "fantasy"])
    tags = book_tags.starter_tags()
    assert tags[-1] == "Zz Graphic memoir" and tags.count("Fantasy") == 1 and "fantasy" not in tags


def test_a_stored_overlay_the_checks_refuse_is_ignored(overlays):
    overlays("extra_scan_words", {"not": "a list"})
    assert data_lists.overlay("scan_words") == ()
    assert data_lists.merged("scan_words") == data_lists.shipped("scan_words")


@pytest.mark.parametrize("name", [
    "Example Hero 001 (2020) (c2c) (Someone-Empire).cbz",  # a family of groups as a whole word
    "Example Hero 001 (2020) (Someone-DCP).cbz",
    "Example Hero 001 (2020) (Minutemen-Someone).cbz",
    "Example Hero 001 (2020) (HQ) (1920px).cbz",  # quality markers
    "Example Manga v01 (Someone Scans).cbz",  # the naming convention of scanlation groups, no handle
    "Example Manga v01 (Someone Scanlations).cbz",
    "Example Book (Retail) (epub).epub",  # e-book source and format markers
    "Example Course 01 (1080p) (x265).mp4",  # video quality markers
    "Example Hero 001 (2020) mangadex.cbz",  # a site outside brackets
])
def test_source_tag_families_and_markers_are_no_tags(name):
    parsed = filename_parser.parse_filename(name)
    assert parsed.tags == [] and parsed.series.startswith("Example")


@pytest.mark.parametrize("edition", ["Director's Cut", "Fan Made", "Black and White", "Anniversary Edition",
                                     "Collector's Edition", "Uncensored"])
def test_edition_texts_are_never_stripped(edition):
    table = data_lists.source_tags()
    assert table.is_edition(edition) and not table.is_source(edition)
    assert filename_parser.parse_filename(f"Example Hero 001 ({edition}) (HQ).cbz").tags == [edition]
