"""The ISBN lookup for library comics (fill-only, ComicVine first, the description as a proposal)
and the ISSN of magazines (services/issn.py: read from the file; services/isbn_lookup.py: the National Library's
serial record). No network: the fake internet of test_v0_56_isbn_lookup plus the National Library's answers for two
magazine ISSNs, recorded once and edited afterwards (tests/fixtures/isbn/bn_issn_*.json, holdings fields left out;
titles, people, ISSNs and catalogue ids are invented, the structure is as recorded)."""

import json
import zipfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select

from app import jobs
from app.db import session_scope
from app.models import Comic, Job, Library, Proposal, Publisher, Series
from app.services import isbn_lookup, issn
from app.services.library import lock
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_v0_56_isbn_lookup import FIX, FOX, Ctx, H, Net, _client

QXA, MDW = "1499-0105", "1499-0113"


class Net2(Net):
    """The 0.56 fake internet, and the National Library answering the two recorded ISSNs."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "data.bn.org.pl" in url and "isbnIssn=" in url:
            value = url.split("isbnIssn=")[1].split("&")[0]
            f = FIX / f"bn_issn_{value}.json"
            if f.exists():
                self.calls.append(url)
                return httpx.Response(200, content=f.read_bytes())
        return super().__call__(request)


@pytest.fixture
def net(monkeypatch):
    from app import settings_store
    from app.models import IsbnCache

    fake = Net2()
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", httpx.MockTransport(fake))
    isbn_lookup.reset_state()
    with session_scope() as db:
        db.execute(delete(IsbnCache))
        settings_store.set_setting(db, isbn_lookup.SETTING_PAUSE, {})
    yield fake
    isbn_lookup.reset_state()


# --- ISSN: numbers and files -------------------------------------------------------------------------------------

def test_issn_check_digit_and_forms():
    assert issn.normalize_issn("14990105") == QXA and issn.normalize_issn("1499 0113") == MDW
    assert issn.normalize_issn("1499-0106") is None  # wrong check digit
    assert issn.normalize_issn("0317-8471") == "0317-8471" and issn.normalize_issn("2434-561x") == "2434-561X"
    assert issn.normalize_issn("0000-0000") is None and issn.normalize_issn(None) is None


def test_issn_only_after_a_label():
    # texts in the shapes magazine pages have: "ISSN 1499-0105 INDEX 300017", and an EPUB page
    # where the number sits in another span than the label
    assert issn.find_all("ISSN 1499-0105 INDEX 300017 \r") == [QXA]
    assert issn.find_all('ISSN </span><span class="x">1499-0113</span>') == [MDW]
    assert issn.find_all("e-ISSN: 1499–0113; ISSN (online) 1499 0105") == [MDW, QXA]
    assert issn.find_all("Nakład 1499-0105 egz., tel. 14990113") == []  # no label: not an ISSN
    assert issn.find_all("ISSN 1499-0106") == []
    assert issn.find_all("urn:issn:1499-0113") == [MDW]
    # words between the label and the number say which ISSN it is
    for text in ("ISSN nr 1499-0113", "ISSN Nr. 1499-0113", "ISSN No. 1499-0113", "ISSN n° 1499-0113", "issn=1499-0113",
                 "ISSN Print: 1499-0113", "ISSN print edition: 1499-0113", "ISSN (Printed edition only) 1499-0113",
                 "ISSN - 1499-0113", "ISSN – 1499 - 0113", "ISSN-1499-0113", "pISSN 1499-0113", "p-ISSN: 14990113"):
        assert issn.find_all(text) == [MDW], text
    # other words, other numbers, letters around them: no ISSN
    for text in ("ISSN phone 1499-0113", "ISSN, page 1499-0113", "ISSN no. 81499-0113", "ISSN 1499-01135", "ISSN online",
                 "WISSNO 1499-0113", "ISSN printer 1499-0113", "ISSN number: not assigned; tel. 1499-0113"):
        assert issn.find_all(text) == [], text


def _epub(path: Path, *, identifier: str | None = None, masthead: str = "") -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml",
                    '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        ident = f'<dc:identifier opf:scheme="ISSN">{identifier}</dc:identifier>' if identifier else \
            '<dc:identifier id="bookid">urn:uuid:1234</dc:identifier>'
        zf.writestr("OEBPS/content.opf", f'<package><metadata>{ident}</metadata><manifest>'
                    '<item id="c" href="cover.xhtml"/><item id="s" href="137_04-05_Spis.xhtml"/>'
                    '<item id="a" href="article.xhtml"/></manifest><spine><itemref idref="c"/>'
                    '<itemref idref="s"/><itemref idref="a"/></spine></package>')
        zf.writestr("OEBPS/cover.xhtml", "<html><body>Cover</body></html>")
        zf.writestr("OEBPS/137_04-05_Spis.xhtml", f"<html><body>{masthead}</body></html>")
        zf.writestr("OEBPS/article.xhtml", "<html><body>Advert: ISSN 1499-0105</body></html>")
    return path


def test_epub_identifier_then_masthead(tmp_path):
    assert issn.epub(_epub(tmp_path / "a.epub", identifier=MDW)) == [MDW]
    got = issn.epub(_epub(tmp_path / "b.epub", masthead='Wydawca ... ISSN </span><span>1499-0113</span>'))
    assert got == [MDW]  # the masthead's, not the advert's further on
    assert issn.epub(_epub(tmp_path / "c.epub")) == [QXA]  # nothing earlier: the only one found
    (tmp_path / "bad.epub").write_bytes(b"not a zip")
    assert issn.epub(tmp_path / "bad.epub") == []


def test_pdf_xmp_and_scan_reading(tmp_path):
    pdf = tmp_path / "m.pdf"
    pdf.write_bytes(b"%PDF-1.4\n<x:xmpmeta><prism:issn>1499-0113</prism:issn></x:xmpmeta>\n%%EOF")
    assert issn.xmp(pdf) == [MDW]
    assert issn.from_pdf_scan({"Subject": "x"}, "ISSN 1499-0105", pdf) == [QXA]  # the text first, no XMP read
    assert issn.from_pdf_scan({}, "", pdf) == [MDW]


def test_apply_keeps_a_manual_lock_and_resets_the_lookup():
    c = Comic(path="/x", file_name="x.pdf", isbn_lookup="found")
    assert issn.apply(c, ["14990105"]) and (c.issn, c.isbn_lookup, c.issn_checked) == (QXA, None, True)
    c.isbn_lookup = "found"
    assert not issn.apply(c, []) and c.issn == QXA and c.isbn_lookup == "found"  # nothing found: kept
    lock(c, "issn")
    assert not issn.apply(c, [MDW]) and c.issn == QXA


# --- the National Library by ISSN ---------------------------------------------------------------------------------

def test_national_library_serial_record(net):
    rec = isbn_lookup._bn_issn_fetch(MDW)
    assert rec["title"] == "Mechanika dla Wszystkich" and rec["language"] == "pl" and rec["year"] == 1996
    assert rec["publisher"] == '"ZTX-Korporacja" Sp. z o.o' and rec["frequency"] == "Miesięcznik"
    assert "Mechanika" in rec["subjects"] and rec["url"].endswith("id=1400017")
    # QX-Arena: three records name the ISSN, two of them (special editions) only as $y: the main one counts
    rec = isbn_lookup._bn_issn_fetch(QXA)
    assert rec["title"].startswith("QX-Arena") and rec["publisher"] == "Zq Games Media SA"
    assert rec["url"].endswith("id=1600029")
    assert isbn_lookup._bn_issn_fetch("2434-561X") is None  # the catalogue has none
    assert all("isbnIssn=" in u and "-" in u.split("isbnIssn=")[1] for u in net.calls if "bn.org.pl" in u)


@pytest.fixture
def magazines(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "magazine", Library.is_dump.is_(False)))
        made = lib is None
        if made:
            lib = Library(name="Magazines", path=str(libs / "Magazines"), kind="magazine", sort_order=7)
            db.add(lib)
            db.flush()
        series = Series(library_id=lib.id, key="zz-mechanika-dla-wszystkich", name="Zz Mechanika dla Wszystkich")
        db.add(series)
        db.flush()
        path = tmp_path / "Zz MdW 012 (2025-12).pdf"
        path.write_bytes(b"%PDF-1.4\n%%EOF")
        c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".pdf", format="issue",
                  series_name=series.name, series_id=series.id, number="12", year=2025, month=12, issn=MDW,
                  issn_checked=True, meta_status="skipped")
        db.add(c)
        db.flush()
        ids = (c.id, series.id, lib.id, made)
    yield ids
    with session_scope() as db:
        c = db.get(Comic, ids[0])
        if c is not None:
            c.tags = []
            db.delete(c)
        db.flush()
        db.execute(delete(Series).where(Series.id == ids[1]))
        if ids[3]:
            db.execute(delete(Library).where(Library.id == ids[2]))


def test_magazine_is_filled_from_the_serial_record_only_where_empty(net, magazines):
    cid, sid, _lib, _made = magazines
    with session_scope() as db:
        assert cid in isbn_lookup.waiting_ids(db)
        c = db.get(Comic, cid)
        assert isbn_lookup.item_kind(c) == "magazine" and isbn_lookup.sources_for(c) == ("bn",)
        assert set(isbn_lookup.wanted(db, c)) == {"publisher_name", "language", "tags", "series_description"}
    result = jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [cid]})
    assert result.startswith("Found 1 of 1")
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.publisher_name, c.language, c.isbn_lookup) == ("ZTX-Korporacja", "pl", "found")
        assert (c.number, c.year, c.month) == ("12", 2025, 12)  # the issue's own naming stays
        series = db.get(Series, sid)
        assert series.publisher_id is not None and db.get(Publisher, series.publisher_id).name == "ZTX-Korporacja"
        assert series.description is None  # the record has no summary (520): nothing invented
        meta = json.loads(c.isbn_meta_json)
        assert meta["issn"] == MDW and meta["fields"]["publisher_name"] == "bn" and meta["sources"] == {"bn": "found"}
        info = isbn_lookup.detail(c)
        assert info["by"] == "issn" and info["kind"] == "magazine" and info["links"]["bn"].endswith("id=1400017")
    # only the National Library was asked, and only once (the cache serves the other issues of the magazine)
    assert [u for u in net.calls if "openlibrary" in u or "googleapis" in u] == []


def test_magazine_manual_edits_stay(net, magazines):
    cid, *_ = magazines
    with session_scope() as db:
        c = db.get(Comic, cid)
        c.publisher_name = "Own Publisher"
        lock(c, "publisher_name")
        lock(c, "language")
        answer = isbn_lookup.ask(db, c)
        isbn_lookup.apply(db, c, answer)
        assert c.publisher_name == "Own Publisher" and c.language is None


def test_magazines_button(net, magazines):
    from app.main import app

    cid, *_ = magazines
    client = _client(app)
    try:
        res = client.post(f"/api/comics/{cid}/isbn-lookup", headers=H)
        assert res.status_code == 200
        with session_scope() as db:
            job = db.get(Job, res.json()["job_id"])
            assert job.type == "isbn_lookup" and json.loads(job.params_json)["comic_ids"] == [cid]
            job.status = "done"
        detail = client.get(f"/api/comics/{cid}", headers=H).json()
        assert detail["issn"] == MDW and detail["isbn_lookup"]["by"] == "issn"
    finally:
        client.__exit__(None, None, None)


def test_issn_read_job_and_start_queue(magazines, tmp_path, monkeypatch):
    from app import main

    cid, *_ = magazines
    with session_scope() as db:
        c = db.get(Comic, cid)
        c.issn, c.issn_checked = None, False
        Path(c.path).write_bytes(b"%PDF-1.4\n<x:xmpmeta><prism:issn>1499-0105</prism:issn></x:xmpmeta>\n%%EOF")
        assert cid in issn.unread_ids(db)
        # an earlier test file may have left such a job waiting in the shared test database, or issues not read yet:
        # this test is about a start with none
        from sqlalchemy import update

        from app.models import Job

        db.execute(update(Job).where(Job.type == "issn_read", Job.status.in_(("queued", "running")))
                   .values(status="done"))
        db.execute(update(Comic).where(Comic.id != cid).values(issn_checked=True))
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, *a, **kw: queued.append(t) or 1)
    main._issn_read()
    assert queued == ["issn_read"]
    assert jobs.lane_of("issn_read") == "main" and "issn_read" in jobs.AUTO_RESUME
    assert "issn_read" not in jobs.FILE_CHANGING
    result = jobs.HANDLERS["issn_read"](Ctx(), {"comic_ids": [cid]})
    assert result == "ISSN found for 1 of 1"
    with session_scope() as db:
        c = db.get(Comic, cid)
        assert (c.issn, c.issn_checked, c.isbn_lookup) == (QXA, True, None)
        assert cid not in issn.unread_ids(db)
    queued.clear()
    main._issn_read()
    assert queued == []


# --- comics ------------------------------------------------------------------------------------------------------

@pytest.fixture
def comics(libs, tmp_path):  # noqa: F811
    ids = []
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        for name, status in (("Zz Fantastic Fox TPB", "matched"), ("Zz Fantastic Fox Waiting", "pending")):
            path = tmp_path / f"{name}.cbz"
            path.write_bytes(b"x")
            c = Comic(path=str(path), library_id=lib.id, file_name=path.name, file_ext=".cbz", format="tpb",
                      series_name=name, title=name, isbn=FOX, isbn_source="comicinfo", meta_status=status,
                      cover_source=None, cover_width=600, cover_height=900, publisher_name=None,
                      summary=None, creators_json=json.dumps({"writer": ["Cv Writer"]}))
            db.add(c)
            db.flush()
            ids.append(c.id)
    yield ids
    with session_scope() as db:
        db.execute(delete(Proposal).where(Proposal.comic_id.in_(ids)))
        for cid in ids:
            c = db.get(Comic, cid)
            if c is not None:
                c.tags = []
                db.delete(c)


def test_comics_wait_for_comicvine_and_fill_only_empty_fields(net, comics):
    done, waiting = comics
    with session_scope() as db:
        ids = isbn_lookup.waiting_ids(db)
        assert done in ids and waiting not in ids  # ComicVine / the AI first
        c = db.get(Comic, done)
        assert isbn_lookup.item_kind(c) == "comic"
        assert isbn_lookup.wanted(db, db.get(Comic, waiting)) == []
        c.year = 2001  # ComicVine's year: stays
        lock(c, "publisher_name")
        assert isbn_lookup.wanted(db, c) == ["summary", "print_pages"]
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [done]})
    with session_scope() as db:
        c = db.get(Comic, done)
        assert c.year == 2001 and c.publisher_name is None and c.print_pages == 96
        assert c.summary is None  # a description is a proposal, never written by the lookup
        assert json.loads(c.creators_json) == {"writer": ["Cv Writer"]} and not c.tags  # no authors, no tags
        assert c.cover_source is None  # no cover for a comic
        p = db.scalar(select(Proposal).where(Proposal.comic_id == done, Proposal.kind == "description"))
        assert p is not None and p.status == "pending" and p.source.startswith("isbn:") and json.loads(p.payload_json)["text"]
        info = isbn_lookup.detail(c)
        assert info["kind"] == "comic" and info["proposed"] == {"summary": p.source.split(":", 1)[1]}
        assert info["fields"] == {"print_pages": "openlibrary"}
        # a waiting proposal: no second one
        assert "summary" not in isbn_lookup.wanted(db, c)


def test_comic_year_and_publisher_when_empty(net, comics):
    done, _ = comics
    with session_scope() as db:
        c = db.get(Comic, done)
        filled = isbn_lookup.apply(db, c, isbn_lookup.ask(db, c))
        assert set(filled) == {"year", "publisher_name", "print_pages"}
        assert (c.year, c.publisher_name) == (1988, "Puffin")


def test_comic_button(net, comics):
    from app.main import app

    done, _ = comics
    client = _client(app)
    try:
        res = client.post(f"/api/comics/{done}/isbn-lookup", headers=H)
        assert res.status_code == 200
        with session_scope() as db:
            db.get(Job, res.json()["job_id"]).status = "done"
            db.get(Comic, done).isbn = None
        assert client.post(f"/api/comics/{done}/isbn-lookup", headers=H).status_code == 400
    finally:
        client.__exit__(None, None, None)



def test_a_rejected_catalogue_description_never_comes_back(net, comics):
    """0.90: the catalogue's description was rejected; the next lookup (a reset, a new key) offered
    the same text again, and a lookup run twice could add it twice."""
    done, _ = comics
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [done]})
    with session_scope() as db:
        [p] = db.scalars(select(Proposal).where(Proposal.comic_id == done, Proposal.kind == "description"))
        p.status = "rejected"
        db.get(Comic, done).isbn_lookup = None  # asked again (e.g. a Google key was saved)
    jobs.HANDLERS["isbn_lookup"](Ctx(), {"comic_ids": [done]})
    with session_scope() as db:
        rows = list(db.scalars(select(Proposal).where(Proposal.comic_id == done, Proposal.kind == "description")))
        assert [r.status for r in rows] == ["rejected"]
        # an applied one that was later emptied: not offered again either; another text would be
        rows[0].status = "applied"
        assert isbn_lookup._proposed_before(db, done, json.loads(rows[0].payload_json)["text"] + "  ")
        assert not isbn_lookup._proposed_before(db, done, "A different description from another catalogue.")
        rows[0].payload_json = json.dumps({"text": "The user's own words", "_edited": True})
        assert isbn_lookup._proposed_before(db, done, "Anything the catalogue says")


# --- 0.90: an ISSN is corrected by hand; a stray ISSN fills its issue only ------------------------------------

def test_an_issn_is_edited_and_cleared_by_hand(net, magazines):
    from app.main import app
    from app.services.library import locked_fields

    cid, *_ = magazines
    client = _client(app)
    try:
        with session_scope() as db:
            db.get(Comic, cid).isbn_lookup = "found"
        assert client.patch(f"/api/comics/{cid}", json={"issn": "1499-0106"}, headers=H).status_code == 400
        assert client.patch(f"/api/comics/{cid}", json={"issn": " 1499 0105 "}, headers=H).status_code == 200
        with session_scope() as db:
            c = db.get(Comic, cid)
            assert (c.issn, c.isbn_lookup) == (QXA, None) and "issn" in locked_fields(c)
            assert not issn.apply(c, [MDW]) and c.issn == QXA  # a rescan keeps the manual value
        assert client.patch(f"/api/comics/{cid}", json={"issn": ""}, headers=H).status_code == 200
        with session_scope() as db:
            c = db.get(Comic, cid)
            assert c.issn is None and "issn" in locked_fields(c) and cid not in isbn_lookup.waiting_ids(db)
    finally:
        client.__exit__(None, None, None)


def test_an_issn_fills_the_series_only_when_it_is_the_series_serial(net, magazines, tmp_path):
    cid, sid, lib_id, _made = magazines
    with session_scope() as db:
        path = tmp_path / "Zz MdW 013.pdf"
        path.write_bytes(b"%PDF-1.4\n%%EOF")
        other = Comic(path=str(path), library_id=lib_id, file_name=path.name, file_ext=".pdf", format="issue",
                      series_name="Zz Mechanika dla Wszystkich", series_id=sid, number="13", issn=QXA,
                      issn_checked=True, meta_status="skipped")  # an advert's ISSN read from one issue
        db.add(other)
        db.flush()
        other_id = other.id
    try:
        with session_scope() as db:
            c = db.get(Comic, other_id)
            assert not isbn_lookup.speaks_for_series(db, c, {"title": "QX-Arena : magazyn"})  # 1 of 2, other title
            isbn_lookup.apply(db, c, isbn_lookup.ask(db, c))
            assert c.publisher_name == "Zq Games Media"  # the issue itself (the name cleaned)
            assert db.get(Series, sid).publisher_id is None  # not the series
        with session_scope() as db:
            # the series' own serial: its title matches the series name (main title, folded)
            series = db.get(Series, sid)
            series.name = "Mechanika dla Wszystkich"
            mine = db.get(Comic, cid)
            assert isbn_lookup.speaks_for_series(db, mine, {"title": "Mechanika dla Wszystkich : miesięcznik"})
            series.name = "Zz Mechanika dla Wszystkich"
            assert not isbn_lookup.speaks_for_series(db, mine, {"title": "Mechanika dla Wszystkich"})
            db.get(Comic, other_id).issn = MDW  # now both issues share it: the majority speaks for the series
        with session_scope() as db:
            mine = db.get(Comic, cid)
            assert isbn_lookup.speaks_for_series(db, mine, None)
            answer = isbn_lookup.ask(db, mine)  # no write open while the catalogue answers
            isbn_lookup.apply(db, mine, answer)
            assert db.get(Publisher, db.get(Series, sid).publisher_id).name == "ZTX-Korporacja"
    finally:
        with session_scope() as db:
            db.execute(delete(Comic).where(Comic.id == other_id))
