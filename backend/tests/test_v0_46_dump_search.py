"""0.46: search and quick filters in the Dump. Whole frames, on the dump_cache snapshot
(a search never regroups), case and diacritics ignored, paged like the full list, its own ETag."""

import pytest
from sqlalchemy import select

from app import jobs
from app.api import manage
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem
from app.services import dump_cache, dump_search, organizer
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}


def test_fold_ignores_case_diacritics_and_punctuation():
    assert dump_search.fold("ŻÓŁĆ: Spider-Man_v01") == "zolc spider man v01"
    assert dump_search.fold("Gęślą jaźń") == "gesla jazn"
    q = dump_search.parse("  Żółć  zolc ", lang="")
    assert q.words == ("zolc",) and q.lang is None and q.active
    assert not dump_search.parse().active
    assert dump_search.parse(in_library="nonsense").in_library == ""


@pytest.fixture(scope="module")
def dump46(libs):  # noqa: F811
    """Dump files for this module (unique names: other modules' files share the Dump), each with a proposal."""
    made: dict[str, int] = {}
    with session_scope() as db:
        comics_lib = db.scalar(select(Library).where(Library.name == "Comics"))

        def add(key: str, rel: str, **item_values):
            comic = import_file(db, make_cbz(libs / "Dump" / rel))
            item = organizer.propose(db, comic)
            for name, value in item_values.items():
                if name == "language":
                    comic.language = value
                else:
                    setattr(item, name, value)
            db.flush()
            made[key] = comic.id

        add("zolc", "Żółć Q46 001 (2020).cbz")
        add("series", "q46 random scan 17.cbz", series="Kwiat Paproci Q46")
        add("publisher", "q46 other scan 18.cbz", publisher="Wydawnictwo Ślązak Q46")
        add("title", "q46 titled 19.cbz", title="Nocna Straż Q46")
        add("frame1", "Framed Saga Q46 001 (2021).cbz", series="Framed Saga Q46", library_id=comics_lib.id)
        add("frame2", "Framed Saga Q46 002 (2021).cbz", series="Framed Saga Q46", library_id=comics_lib.id,
            title="Unique Subtitle Q46")
        add("nopub", "Nopub Q46 001 (2020).cbz", publisher="")
        add("nodest", "Nodest Q46 001 (2020).cbz", dest_path="")
        add("polish", "Polski Q46 001 (2020).cbz", language="pl")
        add("hyphen", "Spider-Man Q46 001 (2020).cbz")  # 0.46 (s): the compact match
        for n in range(1, 4):
            add(f"page{n}", f"Pagetest{n} Q46 00{n} (2020).cbz")
        # a library comic and its Dump twin (same series, number, year: "The same issue is already in the library")
        import_file(db, make_cbz(libs / "Comics" / "Twin Saga Q46" / "Twin Saga Q46 001 (2020).cbz"))
        add("twin", "Twin Saga Q46 001 (2020).cbz")
        # a library series this Dump file joins on accept ("This collection is already in the library")
        import_file(db, make_cbz(libs / "Comics" / "Joined Saga Q46" / "Joined Saga Q46 001 (2020).cbz"))
        add("joins", "Joined Saga Q46 002 (2020).cbz")
    dump_cache.invalidate("test setup")
    return made


@pytest.fixture
def admin(monkeypatch):
    from app.main import app
    from tests.test_delete_tag import _client

    monkeypatch.setattr(manage, "INLINE_PROPOSALS", 0)  # every list sees the same Dump
    monkeypatch.setattr(jobs, "queue_dump_analysis", lambda *a, **kw: None)
    return _client(app, "search-admin-046", admin=True)


def _ids(res) -> set[int]:
    assert res.status_code == 200, res.text
    return {i["comic"]["id"] for i in res.json()["items"]}


def _get(admin, params: str):
    return admin.get(f"/api/dump?page=1&frames=500&{params}", headers=H)


@pytest.mark.parametrize("query,key", [
    ("zolc", "zolc"),  # the file name, without its diacritics
    ("ŻÓŁĆ q46", "zolc"),
    ("paproci", "series"),  # the proposed series
    ("slazak", "publisher"),  # the publisher
    ("nocna straz", "title"),  # the title
    ("random scan 17", "series"),  # the file name of a file whose series says something else
    ("spiderman q46", "hyphen"),  # 0.46 (s): "spiderman" also finds "Spider-Man"
    ("Spider-Man", "hyphen"),
    ("spider man", "hyphen"),
    ("nocnastraz", "title"),  # the compact form of a title
])
def test_search_by_file_name_series_publisher_and_title(admin, dump46, query, key):
    found = _ids(_get(admin, f"q={query}"))
    assert dump46[key] in found
    assert not ({v for k, v in dump46.items() if k != key and not k.startswith("frame")} & found)


def test_a_search_answers_whole_frames(admin, dump46):
    res = _get(admin, "q=unique subtitle")
    found = _ids(res)
    assert {dump46["frame1"], dump46["frame2"]} <= found  # only #2 has the title: the frame comes whole
    groups = {i["group"] for i in res.json()["items"] if i["comic"]["id"] in (dump46["frame1"], dump46["frame2"])}
    assert len(groups) == 1 and next(iter(groups))
    body = res.json()
    assert body["match"] == {"frames": 1, "files": 2}
    assert body["total"] >= len(dump46)  # the whole Dump, as before
    assert _get(admin, "").json()["match"] is None


def test_quick_filters(admin, dump46):
    nopub = _ids(_get(admin, "no_publisher=1"))
    assert dump46["nopub"] in nopub and dump46["publisher"] not in nopub
    noprop = _ids(_get(admin, "no_proposal=1"))
    assert dump46["nodest"] in noprop and dump46["nopub"] not in noprop
    polish = _ids(_get(admin, "lang=pl"))
    assert dump46["polish"] in polish and dump46["series"] not in polish
    unknown = _ids(_get(admin, "lang=none"))
    assert dump46["series"] in unknown and dump46["polish"] not in unknown
    body = _get(admin, "").json()
    assert {"code": "pl", "files": 1} in body["languages"] or any(
        lang["code"] == "pl" and lang["files"] >= 1 for lang in body["languages"])
    assert any(lang["code"] == "" for lang in body["languages"])


def test_in_library_filters(admin, dump46):
    whole = {i["comic"]["id"]: i for i in _get(admin, "q=q46").json()["items"]}
    assert whole[dump46["twin"]]["replace_candidate"] is not None  # what the card shows
    assert whole[dump46["joins"]]["existing_series"] is not None
    copies = _ids(_get(admin, "in_library=copy"))
    assert dump46["twin"] in copies and dump46["joins"] not in copies and dump46["zolc"] not in copies
    joins = _ids(_get(admin, "in_library=series"))
    assert dump46["joins"] in joins and dump46["zolc"] not in joins


def test_filters_combine_with_the_text(admin, dump46):
    assert _ids(_get(admin, "q=polski&lang=pl")) == {dump46["polish"]}
    assert _ids(_get(admin, "q=polski&lang=none")) == set()
    pl = _ids(_get(admin, "q=q46&lang=pl"))
    assert dump46["polish"] in pl and dump46["series"] not in pl
    assert _ids(_get(admin, "q=nopub&no_publisher=1")) == {dump46["nopub"]}
    assert _ids(_get(admin, "q=slazak&no_publisher=1")) == set()  # the only file with this publisher has one
    empty = _get(admin, "q=nothing-like-this-q46")
    assert empty.json()["items"] == [] and empty.json()["match"] == {"frames": 0, "files": 0}
    assert empty.json()["pages"] == 0


def test_paging_inside_the_results(admin, dump46):
    first = admin.get("/api/dump?page=1&frames=2&q=pagetest", headers=H).json()
    assert first["pages"] == 2 and first["match"] == {"frames": 3, "files": 3}
    second = admin.get("/api/dump?page=2&frames=2&q=pagetest", headers=H).json()
    pages = {i["comic"]["id"] for i in first["items"]}, {i["comic"]["id"] for i in second["items"]}
    assert len(pages[0]) == 2 and len(pages[1]) == 1 and not pages[0] & pages[1]
    assert pages[0] | pages[1] == {dump46["page1"], dump46["page2"], dump46["page3"]}
    # newest first, as the whole list
    assert [i["comic"]["id"] for i in first["items"]] == [dump46["page3"], dump46["page2"]]


def test_a_search_never_regroups_the_dump(admin, dump46, monkeypatch):
    _get(admin, "")  # the snapshot is made (and the search index on the first search)
    _get(admin, "q=warm")
    calls = []
    real = dump_cache.compute
    monkeypatch.setattr(dump_cache, "compute", lambda db: calls.append(1) or real(db))
    for params in ("q=zolc", "q=paproci&lang=pl", "no_publisher=1", "in_library=series", "in_library=copy",
                   "lang=none", "q=framed"):
        assert _get(admin, params).status_code == 200
    assert calls == []


def test_search_index_is_kept_with_the_snapshot(admin, dump46, monkeypatch):
    _get(admin, "q=zolc")
    built = []
    real = dump_search.build_index
    monkeypatch.setattr(dump_search, "build_index", lambda db, snap: built.append(1) or real(db, snap))
    _get(admin, "q=paproci")
    _get(admin, "q=slazak&no_publisher=1")
    assert built == []  # one index per snapshot
    with session_scope() as db:  # an edit makes a new snapshot: the index follows it
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == dump46["title"]))
        item.title = "Dzienna Straż Q46"
    assert dump46["title"] in _ids(_get(admin, "q=dzienna"))
    assert built == [1]
    with session_scope() as db:
        db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == dump46["title"])).title = "Nocna Straż Q46"


def test_etag_differs_per_query_and_repeats_answer_304(admin, dump46):
    a = _get(admin, "q=zolc")
    b = _get(admin, "q=paproci")
    c = _get(admin, "q=zolc&lang=pl")
    plain = _get(admin, "")
    tags = {r.headers["etag"] for r in (a, b, c, plain)}
    assert len(tags) == 4
    again = admin.get("/api/dump?page=1&frames=500&q=zolc", headers=H | {"If-None-Match": a.headers["etag"]})
    assert again.status_code == 304
    # another query with the first one's ETag: a full answer
    assert admin.get("/api/dump?page=1&frames=500&q=paproci",
                     headers=H | {"If-None-Match": a.headers["etag"]}).status_code == 200
    copy = _get(admin, "in_library=copy")
    assert admin.get("/api/dump?page=1&frames=500&in_library=copy",
                     headers=H | {"If-None-Match": copy.headers["etag"]}).status_code == 304


def test_dump_count_stays_the_total(admin, dump46):
    total = admin.get("/api/dump/count", headers=H).json()["count"]
    assert total == _get(admin, "q=zolc").json()["total"]
    assert total >= len(dump46)


def test_the_compact_match_stays_inside_one_field():
    """0.46 (s): spaces and punctuation are dropped per field, never across two (file name | series | ...)."""
    from types import SimpleNamespace

    from app.services.dump_search import Index, parse, search

    index = Index(text={1: "spider man 001 | spider man", 2: "spider | man"},
                  compact={1: "spiderman001|spiderman", 2: "spider|man"},
                  no_publisher=frozenset(), no_proposal=frozenset(), lang={1: "", 2: ""})
    snap = SimpleNamespace(ids=[1, 2], groups={}, _search={"index": index})
    assert search(None, snap, parse("spiderman")) == [1]
    assert search(None, snap, parse("spider man")) == [1, 2]  # the word match, as before
