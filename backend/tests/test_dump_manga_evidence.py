"""What makes a Dump file a manga, and what takes it back: publishers of manga only (services/kind_evidence.py
``manga_publisher``), a Japanese or Korean name, "Manga: Yes" in the ComicInfo.xml, a publisher found in the background,
grey pages with a release tag the library knows from manga (services/release_tags.py); and the reading direction the
app itself gave a file, which is no evidence (services/library.py ``read_as_manga``). Invented names; real publishers
only as the shared list names them."""

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import settings_store
from app.db import session_scope
from app.models import Comic, DumpPublisherAnswer, Library
from app.services import dump_publishers, kind_evidence as ke, organizer, release_tags
from app.services.library import looks_like_manga
from tests.test_dump_kind_evidence import _forget_rows  # noqa: F401 (autouse fixture)
from tests.test_dump_kind_rules import _manga_lib, _volume
from tests.test_dump_text_pdf import _dump, _kind, _propose
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _fresh_counts():
    release_tags.forget()
    yield
    release_tags.forget()


def _again(db, comic, item) -> str | None:
    organizer.propose(db, comic)
    db.flush()
    return _kind(db, item)


# --- publishers -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, manga", [
    ("Viz", True), ("VIZ Media LLC", True), ("Waneko", True),
    ("Kana", True), ("Ki-oon", True),  # the shared list knows them for manga and nothing else
    ("Dark Horse Manga", True), ("Dark Horse", False), ("Dark Horse Comics", False),
    ("Carlsen Manga", True), ("Carlsen", False),  # a house of comics and manga says nothing
    ("Panini", False), ("Casterman", False),
    ("Zq Example Manga", True), ("Zq Mangrove Press", False), ("Zq Example Comics", False),
    ("", False), (None, False),
])
def test_publishers_of_manga_only(libs, name, manga):  # noqa: F811
    with session_scope() as db:
        assert ke.manga_publisher(db, name) is manga


def test_the_users_list_of_manga_publishers_decides_for_the_names_it_ships_with(libs):  # noqa: F811
    with session_scope() as db:
        kept = [p for p in settings_store.DEFAULT_MANGA_PUBLISHERS if p != "Waneko"]
        settings_store.set_setting(db, "manga_publishers", [*kept, "Zq Tidewatch House"])
        assert not ke.manga_publisher(db, "Waneko")  # taken off by the user
        assert ke.manga_publisher(db, "Zq Tidewatch House")
        settings_store.set_setting(db, "manga_publishers", kept)


# --- names and ComicInfo.xml ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, kind, manga", [
    ("れいの まんが 03.cbz", "none", True),  # kana: Japanese, whatever the number says
    ("例 第05巻.cbz", "vol", True), ("예시 12권.cbz", "vol", True), ("例 第5話.cbz", "chapter", True),
    ("例.cbz", "none", False), ("例 (2019).cbz", "issue", False),  # Chinese characters alone: any comic of China
    ("れいの まんが 03.pdf", "none", False), ("れいの.epub", "none", False),  # books are written in kana too
    ("Example v05 (2019).cbz", "vol", False), ("Пример v05.cbz", "vol", False),
    ("Example (Manga) v05.cbz", "vol", True), ("Example v05 [manga].cbr", "vol", True),
    ("Drawing Manga Heroes (2019).cbz", "issue", False), ("Example (Manga).pdf", "none", False),
])
def test_names_that_say_manga(name, kind, manga):
    comic = Comic(file_name=name, file_ext=Path(name).suffix, number_kind=kind)
    assert ke.manga_name(comic) is manga


def _with_info(path: Path, manga: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (32, 48), (200, 40, 40)).save(buf, "JPEG", comment=path.name.encode())
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(30):
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        zf.writestr("ComicInfo.xml", f"<ComicInfo><Series>Zq Lantern</Series><Manga>{manga}</Manga></ComicInfo>")
    return path


@pytest.mark.parametrize("n, said, kind", [(1, "Yes", "manga"), (2, "YesAndRightToLeft", "manga"), (3, "No", "comic"),
                                           (4, "Unknown", "comic")])
def test_a_comicinfo_that_says_manga(libs, n, said, kind):  # noqa: F811
    path = _with_info(_dump(libs, f"Zq Lantern{n} v0{n} (2019).cbz"), said)
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, path)
        assert _kind(db, item) == kind
        assert comic.reading_direction == ("rtl" if kind == "manga" else "ltr")
        assert _again(db, comic, item) == kind


# --- the reading direction the app gave -------------------------------------------------------------------------------

def test_a_withdrawn_manga_reads_left_to_right_again(libs):  # noqa: F811
    path = make_cbz(_dump(libs, "Zq Paper Harbour v01 (2019).cbz"))
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, path)
        before = comic.format
        assert _kind(db, item) == "comic" and comic.reading_direction == "ltr"
        ke.store(comic, ai={"kind": "manga", "confidence": 0.9})
        assert _again(db, comic, item) == "manga" and comic.reading_direction == "rtl"
        assert not looks_like_manga(db, comic)  # its own result is no evidence
        ke.store(comic, ai={"kind": "comic", "confidence": 0.97})
        assert _again(db, comic, item) == "comic"
        assert comic.reading_direction == "ltr" and comic.format == before
        assert ke.stored(comic).get("read_as_manga") is None


def test_the_users_direction_stays_and_counts(libs):  # noqa: F811
    path = make_cbz(_dump(libs, "Zq Paper Harbour2 v02 (2019).cbz"))
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, path)
        ke.store(comic, ai={"kind": "manga", "confidence": 0.9})
        assert _again(db, comic, item) == "manga"
        comic.locked_fields_json = json.dumps(["reading_direction"])  # the user keeps right to left
        ke.store(comic, ai=None)
        assert _again(db, comic, item) == "manga" and comic.reading_direction == "rtl"


def test_a_file_read_right_to_left_by_its_own_metadata_stays_a_manga(libs):  # noqa: F811
    path = _with_info(_dump(libs, "Zq Paper Harbour3 v03 (2019).cbz"), "YesAndRightToLeft")
    with session_scope() as db:
        _manga_lib(db, libs)
        comic, item = _propose(db, path)
        for _ in range(2):
            assert _again(db, comic, item) == "manga" and comic.reading_direction == "rtl"


# --- the publisher found in the background ------------------------------------------------------------------------------

class _Ctx:
    def update(self, **kw):
        pass


def test_a_manga_publisher_found_later_moves_the_file_to_manga(libs, monkeypatch):  # noqa: F811
    from app import jobs

    one, two = (make_cbz(_dump(libs, f"Zq Tin {word} v01 (2019).cbz")) for word in ("Garden", "Orchard"))
    asked: list[list[int]] = []
    monkeypatch.setattr(jobs, "queue_dump_refresh", lambda ids: asked.append(sorted(ids)))
    monkeypatch.setattr(dump_publishers, "available", lambda db: True)
    names = {"Zq Tin Garden": "Kana", "Zq Tin Orchard": "Zq Example Comics"}
    monkeypatch.setattr(dump_publishers, "free_publisher",
                        lambda db, members: (names[members[0][0].series], "comicvine"))
    try:
        with session_scope() as db:
            _manga_lib(db, libs)
            (a, item_a), (b, item_b) = _propose(db, one), _propose(db, two)
            assert _kind(db, item_a) == _kind(db, item_b) == "comic"
            ours = {k: m for k, m in dump_publishers.frames(db).items() if m[0][1].id in (a.id, b.id)}
            assert len(ours) == 2
            monkeypatch.setattr(dump_publishers, "frames", lambda db: ours)
            dump_publishers.run(db, _Ctx())
            assert asked == [[a.id]]  # proposed again: its publisher publishes manga only
            assert _again(db, a, item_a) == "manga" and item_a.publisher == "Kana"
            assert _again(db, a, item_a) == "manga"  # and stays there
            assert _again(db, b, item_b) == "comic" and item_b.publisher == "Zq Example Comics"
            # not over a source that knows the file itself
            ke.store(a, ai={"kind": "comic", "confidence": 0.95})
            assert _again(db, a, item_a) == "comic"
    finally:
        with session_scope() as db:
            for row in db.scalars(select(DumpPublisherAnswer).where(DumpPublisherAnswer.series.in_(list(names)))):
                db.delete(row)


# --- release tags ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, tag", [
    ("Zq Example v03 (2019) (Digital) (Handle).cbz", "Handle"),
    ("Zq Example v03 (2019) (Digital) (Handle) (Fixed).cbz", "Handle"),  # how the file was made is passed over
    ("Zq Example v03 [Handle-Two] (c2c) (1200px).cbz", "Handle-Two"),
    ("Zq Example v03 (2019) (Digital).cbz", None),
    ("Zq Example v03 (2019) (en) (2 covers).cbz", None),
    ("Zq Example v03 (f).cbz", None), ("Zq Example v03.cbz", None), ("", None), (None, None),
])
def test_the_release_tag_of_a_name(name, tag):
    assert release_tags.release_tag(name) == tag


def test_long_brackets_cost_no_time():
    import time

    start = time.monotonic()
    release_tags.release_tag("(" * 50_000 + "a" * 50_000 + ")" * 50_000)
    assert time.monotonic() - start < 1


def _filed(db, lib: Library, series: str, tag: str, n: int) -> None:
    from app.services.library import assign_series

    path = make_cbz(Path(lib.path) / series / f"{series} v{n:02d} (2019) ({tag}).cbz")
    comic = import_file(db, path)
    comic.series_name = series
    assign_series(db, comic, lib)
    db.flush()


@pytest.fixture
def shelves(libs):  # noqa: F811
    with session_scope() as db:
        manga = _manga_lib(db, libs)
        comics = db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))
        for n in range(1, 6):
            _filed(db, manga, f"Zqtag Manga{n}", "ZqMangaHandle", n)
            _filed(db, comics if n < 4 else manga, f"Zqtag Mixed{n}", "ZqMixedHandle", n)
            _filed(db, manga, "Zqtag Alone", "ZqAloneHandle", n)
        yield db


def _waiting(db, root: Path, name: str, grey: bool = True):
    return _propose(db, _volume(_dump(root, name), (120, 120, 120) if grey else (220, 120, 30)))


def test_a_grey_volume_with_a_release_tag_known_from_manga_is_a_manga(libs, shelves):  # noqa: F811
    db = shelves
    comic, item = _waiting(db, libs, "Zq Quiet Station v03 (2019) (Digital) (ZqMangaHandle).cbz")
    assert _kind(db, item) == "manga"
    tag = next(v for v in ke.votes(db, comic) if v.reason == ke.RELEASE_TAG)
    assert tag == ke.Vote("tag", "manga", ke.WEAK, ke.RELEASE_TAG, {"tag": "ZqMangaHandle", "manga": 5, "files": 5})
    assert tag.as_dict()["detail"]["files"] == 5  # the card says what it rests on
    assert ke.Vote("file", "manga", ke.STRONG, ke.FILE_GREY) in ke.votes(db, comic)


@pytest.mark.parametrize("name, grey", [
    ("Zq Quiet Station v04 (2019) (Digital) (ZqMangaHandle).cbz", False),  # coloured pages
    ("Zq Quiet Station v05 (2019) (Digital) (ZqMixedHandle).cbz", True),  # the tag stands on comics as well
    ("Zq Quiet Station v06 (2019) (Digital) (ZqNewHandle).cbz", True),  # a tag the library does not have
    ("Zq Quiet Station v07 (2019) (Digital).cbz", True),  # no tag
])
def test_a_release_tag_alone_or_grey_pages_alone_decide_nothing(libs, shelves, name, grey):  # noqa: F811
    comic, item = _waiting(shelves, libs, name, grey)
    assert _kind(shelves, item) == "comic"
    assert not any(v.reason == ke.RELEASE_TAG for v in ke.votes(shelves, comic))


def test_files_of_the_same_series_are_no_second_opinion_about_a_tag(libs, shelves):  # noqa: F811
    db = shelves
    assert release_tags.manga_share(db, Comic(file_name="Zq Else v01 (ZqAloneHandle).cbz", series_name="Zq Else")).files == 5
    assert release_tags.manga_share(db, Comic(file_name="Zqtag Alone v09 (ZqAloneHandle).cbz",
                                              series_name="Zqtag Alone")) is None


def test_a_comic_of_comicvine_with_grey_pages_and_the_tag_stays_a_comic(libs, shelves):  # noqa: F811
    db = shelves
    comic, item = _waiting(db, libs, "Zq Quiet Station v08 (2019) (Digital) (ZqMangaHandle).cbz")
    comic.cv_issue_id = 990011
    assert _again(db, comic, item) == "comic" and not ke.decide(db, comic).conflict
