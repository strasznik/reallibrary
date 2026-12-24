"""What waits in the Dump and what stands in a switched-off library is the administrators': for the other users these
items answer 404, and names that exist only there (series, authors, universes, arcs, publishers) are left out."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import session_scope
from app.models import (Author, AuthorAlias, BookAuthor, Comic, Library, Publisher, ReadingPlan, ReadProgress, Series,
                        Tag, VariantCover)
from app.services import book_authors
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import libs, make_cbz  # noqa: F401 (fixture)

MARK = "Hidlib"


@pytest.fixture(scope="module")
def hidden(libs):  # noqa: F811
    """One comic with everything a page can name, in the Dump, in a switched-off comic library and a book in a
    switched-off Books library."""
    ids: dict = {"comics": [], "series": [], "libraries": []}
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        off = Library(name=f"{MARK} Comics", path=str(libs / "Hidlib"), kind="comic", enabled=False, sort_order=90)
        books = Library(name=f"{MARK} Books", path=str(libs / "Hidlib Books"), kind="book", enabled=False, sort_order=91)
        db.add_all([off, books])
        db.flush()
        for lib in (dump, off, books):
            word = f"{MARK} {lib.name}"
            publisher = Publisher(name=f"{word} Press")
            db.add(publisher)
            db.flush()
            series = Series(name=f"{word} Series", key=f"{word} series".lower(), library_id=lib.id, publisher_id=publisher.id, year=2011,
                            universe=f"{word} Universe")
            db.add(series)
            db.flush()
            path = make_cbz(libs / "Hidlib files" / f"{word}.cbz")
            comic = Comic(path=str(path), file_name=path.name, file_ext=".cbz", library_id=lib.id, page_count=3,
                          title=f"{word} Title", series_id=series.id, series_name=series.name, number="1",
                          number_value=1, publisher_name=publisher.name, format="book" if lib is books else "issue",
                          creators_json=json.dumps({"author": [f"{word} Writer"]}), file_size=10, cv_issue_id=None)
            tag = Tag(kind="arc", name=f"{word} Arc")
            comic.tags.append(tag)
            db.add_all([comic, tag])
            db.flush()
            cover = libs / "Hidlib files" / f"{word}.jpg"
            from PIL import Image

            Image.new("RGB", (60, 90), (9, 9, 9)).save(cover)
            variant = VariantCover(series_id=series.id, path=str(cover), file_name=cover.name)
            db.add(variant)
            db.flush()
            ids["comics"].append(comic.id)
            ids["series"].append(series.id)
            ids["libraries"].append(lib.id)
            ids.setdefault("arcs", []).append(tag.id)
            ids.setdefault("variants", []).append(variant.id)
        ids["authors"] = book_authors.link(db, comic)  # the last one is the book
        plan = ReadingPlan(kind="comic", universe="Plain", title="Plain plan", source="ai:test", plan_json=json.dumps(
            {"nodes": [{"key": "a", "label": "Start", "comic_ids": ids["comics"]}], "edges": []}))
        db.add(plan)
        db.flush()
        ids["plan"] = plan.id
    yield ids
    with session_scope() as db:
        db.query(ReadProgress).filter(ReadProgress.comic_id.in_(ids["comics"])).delete()
        db.query(BookAuthor).filter(BookAuthor.comic_id.in_(ids["comics"])).delete()
        db.query(AuthorAlias).filter(AuthorAlias.author_id.in_(ids["authors"])).delete()
        db.query(VariantCover).filter(VariantCover.id.in_(ids["variants"])).delete()
        for model, key in ((Comic, "comics"), (Series, "series"), (Tag, "arcs"), (Author, "authors")):
            for row in db.scalars(select(model).where(model.id.in_(ids[key]))):
                db.delete(row)
            db.flush()
        db.query(Publisher).filter(Publisher.name.like(f"{MARK}%")).delete()
        db.query(ReadingPlan).filter(ReadingPlan.id == ids["plan"]).delete()
        db.query(Library).filter(Library.name.like(f"{MARK}%")).delete()


def _pages(ids: dict) -> tuple[list[str], list[str]]:
    """(pages of one hidden thing: 404, lists that leave the names out)."""
    gone = [f"/api/comics/{i}" for i in ids["comics"]] + [f"/api/now-reading/cover/{i}" for i in ids["comics"]] \
        + [f"/api/series/{i}" for i in ids["series"]] + [f"/api/series/{i}/releases" for i in ids["series"]] \
        + [f"/opds/series/{i}" for i in ids["series"]] \
        + [f"/api/libraries/{i}/publishers" for i in ids["libraries"]] + [f"/opds/libraries/{i}" for i in ids["libraries"]] \
        + [f"/api/arcs/{i}" for i in ids["arcs"]] + [f"/api/arcs/{i}/missing" for i in ids["arcs"]] \
        + [f"/api/books/authors/{i}" for i in ids["authors"]] + [f"/api/authors/works?author_id={i}" for i in ids["authors"]] \
        + [f"/api/variants/{i}/{what}" for i in ids["variants"] for what in ("thumb", "image")] \
        + [f"/api/suggest/series?library_id={i}" for i in ids["libraries"]]
    lists = ["/api/libraries", "/api/series", "/api/titles", "/api/arcs", "/api/books/authors", "/api/books/universes",
             "/api/now-reading", "/api/reading/stats", "/api/reading/stats?kind=comic", f"/api/plans/{ids['plan']}",
             "/api/suggest/universe?kind=book", f"/api/authors/works?name={MARK}%20{MARK}%20Books%20Writer"] \
        + [f"/api/suggest/{field}" for field in ("publisher", "series", "author", "cycle", "universe", "title_group")]
    return gone, lists


def test_an_ordinary_user_sees_nothing_of_the_dump_and_of_switched_off_libraries(hidden):
    from app.main import app

    _user("hidlib-reader", "hidlib-pass-1")
    gone, lists = _pages(hidden)
    assert len(hidden["authors"]) == 1
    with TestClient(app) as client:
        _signed_in(client, "hidlib-reader", "hidlib-pass-1")
        # they cannot be marked as read either
        assert client.post("/api/comics/read", json={"comic_ids": hidden["comics"], "completed": True}, headers=H
                           ).json()["count"] == 0
        for series_id in hidden["series"]:
            assert client.post(f"/api/comics/series/{series_id}/read", json={"completed": True}, headers=H
                               ).json()["count"] == 0
        with session_scope() as db:  # read before the library was switched off
            uid = _user("hidlib-reader", "")
            for comic_id in hidden["comics"]:
                db.merge(ReadProgress(user_id=uid, comic_id=comic_id, page=2, completed=True))
        assert [p for p in gone if client.get(p).status_code != 404] == []
        found = {}
        for path in lists:
            res = client.get(path)
            assert res.status_code == 200, (path, res.text)
            text = res.text.replace(f'"name":"{MARK} {MARK} Books Writer"', "")  # the name asked for in the address
            if MARK in text:
                found[path] = text[max(0, text.index(MARK) - 60):][:200]
        assert found == {}
        assert client.get("/api/now-reading/cover").status_code == 404


def test_an_administrator_keeps_them(hidden):
    from app.main import app

    _user("hidlib-admin", "hidlib-pass-1", admin=True)
    with TestClient(app) as client:
        _signed_in(client, "hidlib-admin", "hidlib-pass-1")
        dump_item = hidden["comics"][0]
        assert client.post("/api/comics/read", json={"comic_ids": [dump_item], "completed": True}, headers=H
                           ).json()["count"] == 1
        assert client.get("/api/now-reading").json()["current"]["id"] == dump_item  # read in the Dump before accepting
        assert any(lib["is_dump"] for lib in client.get("/api/libraries").json())
        for path in (f"/api/series/{hidden['series'][1]}", f"/api/arcs/{hidden['arcs'][1]}",
                     f"/api/books/authors/{hidden['authors'][0]}", f"/api/variants/{hidden['variants'][1]}/image",
                     "/api/books/authors", "/api/suggest/publisher", f"/api/plans/{hidden['plan']}"):
            res = client.get(path)
            assert res.status_code == 200, path
            assert MARK in res.text or path.endswith("/image"), path
