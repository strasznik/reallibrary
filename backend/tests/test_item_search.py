"""One search for every place that asks: the library page and Home, OPDS, MCP and the dialogs that pick an item or a
series (services/item_search.py). The rows come from the database, follow every commit, and stay within the libraries
the user may see. How words match: tests/test_search_index.py. Made-up names."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update

from app.db import session_scope
from app.models import Comic, Library, Series
from app.services import item_search, trash
from app.services.library import assign_series
from tests.test_fast_accept import H, _admin_client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_mcp import _key, call, data, mcp_on  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)
from tests.test_v0_44_runs import _comics_lib
from tests.test_v0_70_browse_no_disk import touched  # noqa: F401 (fixture)

NAME = "Zzfind Hollowmere"


def _add(db, lib, rel, series, number=None, **fields) -> Comic:
    c = import_file(db, make_cbz(Path(lib.path) / rel))
    c.series_name, c.title = series, fields.pop("title", None)
    c.number, c.number_value = (str(number), float(number)) if number is not None else (None, None)
    for key, value in fields.items():
        setattr(c, key, value)
    assign_series(db, c, lib)
    db.flush()
    return c


@pytest.fixture(scope="module")
def shelf(libs):  # noqa: F811
    """A series of three issues, a second series whose book title and people are searched, a book with an ISBN."""
    with session_scope() as db:
        comics, books = _comics_lib(db), _books_lib(db, libs)
        ids = {}
        for n in (1, 2, 10):
            ids[f"issue{n}"] = _add(db, comics, f"Zzfind/{NAME} {n:03d}.cbz", NAME, n, format="issue", year=2001 + n,
                                    creators_json='{"writer": ["Zofia Quillmora"], "penciller": ["Åke Ståhl"]}').id
        ids["saga"] = _add(db, comics, "Zzfind/Zzfind Other 001.cbz", "Zzfind Embers", 1, format="tpb", year=1999,
                           title="Return to Zzhollow").id
        ids["book"] = _add(db, books, "Zzfind/zzfind-guide.cbz", "100% Zzfind Guide: C++ & Rust",
                           title="100% Zzfind Guide: C++ & Rust",
                           format="book", year=2015, isbn="9781234567897", publisher_name="Zzfind_Press").id
        db.flush()
        ids["series"], ids["other"] = db.get(Comic, ids["issue1"]).series_id, db.get(Comic, ids["saga"]).series_id
    yield ids
    with session_scope() as db:
        db.execute(delete(Comic).where(Comic.id.in_([v for k, v in ids.items() if k not in ("series", "other")])))
        db.execute(delete(Series).where(Series.id.in_([ids["series"], ids["other"]])))


def _items(text_, libraries=None, **kw):
    with session_scope() as db:
        return list(item_search.find(db, text_, libraries, **kw).items)


def test_words_of_any_field_find_the_item(shelf):
    issues = [shelf["issue1"], shelf["issue2"], shelf["issue10"]]
    assert _items("hollowmere quillmora") == issues
    assert _items("stahl hollowmere 2") == [shelf["issue2"]]
    assert _items("hollowmere 2003") == [shelf["issue2"]] and _items("zzfind hollowmere tom 10") == [shelf["issue10"]]
    assert _items("zzfind rust") == [shelf["book"]] and _items("zzfind press guide") == [shelf["book"]]
    assert _items("quillmora writer") == _items("penciller stahl") == []  # the names of the roles are no words of it


def test_an_isbn_finds_its_book_with_or_without_hyphens(shelf):
    for isbn in ("9781234567897", "978-1-234-56789-7"):
        assert _items(isbn)[0] == shelf["book"]


def test_signs_are_plain_text(shelf):
    assert _items("100% zzfind") == [shelf["book"]] and _items("") == _items(None) == []
    assert shelf["book"] in _items("%") and shelf["issue1"] not in _items("%")  # a title with the sign, not every one
    assert not {shelf["issue1"], shelf["saga"], shelf["book"]}.intersection(_items("_"))
    with session_scope() as db:
        odd = _add(db, _comics_lib(db), "Zzfind/odd 1.cbz", "???", 1).id
    try:
        assert odd in _items("???") and odd in _items(" ??? ") and shelf["book"] not in _items("???")
    finally:
        with session_scope() as db:
            db.delete(db.get(Comic, odd))
    assert odd not in _items("???")


def test_the_answer_follows_every_commit(shelf):
    item = shelf["saga"]
    assert _items("zzhollow") == [item]
    with session_scope() as db:
        db.get(Comic, item).title = "Zzmeadow"
        db.flush()
        with session_scope() as other:  # not committed yet: nobody else sees it
            assert item_search.find(other, "zzhollow").items == (item,)
    assert _items("zzhollow") == [] and _items("zzmeadow") == [item]
    with session_scope() as db:  # a renamed series: its items are found by the new name
        db.get(Series, shelf["other"]).name = "Zzfind Cinders"
    assert item in _items("cinders") and item in _items("embers")  # the item's own series text is still the old one
    with session_scope() as db:  # a statement on many rows
        db.execute(update(Comic).where(Comic.id == item).values(title="Zzbrook", series_name="Zzfind Cinders"))
    assert _items("zzbrook") == [item] and _items("zzmeadow") == _items("zzfind embers") == []
    with session_scope() as db:  # a text statement
        db.execute(text("UPDATE comics SET title = 'Zzpond' WHERE id = :id"), {"id": item})
    assert _items("zzpond") == [item]
    with session_scope() as db:
        db.get(Comic, item).missing = True
    assert _items("zzpond") == []
    with session_scope() as db:
        c = db.get(Comic, item)
        c.missing, c.title = False, "Return to Zzhollow"
        db.get(Series, shelf["other"]).name = c.series_name = "Zzfind Embers"
    assert _items("zzhollow embers") == [item]


def test_what_is_rolled_back_changes_nothing(shelf):
    before = _items("zzhollow")
    with pytest.raises(RuntimeError), session_scope() as db:
        db.get(Comic, shelf["saga"]).title = "Zzgone"
        db.flush()
        raise RuntimeError
    assert _items("zzhollow") == before and _items("zzgone") == []


def test_an_item_in_the_trash_and_a_deleted_one_are_not_found(shelf, libs):  # noqa: F811
    with session_scope() as db:
        gone = _add(db, _comics_lib(db), "Zzfind/Zzfind Zzvanish 001.cbz", "Zzfind Zzvanish", 1).id
    assert _items("zzvanish") == [gone]
    with session_scope() as db:
        item = trash.move_to_trash(db, db.get(Comic, gone)).id
    client = _admin_client(_app())
    assert client.get("/api/comics", params={"q": "zzvanish"}, headers=H).json()["total"] == 0
    with session_scope() as db:
        trash.restore_item(db, db.get(trash.TrashItem, item))
    assert _items("zzvanish") == [gone]
    with session_scope() as db:
        db.delete(db.get(Comic, gone))
    assert _items("zzvanish") == []


def test_a_write_past_the_session_events_is_seen(shelf):
    """New and removed rows show in the count; another edit shows once the index is older than its time limit."""
    from app.db import get_engine

    _items("zzhollow")
    with get_engine().begin() as con:
        con.execute(update(Comic.__table__).where(Comic.__table__.c.id == shelf["saga"]).values(title="Zzbehind"))
    try:
        item_search._kept.read_at -= item_search.TTL + 1
        assert _items("zzbehind") == [shelf["saga"]]
    finally:
        with session_scope() as db:
            db.get(Comic, shelf["saga"]).title = "Return to Zzhollow"
    item_search.forget()  # a restored backup
    assert _items("zzhollow") == [shelf["saga"]]


def test_only_what_changed_is_read_again(shelf, monkeypatch):
    _items("zzhollow")
    put = []
    real = item_search.WordIndex.put
    monkeypatch.setattr(item_search.WordIndex, "put", lambda self, item: (put.append(item.id), real(self, item))[1])
    with session_scope() as db:
        db.get(Comic, shelf["issue1"]).summary = "Nothing a search looks at"
    _items("zzhollow")
    assert put == []
    with session_scope() as db:
        db.get(Comic, shelf["issue1"]).title = "One"
    _items("zzhollow")
    assert put == [shelf["issue1"]]
    with session_scope() as db:
        db.get(Comic, shelf["issue1"]).title = None
    item_search.forget()
    _items("zzhollow")
    assert put == [shelf["issue1"]] * 2  # every row compared, only the changed one read into the index


def _app():
    from app.main import app

    return app


def test_the_dump_and_a_switched_off_library_are_never_answered(shelf, libs):  # noqa: F811
    client = _admin_client(_app())
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump))
        off = Library(name="Zzfind Off", path=str(libs / "Zzfind Off"), kind="comic", sort_order=9, enabled=True)
        db.add(off)
        db.flush()
        Path(off.path).mkdir(parents=True, exist_ok=True)
        in_dump = _add(db, dump, "Zzfind Pile 001.cbz", "Zzfind Pile", 1).id
        in_off = _add(db, off, "Zzfind Pile 002.cbz", "Zzfind Pile", 2).id
        dump_id, off_id = dump.id, off.id
    try:
        assert _items("zzfind pile") == [in_off]
        with session_scope() as db:
            db.get(Library, off_id).enabled = False
        assert _items("zzfind pile") == []
        found = client.get("/api/comics", params={"q": "zzfind pile"}, headers=H).json()
        assert found["total"] == 0 and "similar" not in found
        listed = client.get("/api/comics", params={"q": "zzfind pile", "library_id": dump_id}, headers=H).json()
        assert [c["id"] for c in listed["items"]] == [in_dump]  # the Dump's own list searches the Dump
    finally:
        with session_scope() as db:
            db.execute(delete(Comic).where(Comic.id.in_([in_dump, in_off])))
            db.execute(delete(Series).where(Series.library_id == off_id))
            db.execute(delete(Library).where(Library.id == off_id))


def test_items_series_and_titles_of_the_api(shelf):
    client = _admin_client(_app())

    def ask(path, **params):
        res = client.get(path, params=params, headers=H)
        assert res.status_code == 200, res.text
        return res.json()

    found = ask("/api/comics", q="hollowmere quillmora", sort="relevance", limit=2, per_library=True)
    assert found["total"] == 3 and [c["id"] for c in found["items"]] == [shelf["issue1"], shelf["issue2"]]
    assert [x["count"] for x in found["libraries"]] == [3] and "similar" not in found
    page = ask("/api/comics", q="hollowmere quillmora", sort="relevance", limit=2, offset=2)
    assert [c["id"] for c in page["items"]] == [shelf["issue10"]]
    assert [c["id"] for c in ask("/api/comics", q="hollowmere", sort="release_desc")["items"]] == [
        shelf["issue10"], shelf["issue2"], shelf["issue1"]]  # another order over the same hits
    assert [s["id"] for s in ask("/api/series", q="quillmora", sort="relevance")] == [shelf["series"]]
    assert [s["id"] for s in ask("/api/series", q="return zzhollow")] == [shelf["other"]]
    assert [t["name"] for t in ask("/api/titles", q="hollowmere")] == [NAME]


def test_similar_items_only_when_asked_and_nothing_matches(shelf):
    client = _admin_client(_app())

    def ask(path, **params):
        return client.get(path, params=params, headers=H).json()

    assert ask("/api/comics", q="holowmere")["total"] == 0 and ask("/api/series", q="holowmere") == []
    found = ask("/api/comics", q="holowmere", similar=True, sort="relevance")
    assert found["similar"] is True and found["items"][0]["id"] == shelf["issue1"]
    series = ask("/api/series", q="holowmere", similar=True)
    assert [(s["id"], s["similar"]) for s in series] == [(shelf["series"], True)]
    assert all(t["similar"] for t in ask("/api/titles", q="holowmere", similar=True))
    exact = ask("/api/comics", q="hollowmere", similar=True)
    assert "similar" not in exact and all("similar" not in s for s in ask("/api/series", q="hollowmere", similar=True))
    # a list narrowed until nothing is left does not say that these are similar items
    assert "similar" not in ask("/api/comics", q="holowmere", similar=True, format="omnibus")


def test_opds_and_the_ai_tools_give_the_same_answer(shelf, mcp_on):  # noqa: F811
    key, opds = _key("zzfind-mcp", admin=True), _key("zzfind-opds", admin=True, scope="opds")
    with TestClient(_app()) as client:
        feed = client.get(f"/opds/key/{opds}/search", params={"q": "quillmora hollowmere"}).text
        at = [feed.index(f"/comics/{shelf[k]}/") for k in ("issue1", "issue2", "issue10")]
        assert at == sorted(at) and "similar" not in feed
        feed = client.get(f"/opds/key/{opds}/search", params={"q": "holowmere"}).text
        assert "similar items" in feed and f"/comics/{shelf['issue1']}/" in feed
        found = data(call(client, key, "search_items", {"query": "quillmora hollowmere", "limit": 2}))
        assert found["total"] == 3 and [i["id"] for i in found["items"]] == [shelf["issue1"], shelf["issue2"]]
        assert "similar" not in found
        assert data(call(client, key, "search_items", {"query": "holowmere"}))["similar"] is True
        assert data(call(client, key, "search_items", {"query": "zzfind", "year_from": 2014}))["items"][0]["id"] \
            == shelf["book"]
        rows = data(call(client, key, "list_series", {"query": "return zzhollow"}))["series"]
        assert [s["id"] for s in rows] == [shelf["other"]]


def test_the_dialogs_that_pick_use_it(shelf):
    client = _admin_client(_app())
    with session_scope() as db:
        books = db.scalar(select(Library).where(Library.kind == "book"))
        a = _add(db, books, "Zzfind/zzfind-copy.cbz", "Zzfind Guide, second", title="Zzfind Guide, second",
                 format="book").id
        extra = _add(db, _comics_lib(db), "Zzfind/Hollow Zzfind 001.cbz", "Hollowmere Annual Zzfind", 1).series_id
    try:
        res = client.get(f"/api/series/{shelf['other']}/merge-targets", params={"q": "zzfind hollowmere"}, headers=H)
        assert {shelf["series"], extra} <= {s["id"] for s in res.json()}  # the words in any order
        res = client.get(f"/api/comics/{shelf['book']}/book/candidates", params={"q": "second zzfind", "want": "books"},
                         headers=H)
        assert [c["id"] for c in res.json()] == [a]
    finally:
        with session_scope() as db:
            db.execute(delete(Comic).where(Comic.id == a))
            db.execute(delete(Comic).where(Comic.series_id == extra))
            db.execute(delete(Series).where(Series.id == extra))


def test_a_search_never_touches_the_library_files(shelf, touched):  # noqa: F811
    client = _admin_client(_app())
    with session_scope() as db:
        db.get(Comic, shelf["issue2"]).summary = "x"
    item_search.forget()
    del touched[:]
    for path in ("/api/comics", "/api/series", "/api/titles"):
        for q in ("hollowmere", "holowmere"):
            client.get(path, params={"q": q, "similar": True, "sort": "relevance"}, headers=H)
            assert not touched, touched[:1]


def test_a_file_with_a_range_is_found_by_every_number_of_it(shelf, libs):  # noqa: F811
    with session_scope() as db:
        c = _add(db, _comics_lib(db), "Zzfind/Zzfind Sluice c003-006.cbz", "Zzfind Sluice", 3)
        c.number_last = "6"
        ten = c.id
    try:
        assert [_items(f"sluice {n}") for n in (2, 3, 5, 6, 7)] == [[], [ten], [ten], [ten], []]
    finally:
        with session_scope() as db:
            db.delete(db.get(Comic, ten))
