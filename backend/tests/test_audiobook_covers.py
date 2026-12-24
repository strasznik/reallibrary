"""Covers of audiobooks without one, from a linked book or online (services/audiobook_covers.py).

No network: an httpx.MockTransport stands for Apple's iTunes Search API, Open Library and Google Books. The answers
follow the shapes the real services give (iTunes: ``wrapperType`` "audiobook", ``collectionName``,
``artistName``, ``artworkUrl100``; Open Library ``search.json``: ``title``, ``author_name``, ``cover_i``). Every name
below is made up; the "common-shape" cases follow metadata layouts audiobooks often have (a volume-only title with
"Series - Author" in the author field, a surname-first author, a noise tag title in a folder named after the book
with the author's initials, a "Series - Tom N" title)."""

import errno
import io
import json
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import httpx
import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Audiobook, AudioLink, Job, utcnow
from app.services import audiobook_covers as covers
from app.services import audiobooks, isbn_lookup, library_disk
from tests.test_audiobooks import (
    _admin,
    _audio_lib,
    _book,
    _dump,
    _folder_book,
    _row,
    _scan,
)
from tests.test_fast_accept import _Ctx
from tests.test_file_safety_0_26 import H
from tests.test_library_disk import shelf  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles


def _jpeg(w: int, h: int, colour=(30, 90, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, "JPEG")
    return buf.getvalue()


ART = "https://is1-ssl.mzstatic.com/image/thumb/Music1/v4/aa/bb/{n}/cover.jpg/100x100bb.jpg"


def _itunes(title: str, artist: str, n: int = 1) -> dict:
    return {"wrapperType": "audiobook", "collectionName": title, "artistName": artist,
            "artworkUrl60": ART.format(n=n).replace("100x100", "60x60"), "artworkUrl100": ART.format(n=n)}


def _ol(title: str, authors: list[str], cover: int | None, subtitle: str | None = None) -> dict:
    doc = {"key": f"/works/OL{cover or 1}W", "title": title, "author_name": authors}
    if cover:
        doc["cover_i"] = cover
    if subtitle:
        doc["subtitle"] = subtitle
    return doc


class Net:
    """The fake internet: per search term what iTunes, Open Library and Google answer, pictures by address."""

    def __init__(self):
        self.calls: list[str] = []
        self.itunes: dict[str, list[dict]] = {}
        self.ol: dict[str, list[dict]] = {}
        self.google: list[dict] = []
        self.pictures: dict[str, bytes] = {}
        self.itunes_status = 200
        self.default_picture = _jpeg(600, 600)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        ua = request.headers["User-Agent"]
        assert ua.startswith("RealLibrary/")
        if "itunes.apple.com/search" in url:
            assert "github" not in ua  # the new source names the app only
            if self.itunes_status != 200:
                return httpx.Response(self.itunes_status)
            term = request.url.params["term"]
            assert request.url.params["media"] == "audiobook" and request.url.params["entity"] == "audiobook"
            results = next((v for k, v in self.itunes.items() if k in term), [])
            return httpx.Response(200, json={"resultCount": len(results), "results": results})
        if "openlibrary.org/search.json" in url:
            title = request.url.params["title"]
            docs = next((v for k, v in self.ol.items() if k in title), [])
            return httpx.Response(200, json={"numFound": len(docs), "docs": docs})
        if "googleapis.com/books/v1/volumes?" in url:
            return httpx.Response(200, json={"items": self.google})
        if "googleapis.com/books/v1/volumes/" in url:
            vid = url.split("/volumes/")[1].split("?")[0]
            return httpx.Response(200, json={"id": vid, "volumeInfo": {"imageLinks": {
                "thumbnail": "http://books.google.com/x?id=1&zoom=1", "large": f"http://books.google.com/x?id={vid}&zoom=3"}}})
        if "mzstatic.com" in url or "covers.openlibrary.org" in url or "books.google.com" in url:
            if url in self.pictures:
                return httpx.Response(200, content=self.pictures[url])
            if "covers.openlibrary.org" in url and "default=false" not in url:
                raise AssertionError("Open Library covers are asked with default=false")
            return httpx.Response(200, content=self.default_picture)
        return httpx.Response(404)

    def count(self, part: str) -> int:
        return sum(part in u for u in self.calls)


@pytest.fixture
def net(monkeypatch):
    fake = Net()
    transport = httpx.MockTransport(fake)
    monkeypatch.setattr(covers, "TRANSPORT", transport)
    monkeypatch.setattr(isbn_lookup, "TRANSPORT", transport)
    covers.reset_state()
    isbn_lookup.reset_state()
    with session_scope() as db:
        settings_store.set_setting(db, covers.SETTING_PAUSE, {})
        settings_store.set_setting(db, isbn_lookup.SETTING_PAUSE, {})
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, "")
        settings_store.set_setting(db, covers.SETTING_AUTO, True)  # off by default, these tests need it on
    yield fake
    covers.reset_state()
    isbn_lookup.reset_state()


def _ab(title, author, path="/lib/Audiobooks/X/Y", is_folder=True, lib_path="/lib/Audiobooks", dump=False):
    return NS(id=1, title=title, author=author, is_folder=is_folder, path=path,
              library=NS(path=lib_path, is_dump=dump, kind="dump" if dump else "audiobook"))


def _queries(a):
    with session_scope() as db:
        return covers.queries_for(db, a, set())


def _run(*ids, manual=False) -> str:
    return jobs.HANDLERS[covers.JOB](_Ctx(), {"audiobook_ids": list(ids), "manual": manual})


def _state(aid: int) -> dict:
    with session_scope() as db:
        return covers.state(db.get(Audiobook, aid))


def _mv(key):
    return key.main, key.volume


# --- reading the audiobook's parts --------------------------------------------------------------------------------

def test_work_keys_of_volumes_series_notes_and_noise():
    assert covers.work_key("Tom3") == covers.WorkKey("", 3, "tom3")
    for title in ("Kamienny Dwór. Tom 3", "Kamienny Dwór: Tom III", "Kamienny Dwór - Tom3", "Kamienny Dwór, tom 3",
                  "Kamienny Dwór Tom 3", "Kamienny dwór. T. 3", "Kamienny Dwór (3)"):
        key = covers.work_key(title)
        assert (key.main, key.volume) == ("kamienny dwor", 3), title
    # a series note in brackets is not this title's volume; a volume before a title is the series'
    assert _mv(covers.work_key("The Quiet Harbour (The Coast Saga, Book 2)")) == ("quiet harbour", None)
    assert _mv(covers.work_key("Tom 1 - Pierwsza Zima")) == ("pierwsza zima", None)
    assert _mv(covers.work_key("1984")) == ("1984", None)  # a bare year-like number is a title
    assert covers.search_title("Kamienny Dwór. Tom 3") == "Kamienny Dwór"
    assert covers.search_title("Tom 1 - Pierwsza Zima") == "Pierwsza Zima"


def test_common_shape_volume_title_with_series_and_author_in_one_field():
    """"Tom3" with the author field "<Series> - <Given Surname>": the person side is the author, the other the
    series, the title only volume 3 of it."""
    (q,) = _queries(_ab("Tom3", "Kamienny Dwór - Mirosław Zielnicki", path="/d/Audiobooks/Tom3", lib_path="/d", dump=True))
    assert (q.title, q.key.main, q.key.volume, q.author, q.series) == (
        "Kamienny Dwór", "kamienny dwor", 3, "Mirosław Zielnicki", "Kamienny Dwór")
    # the other order and a series in the folder above work too
    (q,) = _queries(_ab("Tom 3", "Mirosław Zielnicki - Kamienny Dwór", path="/lib/Audiobooks/Unknown Author/Tom 3"))
    assert (q.key.main, q.key.volume, q.author) == ("kamienny dwor", 3, "Mirosław Zielnicki")
    (q,) = _queries(_ab("Tom 3", "Mirosław Zielnicki", path="/lib/Audiobooks/Mirosław Zielnicki/Kamienny Dwór/Tom 3"))
    assert (q.key.main, q.key.volume, q.series) == ("kamienny dwor", 3, "Kamienny Dwór")


def test_common_shape_series_dash_volume_title():
    (q,) = _queries(_ab("Kamienny Dwór - Tom 4", "Mirosław Zielnicki",
                        path="/lib/Audiobooks/Mirosław Zielnicki/Kamienny Dwór - Tom 4"))
    assert (q.title, q.key.main, q.key.volume) == ("Kamienny Dwór", "kamienny dwor", 4)


def test_common_shape_surname_first_author_matches_given_name_first():
    (q,) = _queries(_ab("Latarnia", "Bocian Edward", path="/d/Audiobooks/Bocian Edward - Latarnia", lib_path="/d", dump=True))
    assert q.author == "Edward Bocian" and q.keys == {"bocian edward"}
    assert covers.matches(q, covers.Candidate("itunes", "Latarnia", ["Edward Bocian"], "u", audiobook=True))
    assert not covers.matches(q, covers.Candidate("itunes", "Latarnia", ["Edward Kowalski"], "u", audiobook=True))


def test_common_shape_noise_tag_title_falls_back_to_the_folder_without_author_initials():
    """A tag title that is noise ("Gl@s") in a folder named "<Book Title>-<author's initials>": the folder's title
    is the second query (the initials of "Wilk Otto" are OW / WO)."""
    qs = _queries(_ab("Gl@s", "Wilk Otto", path="/d/Audiobooks/Ciemna Dolina-OW", lib_path="/d", dump=True))
    assert [(q.title, q.key.main, q.keys) for q in qs] == [
        ("Gl@s", "gl s", {"otto wilk"}), ("Ciemna Dolina", "ciemna dolina", {"otto wilk"})]
    # initials of somebody else stay part of the name
    qs = _queries(_ab("Gl@s", "Wilk Otto", path="/d/Audiobooks/Ciemna Dolina-XY", lib_path="/d", dump=True))
    assert qs[1].title == "Ciemna Dolina-XY"


# --- the match rule -------------------------------------------------------------------------------------------------

def test_match_needs_the_same_title_volume_and_author():
    (q,) = _queries(_ab("Kamienny Dwór - Tom3", "Mirosław Zielnicki",
                        path="/lib/Audiobooks/Mirosław Zielnicki/Kamienny Dwór - Tom3"))
    ok = covers.Candidate("openlibrary", "Kamienny Dwór. T. 3", ["Mirosław Zielnicki"], "u")
    assert covers.matches(q, ok)
    assert not covers.matches(q, covers.Candidate("openlibrary", "Kamienny Dwór. T. 4", ["Mirosław Zielnicki"], "u"))
    assert not covers.matches(q, covers.Candidate("openlibrary", "Kamienny Dwór", ["Mirosław Zielnicki"], "u"))
    assert not covers.matches(q, covers.Candidate("openlibrary", "Kamienny Dwór. T. 3", ["Other Writer"], "u"))
    assert not covers.matches(q, covers.Candidate("openlibrary", "Kamienny Sad. T. 3", ["Mirosław Zielnicki"], "u"))
    # a subtitle carrying the volume (Open Library: title + subtitle)
    assert covers.matches(q, covers.Candidate("openlibrary", "Kamienny Dwór: Tom 3", ["Zielnicki, Mirosław"], "u"))


def test_without_an_author_only_the_same_title_of_an_audiobook_counts():
    (q,) = _queries(_ab("Cicha Przystań", None, path="/lib/Audiobooks/Cicha Przystań"))
    assert not q.keys
    assert covers.matches(q, covers.Candidate("itunes", "Cicha Przystań", ["Anyone"], "u", audiobook=True))
    assert not covers.matches(q, covers.Candidate("openlibrary", "Cicha Przystań", ["Anyone"], "u"))  # a book
    assert not covers.matches(q, covers.Candidate("itunes", "Cicha Przystań (Saga 1)", ["A"], "u", audiobook=True))


# --- pictures --------------------------------------------------------------------------------------------------------

def test_picture_validation():
    from app.services.books import placeholder_cover

    assert covers.as_jpeg(b"<html>not found</html>") is None
    assert covers.as_jpeg(_jpeg(200, 200)) is None  # too small
    assert covers.as_jpeg(_jpeg(300, 900)) is None  # a strip, not a cover
    assert covers.as_jpeg(placeholder_cover("X", "Y")) is None  # the app's own placeholder
    png = io.BytesIO()
    Image.new("RGBA", (2400, 2400), (10, 20, 30, 255)).save(png, "PNG")
    out = covers.as_jpeg(png.getvalue())
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG" and img.size == (covers.MAX_SIDE, covers.MAX_SIDE)


def test_write_new_never_replaces_a_file(tmp_path):
    target = tmp_path / "cover.jpg"
    target.write_bytes(b"a user's")
    with pytest.raises(FileExistsError):
        covers.write_new(target, b"ours")
    assert target.read_bytes() == b"a user's"
    assert [p.name for p in tmp_path.iterdir()] == ["cover.jpg"]  # no .part left behind
    covers.write_new(tmp_path / "new.jpg", b"ours")
    assert (tmp_path / "new.jpg").read_bytes() == b"ours"


# --- the job: files next to the audiobook ---------------------------------------------------------------------------

def test_folder_audiobook_gets_cover_jpg_from_itunes_not_from_a_wrong_author(libs, net):  # noqa: F811
    net.itunes["Zcov Morska Mgła"] = [
        _itunes("Zcov Morska Mgła", "Somebody Else", 1),  # the first hit, by another author: never taken
        _itunes("Zcov Morska Mgła (Unabridged)", "Adam Zcovski", 2)]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Adam Zcovski", "Zcov Morska Mgła", n=2)
        _scan(db, lib)
        a = _row(db, folder)
        assert a.cover_source == "placeholder"
        aid = a.id
        # the scan queued the lookup (background tier)
        assert db.scalar(select(Job.id).where(Job.type == covers.JOB, Job.status == "queued")) is not None
    assert "Found covers for 1 of 1" in _run(aid)
    cover = folder / "cover.jpg"
    assert cover.is_file()
    assert net.count("/2/cover.jpg/600x600bb.jpg") == 1 and net.count("/1/cover.jpg") == 0
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        assert a.cover_source == "folder"
        st = covers.state(a)
        assert (st["state"], st["source"], st["file"]) == ("found", "itunes", "cover.jpg")
        stamp = a.stamp
    # a rescan finds the same files (the stamp already counts the new picture): nothing read again
    with session_scope() as db:
        assert _scan(db, _audio_lib(db, libs))["new_or_changed"] == 0
        assert db.get(Audiobook, aid).stamp == stamp
    with Image.open(cover) as img:
        assert img.format == "JPEG" and min(img.size) >= covers.MIN_SIDE
    admin = _admin()
    d = admin.get(f"/api/audiobooks/{aid}").json()
    assert d["web_cover"]["source"] == "itunes" and d["web_cover"]["can_remove"] is True


def test_wrong_author_everywhere_is_a_remembered_miss(libs, net, monkeypatch):  # noqa: F811
    net.itunes["Zmiss Ciemna Woda"] = [_itunes("Zmiss Ciemna Woda", "Wrong Person")]
    net.ol["Zmiss Ciemna Woda"] = [_ol("Zmiss Ciemna Woda", ["Wrong Person"], 77)]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Ewa Zmissowa", "Zmiss Ciemna Woda", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
    assert "Found covers for 0 of 1" in _run(aid)
    assert not (folder / "cover.jpg").exists()
    st = _state(aid)
    assert st["state"] == "miss" and st["query"]["author"] == "Ewa Zmissowa"
    calls = len(net.calls)
    with session_scope() as db:
        assert aid not in covers.due_ids(db)
        assert covers.wanted(db.get(Audiobook, aid)) == "nothing matched (search again by hand)"
    _run(aid)  # a background run does not ask again
    assert len(net.calls) == calls
    with session_scope() as db:  # not even months later; only by hand
        a = db.get(Audiobook, aid)
        st = covers.state(a)
        st["at"] = (utcnow() - timedelta(days=400)).isoformat() + "Z"
        a.web_cover_json = json.dumps(st)
    with session_scope() as db:
        assert aid not in covers.due_ids(db)
        assert covers.wanted(db.get(Audiobook, aid), manual=True) is None
    _run(aid, manual=True)  # the user's "Find a cover online" asks again
    assert len(net.calls) > calls


def test_single_file_in_the_dump_gets_stem_jpg_that_moves_with_the_accept(libs, net):  # noqa: F811
    net.ol["Zsingle Szklany Most"] = [_ol("Zsingle Szklany Most", ["Iga Zsinglowa"], 4242)]
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks"
        track = audiofiles.make_m4b(intake / "Zsingle Szklany Most.m4b", title="Zsingle Szklany Most",
                                    artist="Iga Zsinglowa")
        _scan(db, dump)
        a = _row(db, track)
        assert (a.is_folder, a.cover_source) == (False, "placeholder")
        aid = a.id
    _run(aid)
    side = track.with_suffix(".jpg")
    assert side.is_file() and net.count("covers.openlibrary.org/b/id/4242-L.jpg?default=false") == 1
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        assert a.cover_source == "folder"
        # the scan's own rule reads "<stem>.jpg" of a single file
        unit = audiobooks.unit_at(track, False)
        assert [p.name for p, _ in unit.images] == [side.name] and a.stamp == audiobooks.unit_stamp(unit)
    res = _admin().post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 200, res.text
    new = Path(res.json()["path"])
    assert (new / track.name).is_file() and (new / side.name).is_file()
    assert not track.exists() and not side.exists()
    with session_scope() as db:
        assert db.get(Audiobook, aid).cover_source == "folder"


def test_never_over_a_picture_that_appeared_meanwhile(libs, net, monkeypatch):  # noqa: F811
    net.itunes["Zrace Biały Kamień"] = [_itunes("Zrace Biały Kamień", "Olga Zracowa")]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Olga Zracowa", "Zrace Biały Kamień", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
    real_find = covers.find

    def find_then_copy(db, a, **kw):  # a user copies a cover in while the web answers
        out = real_find(db, a, **kw)
        (folder / "folder.png").write_bytes(b"user's picture")
        return out

    monkeypatch.setattr(covers, "find", find_then_copy)
    _run(aid)
    assert not (folder / "cover.jpg").exists() and (folder / "folder.png").read_bytes() == b"user's picture"


def test_linked_book_cover_is_copied_without_network(libs, net):  # noqa: F811
    with session_scope() as db:
        book = _book(db, libs, "Zbook Złota Rzeka", "Piotr Zbookowski")
        assert not isbn_lookup.has_placeholder(book)
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Nobody Known", "Zbook Audio Rzeka", n=1)  # no name match
        _scan(db, lib)
        aid, bid = _row(db, folder).id, book.id
        db.add(AudioLink(book_id=bid, audiobook_id=aid, status="linked", source="owner"))
    net.calls.clear()
    _run(aid)
    assert net.calls == [] and (folder / "cover.jpg").is_file()
    st = _state(aid)
    assert (st["source"], st["url"]) == ("book", f"book:{bid}")


def test_a_book_linked_later_gives_its_cover_without_a_search(libs, net):  # noqa: F811
    with session_scope() as db:
        book = _book(db, libs, "Zlink Złota Rzeka", "Piotr Zlinkowski")
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Nobody Known", "Zlink Audio Rzeka", n=1)  # no name match
        _scan(db, lib)
        aid, bid = _row(db, folder).id, book.id
    _run(aid)  # asked everywhere, nothing matched
    assert _state(aid)["state"] == covers.MISS
    net.calls.clear()
    admin = _admin()
    pair = {"book_id": bid, "audiobook_id": aid}

    def queued() -> list[dict]:
        with session_scope() as db:
            rows = db.scalars(select(Job).where(Job.type == covers.JOB, Job.status == "queued")).all()
            out = [json.loads(j.params_json or "{}") for j in rows]
            for j in rows:
                db.delete(j)
        return [p for p in out if p.get("audiobook_ids") == [aid]]

    with session_scope() as db:
        settings_store.set_setting(db, covers.SETTING_AUTO, False)
    assert admin.post("/api/audiobook-links", json=pair, headers=H).status_code == 200
    assert queued() == []  # switched off: no picture is put next to the files
    with session_scope() as db:
        settings_store.set_setting(db, covers.SETTING_AUTO, True)
    assert admin.post("/api/audiobook-links", json=pair, headers=H).status_code == 200
    [params] = queued()
    assert params["linked"] is True
    jobs.HANDLERS[covers.JOB](_Ctx(), params)
    assert net.calls == [] and (folder / "cover.jpg").is_file()
    assert (_state(aid)["source"], _state(aid)["url"]) == ("book", f"book:{bid}")
    with session_scope() as db:  # it has a cover now: another link changes nothing
        assert covers.after_link(db, db.get(Audiobook, aid)) is None


def test_a_user_removes_a_wrong_cover_then_no_automatic_lookup(libs, net):  # noqa: F811
    net.itunes["Zdel Kruche Lody"] = [_itunes("Zdel Kruche Lody", "Lena Zdelska", 5)]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Lena Zdelska", "Zdel Kruche Lody", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
    _run(aid)
    assert (folder / "cover.jpg").is_file()
    admin = _admin()
    res = admin.delete(f"/api/audiobooks/{aid}/web-cover", headers=H)
    assert res.status_code == 200, res.text
    assert not (folder / "cover.jpg").exists()
    assert res.json()["cover_source"] == "placeholder" and res.json()["web_cover"]["state"] == "no_auto"
    with session_scope() as db:
        assert covers.wanted(db.get(Audiobook, aid)) == "the owner removed its cover"
        assert aid not in covers.due_ids(db)
    calls = len(net.calls)
    _run(aid)  # a background run leaves it alone
    assert len(net.calls) == calls and not (folder / "cover.jpg").exists()
    # the user's own "Find a cover online" asks again, but never takes the removed picture
    assert admin.post(f"/api/audiobooks/{aid}/find-cover", headers=H).status_code == 200
    _run(aid, manual=True)
    assert not (folder / "cover.jpg").exists() and _state(aid)["state"] == "miss"
    net.itunes["Zdel Kruche Lody"].append(_itunes("Zdel Kruche Lody", "Lena Zdelska", 6))
    _run(aid, manual=True)
    assert (folder / "cover.jpg").is_file() and "/6/" in _state(aid)["url"]


def test_remove_refuses_a_picture_changed_since(libs, net):  # noqa: F811
    net.itunes["Zchg Stary Młyn"] = [_itunes("Zchg Stary Młyn", "Jan Zchgowski", 7)]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Jan Zchgowski", "Zchg Stary Młyn", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
    _run(aid)
    (folder / "cover.jpg").write_bytes(_jpeg(500, 500, (1, 2, 3)))  # a user replaced it by hand
    res = _admin().delete(f"/api/audiobooks/{aid}/web-cover", headers=H)
    assert res.status_code == 400 and (folder / "cover.jpg").is_file()


def test_find_cover_refuses_an_audiobook_with_a_cover(libs, net):  # noqa: F811
    from tests.test_audiobooks import bookfiles

    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Kai Zhas", "Zhas Ma Okładkę", n=1)
        (folder / "cover.jpg").write_bytes(bookfiles.cover_jpeg("Zhas"))
        _scan(db, lib)
        aid = _row(db, folder).id
    assert _admin().post(f"/api/audiobooks/{aid}/find-cover", headers=H).status_code == 400
    with session_scope() as db:
        assert covers.wanted(db.get(Audiobook, aid), manual=True) == "has a cover"


def test_itunes_refusal_pauses_it_and_is_not_a_miss(libs, net):  # noqa: F811
    net.itunes_status = 429
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Rita Zpause", "Zpause Cisza", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
    _run(aid)
    assert covers.itunes_paused()
    st = _state(aid)
    # Open Library answered (nothing), iTunes could not: a miss asked again after a day (a plain miss never)
    assert st["state"] == "miss" and st["retry_days"] == 1
    before = net.count("itunes.apple.com")
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        a.web_cover_json = None
    _run(aid)
    assert net.count("itunes.apple.com") == before  # paused: not asked


def test_google_is_asked_only_with_a_key_and_its_volume_names_the_large_picture(libs, net):  # noqa: F811
    net.google = [{"id": "zgoogVol1", "volumeInfo": {"title": "Zgoog Długi Cień", "authors": ["Maria Zgoogowa"]}}]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Maria Zgoogowa", "Zgoog Długi Cień", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
    _run(aid)
    assert net.count("googleapis.com") == 0 and _state(aid)["state"] == "miss"
    with session_scope() as db:
        settings_store.set_setting(db, isbn_lookup.SETTING_GOOGLE_KEY, "fake-test-key")
        db.get(Audiobook, aid).web_cover_json = None
    _run(aid)
    assert net.count("/volumes/zgoogVol1") == 1 and (folder / "cover.jpg").is_file()
    assert _state(aid)["source"] == "google" and "key=" not in _state(aid)["url"]


def test_queue_if_due_respects_the_setting_and_a_running_job(libs, net):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        _folder_book(Path(lib.path), "Tom Zqueue", "Zqueue Bez Okładki", n=1)
        settings_store.set_setting(db, covers.SETTING_AUTO, False)
        db.query(Job).filter(Job.type == covers.JOB, Job.status == "queued").update({"status": "done"})
    with session_scope() as db:
        _scan(db, _audio_lib(db, libs))
        assert db.scalar(select(Job.id).where(Job.type == covers.JOB, Job.status == "queued")) is None
        settings_store.set_setting(db, covers.SETTING_AUTO, True)
    assert covers.queue_if_due(after_scan=True) is not None
    assert covers.queue_if_due(after_scan=True) is None  # one is queued already
    with session_scope() as db:
        db.query(Job).filter(Job.type == covers.JOB, Job.status == "queued").update({"status": "done"})


def test_a_cover_that_cannot_be_saved_is_not_looked_for_every_few_minutes(libs, net, monkeypatch):  # noqa: F811
    """The folder cannot be written to: the web was asked for the same picture at every run, and the first audiobooks
    in line kept the others waiting for good."""
    net.itunes["Zfull Latarnia"] = [_itunes("Zfull Latarnia", "Ewa Zfullowa")]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Ewa Zfullowa", "Zfull Latarnia", n=1)
        _scan(db, lib)
        aid = _row(db, folder).id
        assert aid in covers.due_ids(db)

    def full(*_a):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(covers, "write_new", full)
        _run(aid)
    assert _state(aid)["state"] == covers.NOT_SAVED and not (folder / "cover.jpg").exists()
    with session_scope() as db:
        assert aid not in covers.due_ids(db)
        a = db.get(Audiobook, aid)  # a day later
        a.web_cover_json = json.dumps(covers.state(a) | {"at": (utcnow() - timedelta(days=1)).isoformat() + "Z"})
        db.flush()
        assert aid in covers.due_ids(db)
    _run(aid)
    assert _state(aid)["state"] == "found" and (folder / "cover.jpg").is_file()


def test_the_web_is_not_asked_when_a_picture_is_there_that_cannot_be_shown(libs, net):  # noqa: F811
    net.itunes["Zbroken Latarnia"] = [_itunes("Zbroken Latarnia", "Ewa Zbrokenowa")]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _folder_book(Path(lib.path), "Ewa Zbrokenowa", "Zbroken Latarnia", n=1)
        (folder / "cover.jpg").write_bytes(b"not a picture")
        _scan(db, lib)
        aid = _row(db, folder).id
        assert aid in covers.due_ids(db)
    _run(aid)
    assert net.calls == [] and (folder / "cover.jpg").read_bytes() == b"not a picture"
    with session_scope() as db:
        assert aid not in covers.due_ids(db)


def test_audiobooks_on_a_disk_that_is_away_wait_for_it(shelf, net):  # noqa: F811
    s = shelf("Zaway Audiobooks", kind="audiobook", files=0)
    _folder_book(s.root, "Ewa Zawayowa", "Zaway Latarnia", n=1)
    s.scan()
    with session_scope() as db:
        aid = db.scalar(select(Audiobook.id).where(Audiobook.library_id == s.id))
        assert aid in covers.due_ids(db)
    s.unmount()
    with session_scope() as db:
        assert aid not in covers.due_ids(db)
    jobs.HANDLERS[covers.JOB](ctx := _Ctx(), {"audiobook_ids": [aid], "manual": True})
    assert net.calls == [] and [f[-1] for f in ctx.failed] == [library_disk.REASON]
    s.mount()
    with session_scope() as db:
        assert aid in covers.due_ids(db)


def test_job_type_is_registered_and_resumes():
    assert covers.JOB in jobs.HANDLERS and covers.JOB in jobs.JOB_LABELS
    assert covers.JOB in jobs.AUTO_RESUME and covers.JOB not in jobs.FILE_CHANGING


def test_a_small_cover_is_only_a_fallback(libs, net):  # noqa: F811
    """(An Open Library cover of 200x314): a matching picture under MIN_SIDE is taken only when no source
    has a full-size one; a bigger match later in the order wins over it, and a tiny one is still refused."""
    small_url = "https://covers.openlibrary.org/b/id/5151-L.jpg?default=false"
    big_url = "https://covers.openlibrary.org/b/id/5252-L.jpg?default=false"
    net.pictures[small_url] = _jpeg(200, 314)
    net.pictures[big_url] = _jpeg(400, 600)
    net.pictures["https://covers.openlibrary.org/b/id/5353-L.jpg?default=false"] = _jpeg(100, 150)
    net.ol["Zsmall Lodowy Ogród"] = [_ol("Zsmall Lodowy Ogród", ["Ola Zsmallska"], 5151)]
    net.ol["Zbig Lodowy Ogród"] = [_ol("Zbig Lodowy Ogród", ["Ola Zsmallska"], 5151),
                                   _ol("Zbig Lodowy Ogród", ["Ola Zsmallska"], 5252)]
    net.ol["Ztiny Lodowy Ogród"] = [_ol("Ztiny Lodowy Ogród", ["Ola Zsmallska"], 5353)]
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folders = {k: _folder_book(Path(lib.path), "Ola Zsmallska", f"{k} Lodowy Ogród", n=1)
                   for k in ("Zsmall", "Zbig", "Ztiny")}
        _scan(db, lib)
        ids = {k: _row(db, f).id for k, f in folders.items()}
    _run(*ids.values())
    with Image.open(folders["Zsmall"] / "cover.jpg") as img:
        assert img.size == (200, 314)  # the only match: taken although small
    with Image.open(folders["Zbig"] / "cover.jpg") as img:
        assert img.size == (400, 600)  # the full-size match wins over the small one before it
    assert not (folders["Ztiny"] / "cover.jpg").exists()  # under FALLBACK_MIN_SIDE: never
    assert _state(ids["Zsmall"])["url"] == small_url and _state(ids["Ztiny"])["state"] == "miss"
