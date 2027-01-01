"""A book in several files: every list and the book's page show the newest place made in any of them, once per book."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api.comics import get_comic
from app.api.library import _list_series, build_home, get_series, list_comics
from app.api.opds import reading
from app.db import session_scope
from app.models import ApiKey, BookVersionChoice, Comic, Library, ReadProgress, Series, User, utcnow
from app.services import book_versions, mcp_tools
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_36_speed import statements


def _book(db, lib: Library, name: str, *formats: str) -> list[Comic]:
    """The book's own EPUB and its other files."""
    files = []
    for n, ext in enumerate((".epub", *formats)):
        c = Comic(path=f"{lib.path}/{name}/{name} {n}{ext}", library_id=lib.id, file_name=f"{name} {n}{ext}", file_ext=ext,
                  series_name=name, title=name, format="book", page_count=10 if ext == ".epub" else 200,
                  file_role="format" if files else "", book_id=files[0].id if files else None)
        db.add(c)
        db.flush()
        files.append(c)
    return files


@pytest.fixture
def shelf(libs):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "book")) or Library(
            name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        user = User(username=f"places-{utcnow().timestamp()}", password_hash="x")
        db.add_all([lib, user])
        db.flush()
        yield db, lib, user


def _read(db, user: User, file: Comic, page: int, *, ago: int, completed: bool = False) -> None:
    when = utcnow() - timedelta(minutes=ago)
    db.add(ReadProgress(user_id=user.id, comic_id=file.id, page=page, completed=completed, updated_at=when,
                        completed_at=when if completed else None))
    db.flush()


def _shown(items: list[dict], book: Comic) -> list[dict]:
    return [i for i in items if i["title"] == book.title]


def test_home_shows_a_place_made_in_another_format(shelf):
    db, lib, user = shelf
    book, pdf = _book(db, lib, "Saltmarsh Almanac", ".pdf")
    _read(db, user, pdf, 40, ago=5)
    item, = _shown(build_home(db, user)["continue"], book)
    assert item["id"] == book.id and item["progress"]["page"] == 40
    assert (item["page_count"], item["pages_kind"]) == (200, "pages")  # counted in the file that was read


def test_home_shows_a_book_once_at_its_newest_place(shelf):
    db, lib, user = shelf
    book, pdf, more = _book(db, lib, "Glass Orchard", ".pdf", ".epub")
    _read(db, user, book, 3, ago=60)
    _read(db, user, pdf, 70, ago=5)
    _read(db, user, more, 0, ago=1)  # opened and closed: no place
    item, = _shown(build_home(db, user)["continue"], book)
    assert item["progress"]["page"] == 70
    # read on in the book's own file since
    db.get(ReadProgress, (user.id, book.id)).updated_at = utcnow()
    db.flush()
    item, = _shown(build_home(db, user)["continue"], book)
    assert item["progress"]["page"] == 3 and item["pages_kind"] == "chapters"


def test_home_recently_read_takes_any_format_once(shelf):
    db, lib, user = shelf
    book, pdf = _book(db, lib, "Paper Tides", ".pdf")
    _read(db, user, pdf, 199, ago=5, completed=True)
    home = build_home(db, user)
    assert len(_shown(home["recently_read"], book)) == 1 and not _shown(home["continue"], book)
    _read(db, user, book, 2, ago=1)  # begun again in the other format
    home = build_home(db, user)
    assert len(_shown(home["continue"], book)) == 1 and not _shown(home["recently_read"], book)


def test_a_missing_file_or_an_attachment_holds_no_place(shelf):
    db, lib, user = shelf
    book, pdf, extra = _book(db, lib, "Silent Meridian", ".pdf", ".pdf")
    pdf.missing, extra.file_role = True, "attachment"
    _read(db, user, pdf, 40, ago=5)
    _read(db, user, extra, 7, ago=2)
    assert not _shown(build_home(db, user)["continue"], book)


def test_home_asks_no_query_per_book(shelf):
    db, lib, user = shelf
    # all there from the start: "Recently added" shows the same items both times, whatever earlier tests left
    lamps = [_book(db, lib, f"Many Lamps {n}", ".pdf")[1] for n in range(12)]
    for n in range(2):
        _read(db, user, lamps[n], 9, ago=n)
    build_home(db, user)
    with statements() as few:
        build_home(db, user)
    for n in range(2, 12):
        _read(db, user, lamps[n], 9, ago=n)
    with statements() as many:
        assert len([i for i in build_home(db, user)["continue"] if i["title"].startswith("Many Lamps")]) == 12
    assert len(many) == len(few)


def test_the_book_page_shows_it_and_opens_the_file_it_was_made_in(shelf):
    db, lib, user = shelf
    book, pdf = _book(db, lib, "Cedar Signal", ".pdf")
    assert get_comic(book.id, db, user)["book_files"]["place"] is None
    _read(db, user, pdf, 40, ago=5)
    detail = get_comic(book.id, db, user)
    place = detail["book_files"]["place"]
    assert (place["id"], place["progress"]["page"], place["page_count"], place["pages_kind"]) == (pdf.id, 40, 200, "pages")
    assert detail["book_files"]["read_id"] == pdf.id and detail["progress"] is None
    assert get_comic(pdf.id, db, user)["book_files"]["place"] is None  # its own page has its own progress
    _read(db, user, book, 2, ago=1)
    detail = get_comic(book.id, db, user)
    assert detail["book_files"]["place"] is None and detail["book_files"]["read_id"] == book.id


def test_a_place_in_a_file_the_browser_cannot_open_is_shown_only(shelf):
    db, lib, user = shelf
    book, mobi = _book(db, lib, "Velvet Compass", ".mobi")
    _read(db, user, mobi, 40, ago=5)
    files = get_comic(book.id, db, user)["book_files"]
    assert files["place"]["id"] == mobi.id and files["read_id"] == book.id


def test_a_version_picked_after_the_last_reading_opens(shelf):
    db, lib, user = shelf
    book, second, pdf = _book(db, lib, "Quiet Engines", ".epub", ".pdf")
    _read(db, user, pdf, 40, ago=5)
    book_versions.choose(db, user.id, second)
    assert get_comic(book.id, db, user)["book_files"]["read_id"] == second.id
    db.scalar(select(BookVersionChoice).where(BookVersionChoice.user_id == user.id)).updated_at = utcnow() - timedelta(days=1)
    db.flush()
    assert get_comic(book.id, db, user)["book_files"]["read_id"] == pdf.id


# --- the lists of the library, e-readers and AI clients ------------------------------------------------------------

def _cycle(db, lib: Library, name: str, n: int, *formats: str) -> list[list[Comic]]:
    """A series of ``n`` books, each in several files."""
    s = Series(library_id=lib.id, name=name, key=f"{name}{utcnow().timestamp()}".lower())
    db.add(s)
    db.flush()
    books = [_book(db, lib, f"{name} {i}", *formats) for i in range(1, n + 1)]
    for i, (book, *_files) in enumerate(books, start=1):
        book.series_id, book.number, book.number_value = s.id, str(i), i
    db.flush()
    return books


def _covers(db, user: User, **kw) -> dict:
    kw = {"tag_kind": None, "kind": None, "offset": 0, "limit": 500} | kw
    return list_comics(db=db, user=user, **kw)


def _with_status(db, user: User, books: list[Comic], **kw) -> dict[str, list[int]]:
    ids = {b.id for b in books}
    return {s: [i["id"] for i in _covers(db, user, status=s, **kw)["items"] if i["id"] in ids]
            for s in ("unread", "reading", "read")}


def test_next_up_goes_on_after_a_book_read_in_another_format(shelf):
    db, lib, user = shelf
    (_one, pdf_one), (two, pdf_two), (three, _pdf) = _cycle(db, lib, "Amber Causeway", 3, ".pdf")
    _read(db, user, pdf_one, 199, ago=30, completed=True)
    assert [i["id"] for i in build_home(db, user)["next_up"]] == [two.id]
    _read(db, user, pdf_two, 40, ago=5)  # begun: it is in "Continue reading" now
    home = build_home(db, user)
    assert [i["id"] for i in home["continue"]] == [two.id] and not home["next_up"]
    db.get(ReadProgress, (user.id, pdf_two.id)).completed = True
    db.flush()
    assert [i["id"] for i in build_home(db, user)["next_up"]] == [three.id]


def test_the_status_filters_count_any_file_of_a_book(shelf):
    db, lib, user = shelf
    files = _cycle(db, lib, "Copper Estuary", 4, ".pdf", ".epub")
    books = [f[0] for f in files]
    one, two, three, four = (b.id for b in books)
    _read(db, user, files[0][1], 199, ago=9, completed=True)
    _read(db, user, files[1][2], 4, ago=8)  # a second quality version
    _read(db, user, files[2][0], 9, ago=7, completed=True)
    _read(db, user, files[2][1], 30, ago=2)  # read, then begun again in the PDF
    _read(db, user, files[3][1], 0, ago=1)  # opened and closed
    assert _with_status(db, user, books) == {"unread": [four], "reading": [two, three], "read": [one]}
    sid = books[0].series_id
    for status, n in (("unread", 1), ("reading", 2), ("read", 1)):
        out = _covers(db, user, status=status, series_id=sid, per_library=True)
        assert out["total"] == n and out["libraries"] == [{"library_id": lib.id, "count": n}]
    cards = {i["id"]: i for i in _covers(db, user, series_id=sid)["items"]}
    assert cards[one]["progress"]["completed"] and not (cards[four]["progress"] or {}).get("page")
    assert (cards[three]["progress"]["page"], cards[three]["page_count"], cards[three]["pages_kind"]) == (30, 200, "pages")
    newest = [i["id"] for i in _covers(db, user, series_id=sid, sort="read_desc")["items"]]
    assert newest[:3] == [three, two, one]

    def series(status, format=None):
        return [s for s in _list_series(db, user, library_id=lib.id, status=status, format=format) if s["id"] == sid]

    for format in (None, "book"):
        card, = series("reading", format)
        assert (card["read_count"], card["in_progress"], card["next_comic_id"]) == (1, True, two)
        assert not series("unread", format) and not series("read", format)
    page = get_series(sid, db, user)
    assert [c["id"] for c in page["comics"] if (c["progress"] or {}).get("completed")] == [one]


def test_comics_and_manga_keep_their_lists(shelf):
    """One file each: what was opened and closed is unread, and still the last one opened."""
    db, lib, user = shelf
    comics = [c for c, in _cycle(db, lib, "Iron Heron", 4)]
    for c in comics:
        c.format, c.file_ext = "issue", ".cbz"
    one, two, three, four = (c.id for c in comics)
    _read(db, user, comics[0], 9, ago=9, completed=True)
    _read(db, user, comics[1], 4, ago=8)
    _read(db, user, comics[2], 0, ago=1)
    assert _with_status(db, user, comics) == {"unread": [three, four], "reading": [two], "read": [one]}
    cards = _covers(db, user, series_id=comics[0].series_id, sort="read_desc")["items"]
    assert [c["id"] for c in cards] == [three, two, one, four]
    assert [(c["progress"] or {}).get("page") for c in cards] == [0, 4, 9, None]
    ctx = _ai(db, user)
    status = mcp_tools.reading_status(ctx, {})
    assert [i["id"] for i in status["in_progress"]] == [three, two]
    assert [i["id"] for i in status["recently_read"]] == [one] and status["recently_read"][0]["finished_at"]


def _feed(db, user: User, *exts: str) -> str:
    request = SimpleNamespace(state=SimpleNamespace(opds_exts=set(exts) or None))
    return reading(request, key=None, db=db, user=user).body.decode()


def _links(feed: str, kind: str) -> list[str]:
    return [link for link in re.findall(r"<link [^>]*>", feed) if kind in link]


def test_an_e_reader_goes_on_in_the_file_that_was_read(shelf):
    db, lib, user = shelf
    _main, second = _book(db, lib, "Pewter Lagoon", ".epub")  # another quality version, not the default one
    assert not _links(_feed(db, user), "opds-spec.org/acquisition")
    _read(db, user, second, 4, ago=5)
    link, = _links(_feed(db, user), "opds-spec.org/acquisition")  # one EPUB, not two that look the same
    assert f"/comics/{second.id}/file" in link
    link, = _links(_feed(db, user, ".epub"), "opds-spec.org/acquisition")
    assert f"/comics/{second.id}/file" in link


def test_an_e_reader_gets_a_page_only_with_the_file_it_was_made_in(shelf):
    db, lib, user = shelf
    book, cbz = _book(db, lib, "Saffron Viaduct", ".cbz")
    _read(db, user, book, 3, ago=50)
    assert not _links(_feed(db, user), "opds-pse")  # an e-book is read whole
    _read(db, user, cbz, 40, ago=5)
    feed = _feed(db, user)
    assert [f"/comics/{i}/file" in link for i, link in zip((cbz.id, book.id), _links(feed, "opds-spec.org/acquisition"), strict=True)] == [True, True]
    stream, = _links(feed, "opds-pse")
    assert f"/comics/{cbz.id}/page/" in stream and 'lastRead="40"' in stream and 'count="200"' in stream


def test_an_e_reader_gets_what_it_opens_when_the_place_is_in_another_file(shelf):
    db, lib, user = shelf
    book, pdf, mobi = _book(db, lib, "Willow Transit", ".pdf", ".mobi")
    _read(db, user, pdf, 40, ago=5)
    feed = _feed(db, user)
    link, = _links(feed, "opds-spec.org/acquisition")
    assert f"/comics/{book.id}/file" in link and "lastRead" not in feed
    _read(db, user, mobi, 50, ago=1)
    link, = _links(_feed(db, user), "opds-spec.org/acquisition")  # MOBI only for a device key that asks for it
    assert f"/comics/{book.id}/file" in link
    assert f"/comics/{mobi.id}/file" in _links(_feed(db, user, ".epub", ".mobi"), "opds-spec.org/acquisition")[0]


def _ai(db, user: User) -> mcp_tools.Context:
    return mcp_tools.Context(db, user, ApiKey(name="assistant"))


def test_ai_clients_see_the_same_places(shelf):
    db, lib, user = shelf
    files = _cycle(db, lib, "Marble Tramway", 3, ".pdf")
    one, two, three = (f[0].id for f in files)
    _read(db, user, files[0][1], 199, ago=9, completed=True)
    _read(db, user, files[1][1], 40, ago=5)
    ctx = _ai(db, user)
    status = mcp_tools.reading_status(ctx, {})
    assert [(i["id"], i["read"]) for i in status["in_progress"]] == [(two, "reading (page 41 of 200)")]
    assert [i["id"] for i in status["recently_read"]] == [one]
    for wanted, expected in (("unread", [three]), ("reading", [two]), ("read", [one])):
        found = mcp_tools.search_items(ctx, {"series": "Marble Tramway", "status": wanted})
        assert ([i["id"] for i in found["items"]], found["total"]) == (expected, 1)
    overview = mcp_tools.library_overview(ctx, {})
    assert (overview["read"], overview["in_progress"]) == (1, 1)
    row, = (s for s in mcp_tools.list_series(ctx, {"kind": "book", "limit": 50})["series"] if s["name"] == "Marble Tramway")
    page = mcp_tools.get_series(ctx, {"series_id": row["id"]})
    assert row["read"] == page["read"] == 1 and page["next_to_read"]["id"] == two
    place = mcp_tools.get_item(ctx, {"item_id": two})["progress"]
    assert (place["page"], place["file"], place["pages"]) == (41, files[1][1].file_name, 200)


def test_the_lists_ask_no_query_per_book(shelf):
    db, lib, user = shelf
    files = _cycle(db, lib, "Quartz Ferry", 12, ".pdf")

    def asked() -> list[int]:
        out = []
        for look in (lambda: _covers(db, user, status="reading"), lambda: _list_series(db, user, status="reading"),
                     lambda: _feed(db, user), lambda: mcp_tools.search_items(_ai(db, user), {"status": "reading"})):
            look()
            with statements() as seen:
                look()
            out.append(len(seen))
        return out

    for n in range(2):
        _read(db, user, files[n][1], 9, ago=n)
    few = asked()
    for n in range(2, 12):
        _read(db, user, files[n][1], 9, ago=n)
    assert asked() == few
