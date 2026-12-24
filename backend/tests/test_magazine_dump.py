"""Magazines in the Dump: a known title decides at the scan, whatever folder the file is in; what argues with it; the
AI's "magazine" uses the title in the name; no collected-issues OCR for a magazine; the special / regular issue switch
on the card. Invented files; "Retro Gamer" and "CHIP" stand for a title that is always a magazine and one that is
not."""


from pathlib import Path

import pytest
from fastapi import HTTPException

from app import jobs, settings_store
from app.api.manage import _item_dict
from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import data_lists, dump_kind_check, magazines, organizer
from app.services import kind_evidence as ke
from tests.test_file_safety_0_26 import _books_lib
from tests.test_magazines import _dump, _edited, _mag_lib, _pdf
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _fresh_lists():
    data_lists.invalidate()
    yield
    data_lists.invalidate()


def _comics(db) -> Library:
    from sqlalchemy import select

    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


# --- the scan and the proposal -----------------------------------------------------------------------------------

def test_a_bookazine_of_many_pages_is_an_issue_from_the_first_read(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        comic = import_file(db, _pdf(libs / "Dump" / "Retro Gamer The Book of Hedgehogs - 7th Edition, 2019.pdf", 80))
        # before any proposal: no collected edition, no ComicVine
        assert (comic.format, comic.collected_status, comic.meta_status) == ("issue", "na", "skipped")
        item = organizer.propose(db, comic)
        assert item.library_id == mags.id
        assert (item.series, item.title, item.year, item.number) == ("Retro Gamer", "The Book of Hedgehogs", 2019, None)
        assert comic.special and comic.edition == "7th Edition"
        assert item.dest_path.endswith(
            "Retro Gamer/Specials/Retro Gamer - The Book of Hedgehogs, 7th Edition (2019).pdf")


@pytest.mark.parametrize("folder", ["", "Books", "Comics"])
def test_an_always_title_is_a_magazine_in_every_folder(libs, folder):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        _, item = _dump(db, make_cbz(libs / "Dump" / folder / "Retro_Gamer_UK_187_2018.cbz", 80))
        assert item.library_id == mags.id and (item.series, item.number, item.year) == ("Retro Gamer", "187", 2018)


def test_a_title_that_is_not_always_one_stays_in_the_comics_folder(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        _, item = _dump(db, make_cbz(libs / "Dump" / "Comics" / "CHIP 012 (2019).cbz"))
        assert item.library_id != mags.id


def test_a_title_of_the_magazines_library_is_known(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        _, item = _dump(db, _pdf(libs / "Dump" / "Books" / "Zz Moto Weekly Extra 2022.pdf"))
        assert item.library_id != mags.id
        db.add(Series(library_id=mags.id, name="Zz Moto Weekly", key="zz moto weekly"))
        db.add(Series(library_id=mags.id, name="Zz Hero Tales", key="zz hero tales"))
        db.add(Series(library_id=_comics(db).id, name="Zz Hero Tales", key="zz hero tales"))
        db.flush()
        magazines.forget_titles(db)
        # not a name a comic has too (the shared test database may hold the magazines of other modules)
        known = {k.title for k in magazines.library_titles(db)}
        assert "Zz Moto Weekly" in known and "Zz Hero Tales" not in known
        comic = db.get(Comic, item.comic_id)
        item = organizer.propose(db, comic)
        assert item.library_id == mags.id and (item.series, item.title, item.year) == ("Zz Moto Weekly", "Extra", 2022)
        # a special filed as a series of its own is no title: the next one goes under its magazine
        db.add(Series(library_id=mags.id, name="Zz Moto Weekly Extra", key="zz moto weekly extra"))
        db.flush()
        magazines.forget_titles(db)
        assert organizer.propose(db, comic).series == "Zz Moto Weekly"


@pytest.mark.parametrize("name", ["Zz Example World 05.2021.pdf", "Zz Example World nr 7 2021.pdf",
                                  "Zz Example Monthly - March 2021.pdf"])
def test_a_name_of_an_unknown_title_only_asks(libs, name):  # noqa: F811
    """The chip "Magazine?" and nothing else: the file goes where it went, and is read as what it was."""
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        books = _books_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Books" / name, shade=140))
        assert item.library_id == books.id and magazines.MAYBE in _edited(item)
        assert _item_dict(item, comic, db)["magazine"] is None and not magazines.hinted(db, item)
        # "It is a magazine": the title, the number and the date are read from the name at once
        organizer.update_item(db, item, {"library_id": mags.id})
        assert item.library_id == mags.id and item.year == 2021 and item.number in ("5", "7", "3")
        assert item.series.startswith("Zz Example ") and not item.series.endswith("1")
        assert magazines.MAYBE not in _edited(item) and _item_dict(item, comic, db)["magazine"]["hint"] is False
        # another library after all: no chip any more, the user has answered
        organizer.update_item(db, item, {"library_id": books.id})
        assert item.library_id == books.id and not _edited(item) & {magazines.MAYBE, magazines.HINT}


def test_an_issn_lets_the_name_of_an_unknown_title_decide(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        books = _books_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Books" / "Zz Example Herald nr 8 2021.pdf", shade=141))
        assert item.library_id == books.id
        ke.store(comic, issn="1234-5679")
        assert organizer.propose(db, comic).library_id == mags.id and magazines.HINT in _edited(item)
        assert (item.series, item.number, item.year) == ("Zz Example Herald", "8", 2021)
        comic.isbn = "9780000000019"  # a book of a numbered series has both
        assert organizer.propose(db, comic).library_id == books.id and magazines.MAYBE in _edited(item)


def test_a_special_of_an_unknown_title_is_offered_on_the_card(libs):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Offer World Sonderheft 2021.pdf", shade=142))
        assert (item.series, item.year, comic.special) == ("Zz Offer World Sonderheft", 2021, False)
        assert _item_dict(item, comic, db)["magazine"]["parent"] == "Zz Offer World"
        magazines.set_special(db, comic, True)
        assert (item.series, item.title, item.number, comic.special) == ("Zz Offer World", "Sonderheft", None, True)
        assert _item_dict(item, comic, db)["magazine"]["parent"] is None
        magazines.set_special(db, comic, False)
        assert (item.series, item.title) == ("Zz Offer World Sonderheft", None)


def test_a_special_of_a_title_in_the_library_joins_it_alone(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        db.add(Series(library_id=mags.id, name="Zz Offer Welt", key="zz offer welt"))
        db.flush()
        magazines.forget_titles(db)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "Zz Offer Welt Sonderheft 2021.pdf", shade=143))
        assert (item.series, item.title, item.year, comic.special) == ("Zz Offer Welt", "Sonderheft", 2021, True)


def test_a_publisher_glued_to_the_title_is_the_issues_publisher(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(magazines, "_listed_publisher", lambda word: "Zz Wydawca" if word == "wydawca" else None)
    with session_scope() as db:
        _mag_lib(db, libs)
        _, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "wydawca-autoswiat-2017_03.pdf", shade=144))
        assert (item.series, item.number, item.publisher) == ("Auto Świat", "3", "Zz Wydawca")
        _, item = _dump(db, _pdf(libs / "Dump" / "Books" / "autoswiat-wydawca-2017_04.pdf", shade=145))
        assert (item.series, item.number, item.publisher) == ("Auto Świat", "4", "Zz Wydawca")
        _, item = _dump(db, _pdf(libs / "Dump" / "Magazines" / "nieznany-autobild-2017_05.pdf", shade=146))
        assert (item.series, item.number) == ("Auto Bild", "5") and not item.publisher


def test_two_editions_of_a_bookazine_are_two_files(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        places = []
        for n, name in enumerate(("Retro Gamer The Zz Book - 3rd Edition, 2021", "Retro Gamer The Zz Book - 4th Edition, 2021")):
            _, item = _dump(db, _pdf(libs / "Dump" / f"{name}.pdf", shade=147 + n))
            places.append(Path(item.dest_path).name)
        assert places == ["Retro Gamer - The Zz Book, 3rd Edition (2021).pdf", "Retro Gamer - The Zz Book, 4th Edition (2021).pdf"]
        guess = magazines._layout_guess(mags, Path(mags.path) / "Retro Gamer" / "Specials" / places[0])
        assert (guess.topic, guess.edition, guess.year, guess.special) == ("The Zz Book", "3rd Edition", 2021, True)


def test_a_site_tag_is_no_title_of_a_proposal(libs):  # noqa: F811
    with session_scope() as db:
        comic, item = _dump(db, _pdf(libs / "Dump" / "Zz Hero 003 (2019).pdf", title="downmagaz.net"))
        assert item.title is None and "downmagaz" not in (item.series or "")


# --- who argues with whom -----------------------------------------------------------------------------------------

def _votes(monkeypatch, isbn_kind):
    monkeypatch.setattr("app.services.text_pdf.catalog_kind", lambda db, isbn: isbn_kind if isbn else None)


def test_an_isbn_record_of_a_book_argues_with_a_name_but_not_with_an_always_title(libs, monkeypatch):  # noqa: F811
    _votes(monkeypatch, "book")
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        always, item = _dump(db, _pdf(libs / "Dump" / "Retro Gamer The 16-Bit Book [2016].pdf", shade=190))
        always.isbn = "9780000000019"
        assert organizer.propose(db, always).library_id == mags.id and item.year == 2016
        isbn = next(v for v in ke.votes(db, always) if v.source == "isbn")
        assert isbn.strength == ke.WEAK and ke.decide(db, always).kind == "magazine"

        other, item = _dump(db, _pdf(libs / "Dump" / "CHIP 12.pdf", shade=180))
        assert item.library_id == mags.id and ke.decide(db, other).kind == "magazine"
        other.isbn = "9780000000026"
        assert organizer.propose(db, other).library_id != mags.id and ke.decide(db, other).kind == "book"


def test_two_hints_of_a_periodical_decide_and_one_does_not(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Zz Garden Letters.pdf"))
        assert item.library_id != mags.id
        ke.store(comic, issn="1234-5679")
        assert [v.reason for v in ke.magazine_votes(comic, libs / "Dump" / "x.pdf")] == [ke.ISSN]
        assert ke.decide(db, comic).kind is None
        comic.publisher_name = "Future Publishing"
        decision = ke.decide(db, comic)
        assert decision.kind == "magazine" and decision.certainty == 1
        assert organizer.propose(db, comic).library_id == mags.id and comic.issn == "1234-5679"
        comic.isbn = "9780000000019"  # a book of a numbered series has both
        assert ke.ISSN not in [v.reason for v in ke.magazine_votes(comic, libs / "Dump" / "x.pdf")]


def test_the_ai_answer_uses_the_title_in_the_name(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Bajtek Wspomnienia 2020.pdf"))
        assert item.library_id != mags.id
        ke.store(comic, ai={"kind": "magazine", "confidence": 0.95})
        item = organizer.propose(db, comic)
        assert item.library_id == mags.id
        assert (item.series, item.title, item.year, comic.special) == ("Bajtek", "Wspomnienia", 2020, True)


# --- no comic analysis for a magazine ------------------------------------------------------------------------------

def test_the_ocr_waits_for_the_kind(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        db.query(Comic).filter_by(collected_status="pending").update({"collected_status": "na"})  # other tests' files
        comic = import_file(db, make_cbz(libs / "Dump" / "Zz Hero v01 (2019).cbz", 120))
        assert comic.collected_status == "pending"
        assert not jobs.collected_ready(db)  # no proposal yet
        item = organizer.propose(db, comic)
        db.flush()
        assert jobs.collected_ready(db)
        # a PDF the AI will still be asked about waits for the answer
        monkeypatch.setattr(dump_kind_check, "ai_mode", lambda db: "always")
        assert not jobs.collected_ready(db)
        comic.kind_checked = True
        db.flush()
        assert jobs.collected_ready(db)
        # the user sends it to Magazines: nothing to look for; back in Comics: again
        item.library_id = _mag_lib(db, libs).id
        organizer.refresh_destination(db, item)
        db.flush()
        assert comic.collected_status == "na" and comic.format == "issue" and not jobs.collected_ready(db)
        item.library_id = _comics(db).id
        organizer.refresh_destination(db, item)
        db.flush()
        assert comic.format == item.format == "tpb" and comic.collected_status == "pending"
        assert comic.meta_status == "pending" and magazines.SETTLED not in _edited(item)
        db.rollback()


def test_an_old_failed_ocr_status_is_cleared_once(libs):  # noqa: F811
    with session_scope() as db:
        mags = _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Retro Gamer 40 Pixel Heroes.pdf"))
        organizer.apply_item(db, item)
        comic.collected_status = "failed"
        waiting, _ = _dump(db, _pdf(libs / "Dump" / "CHIP 11.pdf", shade=150))
        waiting.collected_status = "failed"
        hero = import_file(db, make_cbz(libs / "Dump" / "Zz Hero v02 (2019).cbz", 120))
        hero.collected_status = "failed"
        db.flush()
        assert magazines.clear_collected(db) == [comic.id] and comic.library_id == mags.id
        assert (comic.collected_status, waiting.collected_status, hero.collected_status) == ("na", "na", "failed")


# --- the switch on the card ----------------------------------------------------------------------------------------

def test_the_card_switches_between_special_and_issue(libs):  # noqa: F811
    with session_scope() as db:
        _mag_lib(db, libs)
        comic, item = _dump(db, _pdf(libs / "Dump" / "Retro Gamer 187 Pocket Years (2018).pdf"))
        assert comic.special and item.title == "187 Pocket Years" and magazines.switchable(db, comic)
        magazines.set_special(db, comic, False)
        assert (item.number, item.title, comic.special) == ("187", "Pocket Years", False)
        assert item.dest_path.endswith("Retro Gamer/2018/Retro Gamer 187 (2018).pdf")
        magazines.set_special(db, comic, True)
        assert (item.number, item.title, comic.special) == (None, "187 Pocket Years", True)
        assert "/Specials/" in item.dest_path
        hero, _ = _dump(db, make_cbz(libs / "Dump" / "Zz Hero 001 (2019).cbz"))
        with pytest.raises(ValueError):
            magazines.set_special(db, hero, True)


# --- the setting ----------------------------------------------------------------------------------------------------

def test_the_users_titles_are_checked_and_shown():
    from app.api import admin

    with session_scope() as db:
        with pytest.raises(HTTPException):
            admin.save_settings({"extra_magazine_titles": {"a": 1}}, db)
        db.rollback()
    with session_scope() as db:
        admin.save_settings({"extra_magazine_titles": "Zz Pixel\nZz Pixel\n"}, db)
        assert settings_store.get_setting(db, "extra_magazine_titles") == ["Zz Pixel"]
        db.rollback()
    assert "Retro Gamer" in admin.shipped_lists()["extra_magazine_titles"]


@pytest.mark.parametrize("data, message", [
    ({"titles": [{"title": "Zz", "special": True}]}, "entry 1"),
    ({"titles": [{"title": "Zz"}, {"title": "zz"}]}, "twice"),
    ({"titles": [{"title": "Zz"}], "codes": {"zz": "Other"}}, "code 'zz'"),
])
def test_the_title_file_is_checked(data, message):
    spec = data_lists.SPECS["magazine_titles"]
    with pytest.raises(data_lists.DataFileError, match=message):
        data_lists._parse(spec, {"_about": "x", "codes": {}, "publishers": []} | data)


