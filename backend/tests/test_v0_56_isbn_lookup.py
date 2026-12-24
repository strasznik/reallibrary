"""0.56: book metadata by ISBN from Open Library, Google Books and Biblioteka Narodowa (services/isbn_lookup.py). No
network: an httpx.MockTransport answers with responses recorded from the real services (tests/fixtures/isbn/: Open
Library and data.bn.org.pl; the Polish book's records were edited afterwards, its title, people, ISBNs and catalogue
ids are invented, the structure is as recorded). Google Books answered every keyless request with HTTP 429 when they
were recorded, so its success answer below is written by hand in the documented volumes format."""

import io
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, IgnoredTag, IsbnCache, Job, Library, Tag, User
from app.services import book_authors, isbn_lookup, pages
from app.services.books import placeholder_cover
from app.services.library import lock
from app.services.tags import tag_key
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

H = {"X-Requested-With": "RealLibrary"}
FIX = Path(__file__).parent / "fixtures" / "isbn"
FOX, WISH = "9780140328721", "9788300000418"

GOOGLE_FOX = {"kind": "books#volumes", "totalItems": 1, "items": [{"volumeInfo": {
    "title": "Fantastic Mr Fox", "authors": ["Roald Dahl"], "publisher": "Penguin UK", "publishedDate": "2007-08-30",
    "description": "<p>Boggis, Bunce and Bean are three very nasty farmers.</p>",
    "industryIdentifiers": [{"type": "ISBN_13", "identifier": FOX}, {"type": "ISBN_10", "identifier": "0140328726"}],
    "pageCount": 112, "categories": ["Juvenile Fiction"], "language": "en",
    "imageLinks": {"thumbnail": "http://books.google.com/books/content?id=x&zoom=1&edge=curl"}}}]}


def _jpeg(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 120, 40)).save(buf, "JPEG")
    return buf.getvalue()


class Net:
    """The fake internet: recorded catalogue answers, a cover image, and a log of the requests."""

    def __init__(self):
        self.calls: list[str] = []
        self.google: tuple[int, dict] = (200, {"kind": "books#volumes", "totalItems": 0})
        self.cover = _jpeg(400, 600)
        self.wish_volume: str | None = None  # the Polish book's volume in its series ("490 $v"): the record has none

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        assert request.headers["User-Agent"].startswith("RealLibrary/")
        if "openlibrary.org/api/books" in url:
            isbn = url.split("ISBN:")[1].split("&")[0]
            f = FIX / f"ol_data_{isbn}.json"
            return httpx.Response(200, content=f.read_bytes() if f.exists() else b"{}")
        if "openlibrary.org/isbn/" in url:
            f = FIX / f"ol_edition_{url.rsplit('/', 1)[1].split('.')[0]}.json"
            return httpx.Response(200, content=f.read_bytes()) if f.exists() else httpx.Response(404)
        if "openlibrary.org/works/" in url:
            f = FIX / f"ol_work_{url.rsplit('/', 1)[1].split('.')[0]}.json"
            return httpx.Response(200, content=f.read_bytes()) if f.exists() else httpx.Response(404)
        if "covers.openlibrary.org" in url:
            return httpx.Response(200, content=self.cover, headers={"content-type": "image/jpeg"})
        if "googleapis.com" in url:
            return httpx.Response(self.google[0], json=self.google[1])
        if "data.bn.org.pl" in url:
            if WISH in url:
                data = json.loads((FIX / f"bn_{WISH}.json").read_text())
                if self.wish_volume:
                    fields = data["bibs"][0]["marc"]["fields"]
                    next(f for f in fields if "490" in f)["490"]["subfields"].append({"v": self.wish_volume})
                return httpx.Response(200, json=data)
            return httpx.Response(200, json={"bibs": []})
        return httpx.Response(404)

    def count(self, part: str) -> int:
        return sum(part in u for u in self.calls)


@pytest.fixture
def net(monkeypatch):
    fake = Net()
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(fake))
    isbn_lookup.reset_state()
    with session_scope() as db:
        db.execute(delete(IsbnCache))
        settings_store.set_setting(db, isbn_lookup.SETTING_PAUSE, {})
        # 0.90: keyless Google is not asked at all: the fake internet's Google answers a key (tests of the keyless
        # case set it empty)
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, "fake-test-key")
    yield fake
    isbn_lookup.reset_state()
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, "")


@pytest.fixture
def books(libs, tmp_path):  # noqa: F811
    """A Books library with two made-up book rows (the ISBNs are real, so the recorded answers fit)."""
    ids = []
    with session_scope() as db:
        settings_store.set_setting(db, "write_sidecars", True)
        lib = db.scalar(select(Library).where(Library.kind == "book", Library.is_dump.is_(False)))
        if lib is None:
            lib = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)  # the shared one
            db.add(lib)
            db.flush()
        for title, isbn in (("Zz056 Fox", FOX), ("Zz056 Życzenie", WISH)):
            path = tmp_path / f"{title}.epub"
            path.write_bytes(b"x")
            c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".epub", format="book",
                      series_name=title, title=title, isbn=isbn, isbn_source="epub", meta_status="ai",
                      cover_source="file", cover_width=600, cover_height=900)
            db.add(c)
            db.flush()
            ids.append(c.id)
    yield ids
    with session_scope() as db:
        for cid in ids:
            c = db.get(Comic, cid)
            if c is not None:
                c.tags = []
                db.delete(c)
            isbn_lookup.drop_online_cover(cid)
        db.execute(delete(Tag).where(Tag.name.in_(("Fantasy", "Opowiadania", "Zz056 Foxes"))))
        db.execute(delete(IgnoredTag).where(IgnoredTag.key == tag_key("Fantasy")))


def _lookup(comic_id: int) -> list[str]:
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        answer = isbn_lookup.ask(db, comic)
        return isbn_lookup.apply(db, comic, answer)


# --- the sources ------------------------------------------------------------------------------------------------

def test_open_library_record_from_the_recorded_answers(net):
    rec = isbn_lookup._ol_fetch(FOX)
    assert rec["title"] == "Fantastic Mr. Fox" and rec["authors"] == ["Roald Dahl"]
    assert (rec["publisher"], rec["year"], rec["pages"], rec["language"]) == ("Puffin", 1988, 96, "en")
    assert rec["description"].startswith("The main character of Fantastic Mr. Fox")  # from the work (3rd request)
    assert rec["cover_url"] == "https://covers.openlibrary.org/b/id/15152634-L.jpg"
    assert rec["url"].startswith("https://openlibrary.org/books/")
    wish_ol = isbn_lookup._ol_fetch(WISH)
    assert wish_ol["title"] == "Srebrne życzenie" and wish_ol["title"] == "Srebrne życzenie"  # NFC, not z + dot


def test_national_library_takes_only_its_own_isbn_record(net):
    rec = isbn_lookup._bn_fetch(WISH)
    assert rec["authors"] == ["Andrzej Zornowski"] and rec["publisher"] == "SuperNOWA"
    assert (rec["year"], rec["pages"], rec["language"], rec["series"]) == (2014, 330, "pl", "Strażnik")
    assert rec["subjects"][:2] == ["Fantasy", "Opowiadania i nowele"]
    assert rec["url"].startswith("https://data.bn.org.pl/api/institutions/bibs.json?id=")
    # a record listing the ISBN only in $z (a set's or a cancelled one) is another book
    data = json.loads((FIX / f"bn_{WISH}.json").read_text())
    for bib in data["bibs"]:
        for field in bib["marc"]["fields"]:
            if "020" in field:
                field["020"]["subfields"] = [{"z": s.get("a", s.get("z", ""))} for s in field["020"]["subfields"]]
    isbn_lookup.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    assert isbn_lookup._bn_fetch(WISH) is None


def test_google_only_counts_the_asked_isbn(net):
    other = json.loads(json.dumps(GOOGLE_FOX))
    other["items"][0]["volumeInfo"]["industryIdentifiers"] = [{"type": "ISBN_13", "identifier": "9780000000019"}]
    net.google = (200, other)
    assert isbn_lookup._google_fetch(FOX) is None
    net.google = (200, GOOGLE_FOX)
    rec = isbn_lookup._google_fetch(FOX)
    assert rec["description"] == "Boggis, Bunce and Bean are three very nasty farmers."
    assert rec["cover_url"].startswith("https://") and "edge=curl" not in rec["cover_url"]


def test_series_numbers():
    assert isbn_lookup.split_series("Strażnik ; 1") == ("Strażnik", "1")
    assert isbn_lookup.split_series("Saga (t. 3)") == ("Saga", "3")
    assert isbn_lookup.split_series("Discworld - Book 4") == ("Discworld", "4")
    assert isbn_lookup.split_series("Fahrenheit 451") == ("Fahrenheit 451", None)  # a number in the name stays
    for text, name, volume in (
            ("Harbor Tales, #2", "Harbor Tales", "2"), ("Harbor Tales ; bk. 23", "Harbor Tales", "23"),
            ("Harbor Tales, no. 5", "Harbor Tales", "5"), ("Berliner Bibliothek, Bd. 3", "Berliner Bibliothek", "3"),
            ("Contes du port, tome 3", "Contes du port", "3"), ("Harbor Tales, Part VIII", "Harbor Tales", "8"),
            ("Strażnik [t. 4]", "Strażnik", "4"), ("Strażnik, cz. 2", "Strażnik", "2"), ("Strażnik t. XII", "Strażnik", "12"),
            ("Harbor Tales vol. 1.5", "Harbor Tales", "1.5"), ("Harbor Tales (No. #7)", "Harbor Tales", "7")):
        assert isbn_lookup.split_series(text) == (name, volume), text
    # a number, a year or a Roman numeral that belongs to the name; a mark alone; nothing at all
    for text in ("Seria 5", "Klub, 2033", "Catch 22", "Henry V", "Harbor Tales, X", "Volume I", "Part VIII", "vol. 2",
                 "Casino 21", "Apollo 13", "Mix"):
        assert isbn_lookup.split_series(text) == (text.strip("."), None), text
    assert isbn_lookup.split_series("") == isbn_lookup.split_series(None) == (None, None)
    long = "Harbor vol. " * 5000
    assert isbn_lookup.split_series(long)[1] is None


# --- politeness: cache, pause -----------------------------------------------------------------------------------

def test_answers_are_cached_and_a_refusal_pauses_the_source(net, books):
    net.google = (429, {"error": {"code": 429}})
    _lookup(books[0])
    first = len(net.calls)
    assert net.count("googleapis.com") == 1 and net.count("data.bn.org.pl") == 0  # BN only for Polish books
    with session_scope() as db:
        assert isbn_lookup.paused_until("google") > 0
        assert "google" in settings_store.get_setting(db, isbn_lookup.SETTING_PAUSE)  # survives a restart
        assert db.get(IsbnCache, f"google:{FOX}") is None  # a refusal is never cached
        assert db.get(IsbnCache, f"openlibrary:{FOX}") is not None
        c = db.get(Comic, books[0])
        assert c.isbn_lookup == "found" and json.loads(c.isbn_meta_json)["sources"]["google"] == "unavailable"
        c.isbn_lookup, c.summary = None, None
    _lookup(books[0])  # the cache answers, the paused source is not asked
    assert net.calls[first:] == []


def test_a_source_that_does_not_know_the_isbn_is_cached_as_a_miss(net, books):
    with session_scope() as db:
        assert isbn_lookup.record(db, "bn", "9780000000019") is None
        assert json.loads(db.get(IsbnCache, "bn:9780000000019").payload) == {"none": True}
    n = len(net.calls)
    with session_scope() as db:
        assert isbn_lookup.record(db, "bn", "9780000000019") is None
    assert len(net.calls) == n


# --- what is filled ---------------------------------------------------------------------------------------------

def test_fills_only_empty_unlocked_fields_and_records_the_source(net, books):
    net.google = (200, GOOGLE_FOX)
    with session_scope() as db:
        c = db.get(Comic, books[0])
        c.year = 2001  # the file's own year stays
        c.publisher_name = "Owner Press"
        lock(c, "publisher_name")
    filled = _lookup(books[0])
    with session_scope() as db:
        c = db.get(Comic, books[0])
        assert c.year == 2001 and c.publisher_name == "Owner Press"
        assert c.summary == "Boggis, Bunce and Bean are three very nasty farmers."  # Google's blurb first
        assert (c.language, c.language_source) == ("en", "isbn") and c.print_pages == 96  # Open Library first
        assert c.page_count == 0  # the file's own page count (the reader's) is never touched
        assert book_authors.book_names(c) == ["Roald Dahl"]
        meta = isbn_lookup.detail(c)
        assert meta["fields"]["summary"] == "google" and meta["fields"]["print_pages"] == "openlibrary"
        assert "year" not in meta["fields"] and "publisher_name" not in meta["fields"]
        assert set(filled) >= {"summary", "language", "print_pages", "authors"}


def test_polish_book_takes_the_national_library_first_and_its_cycle(net, books, polish_install):
    net.wish_volume = "t. 1"
    filled = _lookup(books[1])
    with session_scope() as db:
        c = db.get(Comic, books[1])
        assert c.print_pages == 330 and c.publisher_name == "SuperNOWA" and c.language == "pl"
        assert (c.series_name, c.number) == ("Strażnik", "1") and "series" in filled  # the stand-in is replaced
        assert {t.name for t in c.tags} >= {"Fantasy", "Opowiadania"}  # SUBJECTS_PL on a Polish install
        assert isbn_lookup.detail(c)["fields"]["series"] == "bn"


def test_authors_and_cycle_go_through_part_1s_helpers(net, books):
    """0.56 integration: the catalogue's author is linked to an author entity at once (book_authors), the cycle
    moves the book into the cycle's series at once (book_cycles.set_from_source), and a book already in a cycle
    keeps it."""
    from app.models import BookAuthor, Series

    net.google = (200, GOOGLE_FOX)
    net.wish_volume = "1"
    _lookup(books[0])
    filled = _lookup(books[1])
    with session_scope() as db:
        fox = db.get(Comic, books[0])
        assert db.scalar(select(BookAuthor).where(BookAuthor.comic_id == fox.id)) is not None
        wish = db.get(Comic, books[1])
        assert "series" in filled and db.get(Series, wish.series_id).name == "Strażnik"
        wish.series_name, wish.isbn_lookup = "Zz056 Other Cycle", None
    assert "series" not in _lookup(books[1])
    with session_scope() as db:
        assert db.get(Comic, books[1]).series_name == "Zz056 Other Cycle"
        db.execute(delete(BookAuthor).where(BookAuthor.comic_id.in_(books)))
        book_authors.prune(db)


def test_subjects_never_bring_an_ignored_tag_and_prefer_existing_spellings(net, books):
    with session_scope() as db:
        db.add(IgnoredTag(key=tag_key("Fantasy"), name="Fantasy"))
        db.add(Tag(name="Zz056 Foxes", kind="tag"))
        db.flush()
        assert isbn_lookup.subject_tags(db, ["zz056 foxes", "Accessible book", "Science Fiction"]) == \
            ["Zz056 Foxes", "Science fiction"]  # English install: SUBJECTS_EN (Polish: tests/test_install_language.py)
    _lookup(books[1])
    with session_scope() as db:
        names = {t.name.casefold() for t in db.get(Comic, books[1]).tags}
        assert "fantasy" not in names and "short stories" in names  # SUBJECTS_EN on an English install


def test_the_owners_series_and_tags_stay(net, books):
    with session_scope() as db:
        c = db.get(Comic, books[1])
        c.series_name = "Saga of the owner"
        lock(c, "series_name")
        lock(c, "default_tags", "genres")  # 1.3: the subjects are genres: the user's genres keep them out
    _lookup(books[1])
    with session_scope() as db:
        c = db.get(Comic, books[1])
        assert c.series_name == "Saga of the owner" and not c.tags


# --- covers -----------------------------------------------------------------------------------------------------

def test_placeholder_is_recognised_also_for_books_scanned_before(books):
    assert isbn_lookup._looks_like_placeholder(placeholder_cover("Some Title", "Some Author"))
    assert not isbn_lookup._looks_like_placeholder(_jpeg(480, 720))
    with session_scope() as db:
        c = db.get(Comic, books[0])
        c.cover_source, c.cover_width, c.cover_height = None, 480, 720
        pages.store_cover(c, placeholder_cover("Zz056 Fox"))
        assert isbn_lookup.has_placeholder(c) and isbn_lookup.cover_wanted(c)
        pages.store_cover(c, _jpeg(480, 720))
        assert not isbn_lookup.has_placeholder(c)


def test_online_cover_replaces_a_placeholder_and_survives_a_cache_loss(net, books):
    with session_scope() as db:
        db.get(Comic, books[0]).cover_source = "placeholder"
    assert "cover" in _lookup(books[0])
    with session_scope() as db:
        c = db.get(Comic, books[0])
        assert c.cover_source == "openlibrary" and isbn_lookup.online_cover_path(c.id).exists()
        assert (c.cover_width, c.cover_height) == (600, 900)  # the file's own cover data stay the file's
        from app.api.common import cover_url

        assert cover_url(c).endswith("-openlibrary")  # a new address: the browser fetches the new cover
        pages.cover_path(c).unlink()
        n = len(net.calls)
        assert Image.open(io.BytesIO(pages.cover_bytes(c))).size == (400, 600) and pages.cover_path(c).exists()
        assert len(net.calls) == n  # rebuilt from the kept copy, nothing asked, the book file not read


def test_cover_rules(net, books):
    with session_scope() as db:
        c = db.get(Comic, books[0])
        assert not isbn_lookup.cover_wanted(c)  # a good file cover (600x900)
        c.cover_width, c.cover_height = 200, 300  # a poor one: wanted, taken only with twice its pixels
        assert isbn_lookup.cover_wanted(c)
        assert isbn_lookup.cover_better(c, (400, 600)) and not isbn_lookup.cover_better(c, (240, 320))
        c.cover_source = "placeholder"
        lock(c, "cover_page")  # the owner chose the cover: never replaced
        assert not isbn_lookup.cover_wanted(c)


def test_rescan_keeps_the_online_cover_only_over_a_missing_or_worse_file_cover(net, books):
    with session_scope() as db:
        c = db.get(Comic, books[0])
        c.cover_source = "placeholder"
    _lookup(books[0])
    with session_scope() as db:
        c = db.get(Comic, books[0])
        online, source = isbn_lookup.cover_for_scan(c, None)
        assert online is not None and source == "openlibrary"
        online, source = isbn_lookup.cover_for_scan(c, _jpeg(150, 200))
        assert online is not None and source == "openlibrary"
        online, source = isbn_lookup.cover_for_scan(c, _jpeg(600, 900))  # the file got a good cover
        assert online is None and source == "file" and not isbn_lookup.online_cover_path(c.id).exists()


# --- the job, the owner's button, the editor --------------------------------------------------------------------

class Ctx:
    def __init__(self):
        self.failed = []

    def update(self, **kw):
        pass

    def fail_item(self, item, error):
        self.failed.append((item, error))


def test_job_fills_waiting_books_and_stops_when_no_source_answers(net, books):
    result = jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": books})
    assert result.startswith("Found 2 of 2 books")
    with session_scope() as db:
        assert {db.get(Comic, i).isbn_lookup for i in books} == {"found"}
        for i in books:
            db.get(Comic, i).isbn_lookup = None
            db.get(Comic, i).summary = None
        db.execute(delete(IsbnCache))
    for source in isbn_lookup.SOURCES:
        isbn_lookup.pause(source, 600, "test")
    n = len(net.calls)
    result = jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": books})
    assert "stopped" in result and len(net.calls) == n
    with session_scope() as db:
        assert db.get(Comic, books[0]).isbn_lookup is None  # waits for the next run


def test_background_pass_is_paused_with_background_work_and_respects_the_setting(net, books, monkeypatch):
    assert jobs.lane_of("isbn_lookup") == "main" and jobs.pausable("isbn_lookup", jobs.TIER_BACKGROUND)
    assert not jobs.pausable("isbn_lookup", jobs.TIER_OWNER)
    assert "isbn_lookup" in jobs.AUTO_RESUME and "isbn_lookup" not in jobs.FILE_CHANGING
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **kw: queued.append(t) or 1)
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, False)
        settings_store.set_setting(db, isbn_lookup.SETTING_AT, 0)
    assert isbn_lookup.queue_if_due() is None
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_AUTO, True)
    assert isbn_lookup.queue_if_due() == 1 and queued == ["isbn_lookup"]
    assert isbn_lookup.queue_if_due() is None  # at most once an hour


def _client(app) -> TestClient:
    from app.security import hash_password

    with session_scope() as db:
        if db.scalar(select(User).where(User.username == "isbn056")) is None:
            db.add(User(username="isbn056", password_hash=hash_password("isbn056-pass-1"), is_admin=True))
    client = TestClient(app)
    client.__enter__()
    assert client.post("/api/auth/login", json={"username": "isbn056", "password": "isbn056-pass-1"},
                       headers=H).status_code == 200
    return client


def test_owner_button_editor_isbn_and_file_cover(net, books):
    from app.main import app

    client = _client(app)
    res = client.post(f"/api/comics/{books[0]}/isbn-lookup", headers=H)
    assert res.status_code == 200
    with session_scope() as db:
        job = db.get(Job, res.json()["job_id"])
        assert job.type == "isbn_lookup" and job.priority == jobs.TIER_OWNER
        assert json.loads(job.params_json) == {"comic_ids": [books[0]], "fresh": True}
        job.status = "done"
        c = db.get(Comic, books[0])
        c.isbn_lookup = "found"
    detail = client.get(f"/api/comics/{books[0]}", headers=H).json()
    assert detail["isbn_lookup"]["status"] == "found"
    # the owner types another ISBN: looked up again
    assert client.patch(f"/api/comics/{books[0]}", json={"isbn": "978-0-00-000001-9"}, headers=H).status_code == 200
    with session_scope() as db:
        c = db.get(Comic, books[0])
        assert (c.isbn, c.isbn_lookup) == ("9780000000019", None)
        c.isbn = FOX
        c.cover_source = "placeholder"
    _lookup(books[0])
    res = client.post(f"/api/comics/{books[0]}/cover/file", headers=H)  # the file has no readable cover
    assert res.status_code == 200 and res.json()["cover_source"] == "placeholder"
    with session_scope() as db:
        c = db.get(Comic, books[0])
        assert "cover_page" in json.loads(c.locked_fields_json) and not isbn_lookup.online_cover_path(c.id).exists()
        assert not isbn_lookup.cover_wanted(c)  # the owner's choice: no lookup brings it back
    client.__exit__(None, None, None)
