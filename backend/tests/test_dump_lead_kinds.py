"""Which series of the libraries may lead a Dump file of the same name (``organizer.series_lead``): one of the file's own
family of kinds, never one of a kind a strong vote rules out, and a manga sibling in the Dump only by its own evidence
(services/organizer.py, services/kind_evidence.py ``denies``). Invented names."""

import pytest

from app.db import session_scope
from app.models import Series
from app.services import kind_evidence as ke, magazines, organizer
from tests.test_dump_kind_evidence import _forget_rows  # noqa: F401 (autouse fixture)
from tests.test_dump_kind_rules import _paper, _volume
from tests.test_dump_text_pdf import _kind, _novel, _propose
from tests.test_publisher_of_the_run import _library, _shelf
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)


def _file(libs, name: str):  # noqa: F811
    path = libs / "Dump" / name
    return _novel(path) if name.endswith(".pdf") else make_cbz(path)


@pytest.mark.parametrize("n, shelf, name, expected", [
    (1, "manga", "Zqlead{n} v05 (2019).cbz", "manga"),  # one family: the library knows better than "a comic archive"
    (2, "artbook", "Zqlead{n} v05 (2019).cbz", "artbook"),
    (3, "artbook", "Zqlead{n} 005 (2019).cbz", "comic"),  # never a numbered issue
    (4, "book", "Zqlead{n} 005 (2019).cbz", "comic"),
    (5, "comic", "The Art of Zqlead{n} (2019).cbz", "comic"),  # artbook by its words only
    (6, "comic", "Zqlead{n}.pdf", "book"), (7, "manga", "Zqlead{n}.pdf", "book"),  # the novel of the comic
])
def test_the_series_of_a_library_that_may_lead(libs, n, shelf, name, expected):  # noqa: F811
    name = name.format(n=n)
    series = name.split(" v05")[0].split(" 005")[0].split(" (2019)")[0].removesuffix(".pdf")
    with session_scope() as db:
        for kind in ("manga", "artbook", "magazine"):
            _library(db, libs, kind)
        for vol in (1, 2):
            _shelf(db, libs, f"{series} v{vol:02d} (2018).cbz", "Zqlead House", kind=shelf)
        _comic, item = _propose(db, _file(libs, name))
        assert _kind(db, item) == expected


@pytest.mark.parametrize("n, vote, expected", [
    (1, {"ai": {"kind": "comic", "confidence": 0.95}}, "comic"),
    (2, {"ai": {"kind": "comic", "confidence": 0.5}}, "manga"),  # unsure
    (3, {"comicvine": {"kind": "comic", "strong": True, "volume": 1, "name": "x"}}, "comic"),
    (4, {"comicvine": {"kind": "comic", "strong": False, "volume": 1, "name": "x"}}, "manga"),
])
def test_a_strong_vote_beats_a_manga_series_of_the_same_name(libs, n, vote, expected):  # noqa: F811
    with session_scope() as db:
        _library(db, libs, "manga")
        _shelf(db, libs, f"Zqvote{n} v01 (2018).cbz", "Zqvote House", kind="manga")
        comic, item = _propose(db, make_cbz(libs / "Dump" / f"Zqvote{n} 005 (2019).cbz"))
        assert _kind(db, item) == "manga"
        ke.store(comic, **vote)
        organizer.propose(db, comic)
        assert _kind(db, item) == expected


def test_a_manga_vote_beats_a_comics_series_of_the_same_name(libs):  # noqa: F811
    with session_scope() as db:
        _library(db, libs, "manga")
        _shelf(db, libs, "Zqvotem v01 (2018).cbz", "Zqvote House")
        comic, item = _propose(db, make_cbz(libs / "Dump" / "Zqvotem v05 (2019).cbz"))
        assert _kind(db, item) == "comic"
        ke.store(comic, ai={"kind": "manga", "confidence": 0.95})
        organizer.propose(db, comic)
        assert _kind(db, item) == "manga"


@pytest.mark.parametrize("n, volume, publisher", [(1, 990021, None), (2, None, "Zqsame House")])
def test_the_same_edition_stays_with_its_series_whatever_the_votes_say(libs, n, volume, publisher):  # noqa: F811
    """The user files this very series under Manga: its ComicVine volume or its publisher is the file's."""
    with session_scope() as db:
        _library(db, libs, "manga")
        filed = _shelf(db, libs, f"Zqsame{n} v01 (2018).cbz", "Zqsame House", kind="manga")
        filed.series.cv_volume_id = 990021
        comic, item = _propose(db, make_cbz(libs / "Dump" / f"Zqsame{n} v05 (2019).cbz"))
        comic.cv_volume_id, comic.publisher_name = volume, publisher
        ke.store(comic, ai={"kind": "comic", "confidence": 0.95})
        organizer.propose(db, comic)
        assert _kind(db, item) == "manga"


def test_a_comicvine_comic_with_a_mangas_grey_pages_follows_its_manga_series(libs):  # noqa: F811
    """ComicVine calls every volume of a house that is not known for manga a comic."""
    with session_scope() as db:
        _library(db, libs, "manga")
        _shelf(db, libs, "Zqgreylead v01 (2018).cbz", "Zqgrey House", kind="manga")
        comic, item = _propose(db, _volume(libs / "Dump" / "Zqgreylead v05 (2019).cbz", (120, 120, 120)))
        comic.cv_issue_id = 990022
        organizer.propose(db, comic)
        assert ke.decide(db, comic).kind == "comic" and _kind(db, item) == "manga"


def test_the_users_library_for_a_sibling_wins_over_votes(libs):  # noqa: F811
    with session_scope() as db:
        manga = _library(db, libs, "manga")
        _a, item_a = _propose(db, make_cbz(libs / "Dump" / "Zqpicked v01 (2019).cbz"))
        b, item_b = _propose(db, make_cbz(libs / "Dump" / "Zqpicked v02 (2019).cbz"))
        organizer.update_item(db, item_a, {"library_id": manga.id})
        ke.store(b, ai={"kind": "comic", "confidence": 0.95})
        organizer.propose(db, b)
        assert _kind(db, item_b) == "manga"


def test_a_manga_sibling_leads_only_by_its_own_evidence(libs):  # noqa: F811
    with session_scope() as db:
        _library(db, libs, "manga")
        a, item_a = _propose(db, make_cbz(libs / "Dump" / "Zqpair v01 (2019).cbz"))
        b, item_b = _propose(db, make_cbz(libs / "Dump" / "Zqpair v02 (2019).cbz"))
        ke.store(a, ai={"kind": "manga", "confidence": 0.95})
        organizer.propose(db, a)
        organizer.propose(db, b)
        assert _kind(db, item_a) == _kind(db, item_b) == "manga"
        assert b.reading_direction == "rtl"
        ke.store(a, ai={"kind": "comic", "confidence": 0.95})  # asked again: the two no longer hold each other there
        for comic in (a, b, a):
            organizer.propose(db, comic)
        assert _kind(db, item_a) == _kind(db, item_b) == "comic"
        assert a.reading_direction == b.reading_direction == "ltr"


def test_a_scan_named_like_a_magazine_of_the_library_is_its_issue(libs):  # noqa: F811
    """Recognised by the title of the Magazines library, not led by a series of another kind."""
    with session_scope() as db:
        db.add(Series(library_id=_library(db, libs, "magazine").id, name="Zqpaper Weekly", key="zqpaper weekly"))
        db.flush()
        magazines.forget_titles(db)  # one session keeps them for a moment
        _comic, item = _propose(db, _paper(libs / "Dump" / "Zqpaper Weekly 004 (2019).pdf", (240, 180, 40)))
        assert _kind(db, item) == "magazine" and item.series == "Zqpaper Weekly"
