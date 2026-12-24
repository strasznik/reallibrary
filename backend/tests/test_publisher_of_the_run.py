"""A new file in the Dump takes a publisher only from the same edition: the series (run) of its name it joins, in its
language and kind of library, and only when it names none itself; the AI's answers are kept per run and language; a
series of another kind of library never leads a file. Made-up names only; the AI is mocked."""

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import DumpPublisherAnswer, Library, OrganizeItem
from app.services import dump_publishers, organizer
from app.services.library import assign_series, get_or_create_publisher
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_43_dump_publishers import _run, asked, mock_ai  # noqa: F401 (fixture)


def _library(db, libs, kind: str) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == kind, Library.is_dump.is_(False)))
    if lib is None:
        lib = Library(name=kind.title() + "s", path=str(libs / (kind.title() + "s")), kind=kind, sort_order=5)
        db.add(lib)
        db.flush()
    return lib


def _shelf(db, libs, name: str, publisher: str, lang: str = "en", kind: str = "comic"):  # noqa: F811
    """A file already in a library, in the series its name gives."""
    from pathlib import Path

    lib = _library(db, libs, kind)
    folder = name.split()[0] if kind == "magazine" else publisher  # a magazine's folder is its title
    comic = import_file(db, make_cbz(Path(lib.path) / folder / name))
    comic.language, comic.publisher_name = lang, publisher
    assign_series(db, comic, lib)
    comic.series.publisher_id = get_or_create_publisher(db, publisher).id
    db.flush()
    return comic


def _waiting(db, libs, name: str, lang: str | None = "en", publisher: str | None = None):  # noqa: F811
    comic = import_file(db, make_cbz(libs / "Dump" / name))
    comic.language = lang
    if publisher:
        comic.publisher_name = publisher
    db.flush()
    return comic


@pytest.mark.parametrize("n, name, lang, own, expected", [
    (1, "Zqrun{n} 005 (1985).cbz", "en", None, "Zqold House"),  # the run it joins
    (2, "Zqrun{n} 001 (2019).cbz", "en", None, "Zqnew House"),
    (3, "Zqrun{n} 001 (2008).cbz", "en", None, ""),  # a run the library does not have
    (4, "Zqrun{n} 005 (1985).cbz", "pl", None, ""),  # a translation: another company's
    (5, "Zqrun{n} 005 (1985).cbz", None, None, "Zqold House"),  # no language yet, the run holds one
    (6, "Zqrun{n} 005 (1985).cbz", "en", "Zqown House", "Zqown House"),  # what the file says stays
])
def test_the_publisher_of_the_run_the_file_joins(libs, n, name, lang, own, expected):  # noqa: F811
    with session_scope() as db:
        for i in range(1, 5):
            _shelf(db, libs, f"Zqrun{n} {i:03d} (1984).cbz", "Zqold House")
        for i in range(2, 4):
            _shelf(db, libs, f"Zqrun{n} {i:03d} (2019).cbz", "Zqnew House")
        comic = _waiting(db, libs, name.format(n=n), lang, own)
        assert organizer.propose(db, comic).publisher == expected


def test_a_series_in_two_languages_gives_each_its_own_publisher(libs):  # noqa: F811
    with session_scope() as db:
        _shelf(db, libs, "Zqtwolang Vol. 01 (2015).cbz", "Zqenglish House")
        first = _shelf(db, libs, "Zqtwolang Vol. 02 (2016).cbz", "Zqenglish House")
        other = _shelf(db, libs, "Zqtwolang Vol. 03 (2016).cbz", "Zqpolish House", "pl")
        other.series_id = first.series_id
        first.series.publisher_id = get_or_create_publisher(db, "Zqenglish House").id
        db.flush()
        for vol, lang, expected in ((4, "en", "Zqenglish House"), (5, "pl", "Zqpolish House"), (6, None, "")):
            comic = _waiting(db, libs, f"Zqtwolang Vol. {vol:02d} (2017).cbz", lang)
            assert organizer.propose(db, comic).publisher == expected, lang


def test_a_file_that_names_its_publisher_keeps_it_unless_the_user_typed_one(libs):  # noqa: F811
    with session_scope() as db:
        a = _waiting(db, libs, "Zqtyped v01 (2015).cbz", publisher="Zqfirst House")
        b = _waiting(db, libs, "Zqtyped v02 (2015).cbz", publisher="Zqsecond House")
        ia, _ib = organizer.propose(db, a), organizer.propose(db, b)
        organizer.update_item(db, ia, {"library_id": _library(db, libs, "manga").id})  # an edit of something else
        assert organizer.propose(db, b).publisher == "Zqsecond House"
        organizer.update_item(db, ia, {"publisher": "Zqtyped House"})
        assert organizer.propose(db, b).publisher == "Zqtyped House"


def test_a_series_of_another_kind_of_library_does_not_lead(libs):  # noqa: F811
    with session_scope() as db:
        comics, magazines = _library(db, libs, "comic"), _library(db, libs, "magazine")
        for i in (1, 2, 3):
            _shelf(db, libs, f"Zqnova {i:03d} (2019).cbz", "Zqnova Media", kind="magazine")
        item = organizer.propose(db, _waiting(db, libs, "Zqnova 004 (2019).cbz"))  # a comic archive
        assert (item.library_id, item.publisher) == (comics.id, "")
        for i in (1, 2, 3):
            _shelf(db, libs, f"Zqorbit {i:03d} (2019).cbz", "Zqorbit House")
        issue = _shelf(db, libs, "Zqorbit 001 (2020).cbz", "Zqorbit Media", kind="magazine")
        assert issue.series.name == "Zqorbit"
        magazine = _waiting(db, libs, "Magazines/Zqorbit 004 (2019).cbz")
        assert organizer.propose(db, magazine).library_id == magazines.id
        db.rollback()  # no title may stay in Magazines for other tests of the shared database


def test_answers_are_kept_per_run_and_language(libs, mock_ai, monkeypatch):  # noqa: F811
    from tests import test_v0_43_dump_publishers as base

    monkeypatch.setitem(base.KNOWN, "Zqanswers", "Zqanswer House")
    with session_scope() as db:
        first = _waiting(db, libs, "Zqanswers 001 (1984).cbz")
        first.volume = 1984
        first_id = organizer.propose(db, first).id
    _run()
    assert asked(mock_ai, "Zqanswers")
    with session_scope() as db:
        assert db.get(OrganizeItem, first_id).publisher == "Zqanswer House"
        row = db.scalar(select(DumpPublisherAnswer).where(DumpPublisherAnswer.series == "Zqanswers"))
        assert (row.language, row.run_year) == ("en", 1984)
        # the same file again keeps it; a file of another run or language is another question
        assert organizer.propose(db, db.get(OrganizeItem, first_id).comic).publisher == "Zqanswer House"
        later = _waiting(db, libs, "Zqanswers 001 (2019).cbz")
        later.volume = 2019
        assert organizer.propose(db, later).publisher == ""
        assert organizer.propose(db, _waiting(db, libs, "Zqanswers 002 (1984) (PL).cbz", "pl")).publisher == ""
    mock_ai.clear()
    _run()
    entries = [e for call in mock_ai for e in call if e["series"] == "Zqanswers"]
    assert sorted((e["language"], e["year"]) for e in entries) == [("en", 2019), ("pl", 1984)]


def test_an_answer_without_a_language_stays_with_its_files(libs, mock_ai, monkeypatch):  # noqa: F811
    from tests import test_v0_43_dump_publishers as base

    monkeypatch.setitem(base.KNOWN, "Zqnolang", "Zqnolang House")
    with session_scope() as db:
        first_id = organizer.propose(db, _waiting(db, libs, "Zqnolang 001 (1984).cbz", None)).id
    _run()
    with session_scope() as db:
        item = db.get(OrganizeItem, first_id)
        assert organizer.propose(db, item.comic).publisher == "Zqnolang House"
        later = _waiting(db, libs, "Zqnolang 002 (1984).cbz", None)
        item.publisher = ""  # (its sibling would share it: only the kept answer counts here)
        db.flush()
        proposal = OrganizeItem(comic_id=later.id, library_id=item.library_id, series="Zqnolang", number="2",
                                year=1984, format=later.format, status="proposed")
        db.add(proposal)
        db.flush()
        assert dump_publishers.remembered(db, item, item.comic) is not None
        assert dump_publishers.remembered(db, proposal, later) is None
        first = item.comic
        first.language = later.language = "pl"  # detected: a new question
        assert dump_publishers.remembered(db, item, first) is None


def test_an_answer_of_an_older_version_serves_frames_of_one_numbering(libs):  # noqa: F811
    with session_scope() as db:
        comics = _library(db, libs, "comic")
        db.add(DumpPublisherAnswer(fingerprint=dump_publishers.fingerprint(comics.id, "zqoldanswer", "en"),
                                   library_id=comics.id, series_key="zqoldanswer", language="en",
                                   publisher="Zqolder House", source="ai:mock"))
        db.flush()
        volume = _waiting(db, libs, "Zqoldanswer Vol. 01 (TPB).cbz")
        assert organizer.propose(db, volume).publisher == "Zqolder House"
        issue = _waiting(db, libs, "Zqoldanswer 001 (2019).cbz")
        assert organizer.propose(db, issue).publisher == ""  # one run of perhaps several: asked for itself

