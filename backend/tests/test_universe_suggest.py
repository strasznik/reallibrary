"""The book "Universe" field suggests values and a click shows the list: every book
Universe field (Dump card, Dump book frame, series editor of a Books series) asks GET /suggest/universe in a book
context and gets the library's universes first (book series, AI proposals, Dump cards), then the built-in book
universes it does not use yet, one entry per folded name, never the comic ones (Marvel, DC). A typed name that folds
to a built-in one takes the built-in spelling. Made-up names (prefix Zz118)."""

from sqlalchemy import select

from app.db import session_scope
from app.models import Library, Series
from app.services import book_universes
from app.services.dump_search import fold
from app.services.library import UNIVERSES
from tests.test_file_safety_0_26 import H, _admin, _books_lib
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_79_book_universes import _dump_book

COMIC_UNIVERSES = set(UNIVERSES.values())


def _book_series(db, libs, name: str, *, universe: str | None = None, universe_ai: str | None = None):  # noqa: F811
    books = _books_lib(db, libs)
    s = Series(name=name, key=fold(name).replace(" ", ""), library_id=books.id, universe=universe,
               universe_ai=universe_ai)
    db.add(s)
    db.flush()
    return s


def _check_book_list(names: list[str], library_first: list[str]):
    folded = [fold(n) for n in names]
    assert len(folded) == len(set(folded)), "one entry per folded name"
    assert not COMIC_UNIVERSES & set(names), "a book field never lists Marvel / DC"
    # the library's universes come before every built-in one it does not use
    first_builtin = min(i for i, n in enumerate(names) if n in book_universes.BUILT_IN
                        and fold(n) not in {fold(x) for x in library_first})
    for name in library_first:
        assert names.index(name) < first_builtin, name
    # then every built-in universe, by name
    tail = names[first_builtin:]
    assert tail == sorted(tail, key=fold)
    assert {fold(n) for n in book_universes.BUILT_IN} <= set(folded)


def test_built_in_names_fold_apart_and_are_clean():
    keys = [fold(n) for n in book_universes.BUILT_IN]
    assert len(keys) == len(set(keys))
    assert all(book_universes.clean(n) == n for n in book_universes.BUILT_IN)
    assert "Wiedźmin" in book_universes.BUILT_IN and "Metro 2033" in book_universes.BUILT_IN
    # one spelling per universe
    assert "Gwiezdne wojny" not in book_universes.BUILT_IN and "Star Wars" in book_universes.BUILT_IN


def test_books_library_lists_its_universes_then_built_in_ones(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        _book_series(db, libs, "Zz118 Tunnels A", universe="Zz118 Tunnels")
        _book_series(db, libs, "Zz118 Tunnels B", universe="Zz118 Tunnels")
        _book_series(db, libs, "Zz118 Proposed", universe_ai="Zz118 Proposed World")
        # the library already writes a built-in universe in its own spelling: listed once, in that spelling
        _book_series(db, libs, "Zz118 Witcher", universe="wiedzmin")
        books_id = _books_lib(db, libs).id
        db.commit()
    names = client.get(f"/api/suggest/universe?library_id={books_id}").json()
    _check_book_list(names, ["Zz118 Tunnels", "Zz118 Proposed World", "wiedzmin"])
    assert names.index("Zz118 Tunnels") < names.index("Zz118 Proposed World")  # most series first
    assert "Wiedźmin" not in names and names.count("wiedzmin") == 1


def test_dump_book_card_gets_the_book_list(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        books, _c, item = _dump_book(db, libs, "Zz118 Card", title="Zz118 Card Book")
        db.commit()
        item_id, books_id = item.id, books.id
        dump_id = db.scalar(select(Library.id).where(Library.is_dump.is_(True)))
    r = client.patch(f"/api/dump/items/{item_id}", json={"universe": "Zz118 Card World"}, headers=H)
    assert r.status_code in (200, 202), r.text
    # a book card's library is its target Books library (never the Dump's)
    assert r.json()["library_id"] == books_id
    names = client.get(f"/api/suggest/universe?library_id={books_id}").json()
    _check_book_list(names, ["Zz118 Card World"])
    # a card shown as a book before its library is a Books one (format "book", library unset or the Dump's):
    # the frontend asks with kind=book and gets the same list
    assert client.get("/api/suggest/universe?kind=book").json() == names
    assert client.get(f"/api/suggest/universe?library_id={dump_id}&kind=book").json() == names


def test_comic_contexts_keep_the_comic_list(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        comics_id = db.scalar(select(Library.id).where(Library.kind == "comic", Library.is_dump.is_(False)))
    for url in ("/api/suggest/universe", f"/api/suggest/universe?library_id={comics_id}"):
        names = client.get(url).json()
        assert COMIC_UNIVERSES <= set(names)
        assert "Śródziemie" not in names  # built-in book universes are for book fields only


def test_typed_name_takes_the_built_in_spelling(libs):  # noqa: F811
    client = _admin()
    with session_scope() as db:
        assert book_universes.canonical(db, "  swiat   DYSKU ") == "Świat Dysku"
        assert book_universes.canonical(db, "Zz118 Unknown World") == "Zz118 Unknown World"
        s = _book_series(db, libs, "Zz118 Discworld", universe_ai="Zz118 Ai Guess")
        books, _c, item = _dump_book(db, libs, "Zz118 Typed", title="Zz118 Typed Book")
        db.commit()
        series_id, item_id = s.id, item.id
    # the series editor of a Books series: the built-in spelling, the AI's proposal settled
    r = client.patch(f"/api/series/{series_id}", json={"universe": "srodziemie"}, headers=H)
    assert r.status_code == 200, r.text
    with session_scope() as db:
        s = db.get(Series, series_id)
        assert s.universe == "Śródziemie" and s.universe_ai is None
    # the Dump card
    r = client.patch(f"/api/dump/items/{item_id}", json={"universe": "star wars"}, headers=H)
    assert r.json()["universe"] == "Star Wars"
    # removing it from the series editor
    client.patch(f"/api/series/{series_id}", json={"universe": ""}, headers=H)
    with session_scope() as db:
        assert db.get(Series, series_id).universe is None
