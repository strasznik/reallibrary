"""The lists of the admin panel, the reading pages and the feeds ask the database a number of times that does not grow
with what they list. Made-up names only."""

import json
import xml.etree.ElementTree as ET

import pytest
from sqlalchemy import delete, select
from starlette.requests import Request

from app import settings_store
from app.api import admin, lists, opds, reading
from app.api import library as library_api
from app.db import session_scope
from app.models import (
    ApiKey, Audiobook, Comic, CvCache, Library, LibraryGrant, Publisher, PublisherFix, QueueItem, ReadProgress, Series, Tag,
    User, utcnow,
)
from app.services import (
    audiobook_links, book_titles, mcp_tools, publisher_names, reading_plans, series_fixes, series_names,
)
from app.services.comicvine import volume_cache_key
from tests.test_large_lists import MARK, _admin, _grows, _item, _series, lib, statements  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture
def reader():
    """A user who sees every library and one who sees a single one (``limit``)."""
    with session_scope() as db:
        user = User(username=f"{MARK.lower()}-reader", password_hash="x")
        db.add(user)
        db.flush()
        user_id = user.id
    yield user_id
    with session_scope() as db:
        db.execute(delete(LibraryGrant).where(LibraryGrant.user_id == user_id))
        db.delete(db.get(User, user_id))


WORDS = ["", "Amber", "Birch", "Copper", "Dusty", "Early", "Foggy", "Golden", "Hollow"]


def test_the_names_of_the_books(lib):
    lib_id = lib("book")
    asked = []

    def shelve(numbers):
        with session_scope() as db:
            s = db.scalar(select(Series).where(Series.library_id == lib_id)) or _series(db, lib_id, "Cycle")
            ids = [_item(db, s, n, format="book", file_ext=".epub", title=f"{WORDS[n]} Harbour. eBook",
                         file_name=f"{WORDS[n]} Harbour.epub", series_name=f"{WORDS[n]} Harbour. eBook",
                         creators_json=json.dumps({"author": [f"{MARK} Writer"]}),
                         locked_fields_json=json.dumps(["title", "series_name"])).id for n in numbers]
            answers = settings_store.get_setting(db, book_titles.AI_ANSWERS) or {}
            settings_store.set_setting(db, book_titles.AI_ANSWERS, answers | {
                str(i): {"stem": f"{WORDS[n]} Harbour", "title": f"{WORDS[n]} Harbour", "series": f"{MARK} Coast",
                         "number": str(n)}
                for i, n in zip(ids, numbers)})
            asked.extend(ids)

    def ask(db):
        rows = admin.book_names_list(db=db, user=_admin(db))["review"]
        return [(r["new_title"], r["new_series"], r["source"]) for r in rows if r["comic_id"] in asked]

    with session_scope() as db:
        kept = settings_store.get_setting(db, book_titles.AI_ANSWERS)
    try:
        shelve([1, 2])
        with session_scope() as db:
            assert ask(db) == [(f"{WORDS[n]} Harbour", f"{MARK} Coast", "clean") for n in (1, 2)]
            assert "settings_read_once" not in db.info
        few, many = _grows(ask, lambda: shelve(range(3, 9)), whole=True)
        assert few == many
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, book_titles.AI_ANSWERS, kept or {})


def test_the_authors_of_the_books(lib):
    lib_id = lib("book")

    def shelve(numbers, **values):
        with session_scope() as db:
            s = db.scalar(select(Series).where(Series.library_id == lib_id)) or _series(db, lib_id, "Cycle")
            for n in numbers:
                _item(db, s, n, **{"format": "book", "file_ext": ".epub", "title": f"Book {n}", "creators_json": json.dumps(
                    {"author": ["Zylarge; Anna; Zylarge; Adam"]})} | values)

    def ask(db):
        return [(r["title"], r["names"], r["proposed"]) for r in admin.book_authors_plan(db=db, user=_admin(db))["locked"]
                if r["file_name"].startswith(MARK.lower())]

    shelve([1], locked_fields_json=json.dumps(["creators"]))
    shelve([2], locked_fields_json=json.dumps(["other_creators"]))
    shelve([3], locked_fields_json=json.dumps(["creators"]), trashed=True)
    with session_scope() as db:
        assert ask(db) == [("Book 1", ["Zylarge; Anna; Zylarge; Adam"], ["Zylarge", "Anna", "Adam"])]
    few, many = _grows(ask, lambda: shelve(range(4, 12)))
    assert few == many


def test_the_names_of_the_series(lib):
    lib_id = lib("comic")
    made = []

    def shelve(numbers):
        with session_scope() as db:
            for n in numbers:
                s = _series(db, lib_id, f"HERO {n}", key=f"zylargehero{n}", cv_volume_id=990_000_000 + n)
                _item(db, s, 1)
                made.append(s.cv_volume_id)
                db.add(CvCache(key=volume_cache_key(s.cv_volume_id), payload=json.dumps(
                    {"name": f"Zylarge Hero {n}", "issues": [{"name": "Not this one"}]})))

    def ask(db):
        return [(r["name"], r["to"], r["why"]) for r in admin.series_names_plan(db=db, user=_admin(db))["renames"]
                if r["name"].startswith(MARK)]

    try:
        shelve([1, 2])
        with session_scope() as db:
            assert ask(db) == [(f"{MARK} HERO {n}", f"{MARK} Hero {n}", "comicvine") for n in (1, 2)]
        few, many = _grows(ask, lambda: shelve(range(3, 9)))
        assert few == many
        odd = {"no json": "{", "error": '{"_error": "x"}', "list": "[1]", "number": '{"name": 5}', "blank": '{"name": " "}',
               "object": '{"name": {"name": "x"}}', "null": '{"name": null}', "year": '{"name": "Zylarge \\u017b (2020)"}'}
        with session_scope() as db:
            for n, payload in enumerate(odd.values()):
                made.append(990_001_000 + n)
                db.add(CvCache(key=volume_cache_key(made[-1]), payload=payload))
        with session_scope() as db:  # one by one, as a single file is read, or many: the same names
            one_by_one = {v: name for v in [*made, 990_002_000] if (name := series_names.cv_name(db, v))}
            assert series_names._cv_names(db, [*made, 990_002_000, None]) == one_by_one
            assert len(one_by_one) == 8 + 1
    finally:
        with session_scope() as db:
            db.execute(delete(CvCache).where(CvCache.key.in_([volume_cache_key(v) for v in made])))


def test_the_names_of_the_publishers(lib):
    lib_id = lib("book")
    comics = lib("comic")

    def shelve(numbers):
        with session_scope() as db:
            for n in numbers:
                word = "".join(chr(ord("a") + int(d)) * 2 for d in f"{n:02}")  # names of their own, not a digit apart
                name = f"{MARK}{word}"
                s = _series(db, lib_id, f"Cycle {n}")
                _item(db, s, 1, format="book", file_ext=".epub", publisher_name=name)
                _item(db, s, 2, format="book", file_ext=".epub", publisher_name=f"{name} Press")
                for spelling, elsewhere in ((f"{name.upper()}", False), (f"{name} Press", True)):
                    row = Publisher(name=spelling)
                    db.add(row)
                    db.flush()
                    if elsewhere:
                        _series(db, comics, f"Run {n}").publisher_id = row.id
                db.add(PublisherFix(kind="same", key=f"auto:{name}", name=name, changes_json='{"comics": [], "items": []}'))

    def ask(db):
        return admin.publisher_names_list(db=db, user=_admin(db))

    try:
        shelve([1, 2])
        with session_scope() as db:
            out = ask(db)
            assert [r["key"] for r in out["merges"] if MARK.lower() in r["key"]] == [
                f"merge:{MARK.lower()}{w}press>{MARK.lower()}{w}" for w in ("aabb", "aacc")]
            # what the list knows about every publisher at once is what one is asked
            books = publisher_names.book_library_ids(db)
            shared = {p.name for p in db.scalars(select(Publisher).where(Publisher.name.startswith(MARK)))
                      if publisher_names._shared(db, p, books)}
            assert shared == {f"{MARK}aabb Press", f"{MARK}aacc Press"}
        few, many = _grows(ask, lambda: shelve(range(3, 9)))
        assert few == many
    finally:
        with session_scope() as db:
            db.execute(delete(PublisherFix).where(PublisherFix.name.startswith(MARK)))
            for s in db.scalars(select(Series).where(Series.library_id == comics)):
                s.publisher_id = None
            db.flush()
            db.execute(delete(Publisher).where(Publisher.name.startswith(MARK) | Publisher.name.startswith(MARK.upper())))


def test_the_story_arcs_and_the_reading_pages(lib, reader):
    lib_id, other = lib("comic"), lib("comic")
    with session_scope() as db:
        db.add(Tag(kind="arc", name=f"{MARK} War"))
        db.add(LibraryGrant(user_id=reader, library_id=lib_id))

    def read(numbers):
        with session_scope() as db:
            arc = db.scalar(select(Tag).where(Tag.name == f"{MARK} War"))
            for n in numbers:
                for shelf in (lib_id, other):
                    s = _series(db, shelf, f"Hero {n}")
                    c = _item(db, s, 1, year=2000 + n)
                    c.tags.append(arc)
                    db.add(ReadProgress(user_id=reader, comic_id=c.id, page=1, completed=True, completed_at=utcnow()))
                    db.add(QueueItem(user_id=reader, comic_id=c.id, kind="comic", position=n))

    def arcs(db):
        (arc,) = [a for a in library_api.list_arcs(db=db, user=db.get(User, reader)) if a["name"] == f"{MARK} War"]
        return arc["count"], arc["read_count"], arc["series"]

    def one_arc(db):
        arc = db.scalar(select(Tag.id).where(Tag.name == f"{MARK} War"))
        return [c["series_name"] for c in library_api.get_arc(arc, db=db, user=db.get(User, reader))["comics"]]

    def stats(db):
        return [c["series_name"] for c in reading.reading_stats_view(
            year=utcnow().year, kind="comic", db=db, user=db.get(User, reader))["finished_books"]]

    def queue(db):
        user = db.get(User, reader)
        rows = db.scalars(select(QueueItem).where(QueueItem.user_id == reader).order_by(QueueItem.id)).all()
        return [i["comic"]["series_name"] for i in lists._payloads(db, user, rows)]

    try:
        read([1, 2])
        with session_scope() as db:
            both = [f"{MARK} Hero 1", f"{MARK} Hero 1", f"{MARK} Hero 2", f"{MARK} Hero 2"]
            assert arcs(db) == (4, 4, both[::2]) and one_arc(db) == both and sorted(queue(db)) == both
            assert sorted(stats(db)) == both
        n = iter(range(3, 100))
        for ask in (arcs, one_arc, stats, queue):
            few, many = _grows(ask, lambda: read([next(n) for _ in range(6)]))
            assert few == many, ask.__name__
    finally:
        with session_scope() as db:
            db.execute(delete(QueueItem).where(QueueItem.user_id == reader))
            db.execute(delete(ReadProgress).where(ReadProgress.user_id == reader))
            for c in db.scalars(select(Comic).where(Comic.library_id.in_((lib_id, other)))):
                c.tags = []
            db.flush()
            db.execute(delete(Tag).where(Tag.name == f"{MARK} War"))


def test_the_editions_to_put_right_ask_once_about_the_runs_of_a_name(lib):
    lib_id = lib("comic")
    with session_scope() as db:
        for year in (1990, 2000):
            run = _series(db, lib_id, "Run", key="zylargerun" if year == 1990 else f"zylargerun@{year}", year=year)
            for n in range(1, 7) if year == 1990 else range(7, 10):
                _item(db, run, n, year=year)
        books = _series(db, lib_id, "Run", key="zylargerun@2004", year=2004)

    def editions(numbers):
        with session_scope() as db:
            for n in numbers:
                _item(db, db.get(Series, books.id), n, format="tpb", year=2004, collected_json=json.dumps(
                    [{"title": f"{MARK} Run", "start": "7", "end": "9", "label": "#7-9"}]))

    def ask(db):
        return [(i["kind"], i["target"]["year"]) for i in series_fixes.proposals(db)["items"]
                if i["series"]["id"] == books.id]

    editions([1])
    with session_scope() as db:
        assert ask(db) == [("collected_join", 2000)]
    few, many = _grows(ask, lambda: editions(range(2, 10)))
    assert few == many


def test_the_files_that_can_be_converted(lib):
    lib_id = lib("comic")

    def shelve(numbers):
        with session_scope() as db:
            for n in numbers:
                _item(db, _series(db, lib_id, f"Hero {n}"), 1, file_ext=".cbr")

    def ask(db):
        return [(r["series_name"], r["path"].startswith(f"/{MARK}/"), r["library"]) for r in
                admin.convertible(db=db, user=_admin(db)) if r["series_name"].startswith(MARK)]

    shelve([1, 2])
    with session_scope() as db:
        name = db.get(Library, lib_id).name
        assert ask(db) == [(f"{MARK} Hero {n}", True, name) for n in (1, 2)]
    few, many = _grows(ask, lambda: shelve(range(3, 9)))
    assert few == many


def test_the_feeds_of_a_reading_app(lib):
    lib_id = lib("comic")
    request = Request({"type": "http", "headers": [], "query_string": b"", "path": "/", "method": "GET"})
    request.state.opds_exts = None

    def shelve(numbers):
        with session_scope() as db:
            for n in numbers:
                publisher = Publisher(name=f"{MARK} House {n}")
                db.add(publisher)
                db.flush()
                s = _series(db, lib_id, f"Hero {n:02}", year=1990 + n, publisher_id=publisher.id)
                items = [_item(db, s, i, title=f"Part {i}", added_at=utcnow()) for i in (2, 1, 3)]
                if n % 2:
                    s.cover_comic_id = items[2].id
                _item(db, _series(db, lib_id, f"Empty {n}"), 1, missing=True)

    def entries(answer) -> list[tuple]:
        atom = {"a": "http://www.w3.org/2005/Atom"}
        return [(e.findtext("a:title", namespaces=atom), e.findtext("a:content", namespaces=atom),
                 [link.get("href").split("/")[-2] for link in e.findall("a:link", atom) if "thumb" in link.get("href")])
                for e in ET.fromstring(answer.body).findall("a:entry", atom)]

    def shelf(db):
        return entries(opds.library_feed(request, lib_id, page=0, db=db, user=_admin(db)))

    def recent(db):
        return entries(opds.recent(request, page=0, db=db, user=_admin(db)))

    def one(db):
        s = db.scalar(select(Series.id).where(Series.library_id == lib_id, Series.name == f"{MARK} Hero 01"))
        return entries(opds.series_feed(request, s, db=db, user=_admin(db)))

    try:
        shelve([1, 2])
        with session_scope() as db:
            ids = {(c.series_name, c.number): str(c.id) for c in db.scalars(select(Comic).where(Comic.library_id == lib_id))}
            assert shelf(db) == [
                (f"{MARK} Hero 01", f"{MARK} House 1 · 1991 · 3 items", [ids[f"{MARK} Hero 01", "3"]]),
                (f"{MARK} Hero 02", f"{MARK} House 2 · 1992 · 3 items", [ids[f"{MARK} Hero 02", "1"]])]
            assert [t for t, *_ in one(db)] == [f"{MARK} Hero 01 #{n} — Part {n}" for n in (1, 2, 3)]
            assert {t for t, *_ in recent(db)} >= {f"{MARK} Hero 0{s} #{n} — Part {n}" for s in (1, 2) for n in (1, 2, 3)}
        few, many = _grows(recent, lambda: shelve(range(3, 9)))
        assert many <= few  # fewer when they push the last book, whose formats are asked for, off the page
        with session_scope() as db, statements() as seen:  # the shelf: its first item (and the cover picked) per series
            assert len(shelf(db)) == 8
        assert len(seen) <= 8 + 4 + 8, seen
    finally:
        with session_scope() as db:
            for s in db.scalars(select(Series).where(Series.library_id == lib_id)):
                s.publisher_id = s.cover_comic_id = None
            db.flush()
            db.execute(delete(Publisher).where(Publisher.name.startswith(f"{MARK} House")))


def test_the_queue_an_assistant_is_told(lib, reader):
    lib_id = lib("comic")

    def queue(numbers, **values):
        with session_scope() as db:
            for n in numbers:
                s = _series(db, lib_id, f"Hero {n:02}")
                c = _item(db, s, 1, **values)
                db.add(ReadProgress(user_id=reader, comic_id=c.id, page=3))
                db.add_all([QueueItem(user_id=reader, comic_id=c.id, kind="comic", position=10 * n),
                            QueueItem(user_id=reader, series_id=s.id, kind="series", position=10 * n + 1)])

    def ctx(db) -> mcp_tools.Context:
        return mcp_tools.Context(db=db, user=db.get(User, reader), key=ApiKey(name="x"))

    def told(db):
        return [(e["position"], e["kind"], e["series"], e.get("read")) for e in mcp_tools._queue_entries(ctx(db))]

    try:
        queue([1])
        queue([2], missing=True)
        queue([3])
        with session_scope() as db:
            read = mcp_tools._state(ReadProgress(page=3, completed=False), db.scalar(select(Comic).where(Comic.library_id == lib_id)))
            whole = told(db)
            assert whole == [(1, "comic", f"{MARK} Hero 01", read), (2, "series", f"{MARK} Hero 01", None),
                             (3, "series", f"{MARK} Hero 02", None),
                             (4, "comic", f"{MARK} Hero 03", read), (5, "series", f"{MARK} Hero 03", None)]
            entries = mcp_tools._queue_entries(ctx(db))
            for limit in (1, 3, 5, 9):
                assert mcp_tools.reading_status(ctx(db), {"limit": limit})["queue"] == entries[:limit]
            assert mcp_tools.list_lists(ctx(db), {})["queue"] == 5
        few, many = _grows(told, lambda: queue(range(4, 12)))
        assert few == many
        with session_scope() as db:  # more rows than are read at once
            for n in range(20, 230):
                db.add(QueueItem(user_id=reader, series_id=_series(db, lib_id, f"Hero {n}").id, kind="series", position=n * 10))
        with session_scope() as db:
            rows = told(db)
            assert [p for p, *_ in rows] == list(range(1, 5 + 16 + 210 + 1)) and rows[-1][2] == f"{MARK} Hero 229"
    finally:
        with session_scope() as db:
            db.execute(delete(QueueItem).where(QueueItem.user_id == reader))
            db.execute(delete(ReadProgress).where(ReadProgress.user_id == reader))


def test_the_size_of_the_folders(lib):
    lib_id = lib("comic")
    with session_scope() as db:
        root = db.get(Library, lib_id).path
        name = db.get(Library, lib_id).name
        s = _series(db, lib_id, "Hero")
        for n, path in enumerate(("House/Hero/1.cbz", "House/Hero/2.cbz", "House/Hero/Old/3.cbz", "House/4.cbz", "5.cbz",
                                  "Other/Hero/6.cbz")):
            _item(db, s, n, path=f"{root}/{path}", file_size=10 ** n)
        _item(db, s, 7, path=f"/{MARK}/elsewhere/7.cbz", file_size=10 ** 7)
        _item(db, s, 8, path=f"{root}/House/8.cbz", file_size=10 ** 8, missing=True)
    with session_scope() as db:
        sizes = [{g["path"]: (g["size"], g["count"]) for g in admin.folder_usage(level, db=db, user=_admin(db))["groups"]
                  if g["library"] == name} for level in (0, 1, 2)]
    assert sizes == [
        {name: (10_111_111, 7)},
        {f"{name}/House": (1111, 4), f"{name}/Other": (100_000, 1), f"{name} (files)": (10_010_000, 2)},
        {f"{name}/House/Hero": (111, 3), f"{name}/House (files)": (1000, 1), f"{name}/Other/Hero": (100_000, 1),
         f"{name} (files)": (10_010_000, 2)}]


def test_the_books_of_an_audiobook_are_read_as_rows(lib):
    """The same names and the same choice, whichever way the authors are taken apart."""
    lib_id = lib("book")
    writers = [["Zylarge, Adam"], ["Adam Zylarge", "Anna Nowak"], [], ["Zylarge A."], ["Nowak; Jan"], ["", "Adam Zylarge"]]
    with session_scope() as db:
        s = _series(db, lib_id, "Cycle")
        ids = [_item(db, s, n, format="book", file_ext=".epub", title=f"Harbour {'Lantern' if n % 2 else 'Bell'}",
                     creators_json=json.dumps({"author": names})).id for n, names in enumerate(writers)]
        _item(db, s, 90, format="book", file_ext=".pdf", title="Harbour Bell", book_id=ids[0], file_role="format")
        _item(db, s, 91, format="book", file_ext=".epub", title="Harbour Bell", missing=True)
    known: dict = {}
    for names in [*writers, *writers]:
        assert audiobook_links.author_keys(names, known) == audiobook_links.author_keys(names)
    wanted = Audiobook(title="Harbour Bell", author="Adam Zylarge")
    with session_scope() as db, statements() as seen:
        picked = [b.id for b in audiobook_links.book_candidates(db, wanted)]
        # the same title and author, the same author, the same title, the rest by what the titles share
        assert [i for i in picked if i in ids] == [ids[0], ids[2], ids[4], ids[1], ids[5], ids[3]]
        assert [b.id for b in audiobook_links.book_candidates(db, wanted, "nowak lantern", limit=3)][0] == ids[1]
        assert audiobook_links.book_candidates(db, wanted, "zzyzx") == []
        index = audiobook_links._build_index(db)
        assert index.authors[ids[1]] == {"adam zylarge", "anna nowak"} and set(ids) <= set(index.authors)
        assert [i for i in index.by_title["harbour bell"] if i in ids] == [ids[0], ids[2], ids[4]]
    assert not [q for q in seen if "comics.pages_json" in q.split(" FROM ")[0] and " LIMIT " not in q
                and "comics.id IN" not in q]


@pytest.mark.parametrize("name", ["Valdor", "Iron-Hero", "Żółw", "The Night", "夜", "X", "Iron Hero 2", "", "--"])
def test_a_name_is_found_in_many_texts_as_in_one(name):
    def slow(text) -> bool:
        want, have = reading_plans._words(name), reading_plans._words(text)
        n = len(want)
        return bool(want and have) and (any(have[i:i + n] == want for i in range(len(have) - n + 1))
                                        or len("".join(want)) >= 4 and "".join(want) in have)

    holds = reading_plans.names_in(name)
    texts = ["Valdor", "valdor & Co", "Valdorian", "The Ironhero 2 Files", "Iron. Hero", "iron hero", "Hero Iron", "Zolw", "żółw 3",
             "Ｖａｌｄｏｒ", "Night, The", "by the night", "", None, "夜", "夜の本", "x", "X-Men", "Iron Hero 20", "Iron-Hero 2", "Vàldor", "--"]
    found = [t for t in texts if slow(t)]
    assert [t for t in texts if holds(t)] == found == [t for t in texts if reading_plans.name_in(name, t)]
    if name in ("Valdor", "Iron-Hero", "Żółw"):
        assert len(found) >= (1 if name == "Żółw" else 2)
