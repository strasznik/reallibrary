"""A course the user accepted, edited or watched is one course at every scan (services/video_anchors.py); a course an
earlier scan took apart is put together again on exact evidence; one odd folder never stops a video scan."""

import json
import logging
import os
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import (KIND_BOOK, LIBRARY_IN_PLACE, Comic, Correction, Favorite, Job, Library, OwnPlace, QueueItem, Series,
                        TrashItem, User, VideoCourse, VideoLink, VideoProgress, VideoSubtitleFile, VideoYoutubeMatch, utcnow)
from app.services import video_anchors, videos
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

CONF = "Unknown Author/Zed Days 2031"
FILES = ["Main Stage/alpha.mp4", "Main Stage/beta.mp4", "VOD/Security/gamma.mp4", "VOD/Cloud/delta.mp4"]


@pytest.fixture
def lib(libs, tmp_path):  # noqa: F811
    with session_scope() as db:
        row = Library(name=f"Anchors {tmp_path.name}", path=str(tmp_path / "Videos"), kind="video", sort_order=60)
        db.add(row)
        db.flush()
        lib_id = row.id
    (tmp_path / "Videos").mkdir()
    yield lib_id
    with session_scope() as db:
        db.delete(db.get(Library, lib_id))


def _put(root: Path, *rels: str, size: int = 10) -> None:
    for i, rel in enumerate(rels):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (size + i))


def _scan(db, lib_id: int, **kw) -> dict:
    stats = videos.scan_library(db, db.get(Library, lib_id), **kw)
    db.commit()
    return stats


def _live(db, lib_id: int) -> dict[str, int]:
    rows = db.scalars(select(VideoCourse).where(VideoCourse.library_id == lib_id, VideoCourse.missing.is_(False),
                                                VideoCourse.trashed.is_(False)))
    root = db.get(Library, lib_id).path
    return {c.path[len(root) + 1:]: c.id for c in rows}


def _accepted(db, lib_id: int, rel: str) -> VideoCourse:
    """The course at ``rel`` as an accept from the Dump leaves it: one row for the whole folder, locked."""
    lib = db.get(Library, lib_id)
    path = Path(lib.path) / rel
    row = VideoCourse(path=str(path), library_id=lib.id, added_at=utcnow(), title=path.name, author=None, category="Talks")
    db.add(row)
    db.flush()
    videos.lock(row, ["title", "author"])
    videos.read_into(db, row, videos.course_at(path, True), Path(lib.path))
    db.commit()
    return row


def _split(db, whole: VideoCourse) -> dict[str, VideoCourse]:
    """What an older version's scan made of it: the course missing, each folder in it a course of its own."""
    out = {}
    for folder in sorted(p for p in Path(whole.path).iterdir() if p.is_dir()):
        row = VideoCourse(path=str(folder), library_id=whole.library_id, added_at=utcnow())
        db.add(row)
        db.flush()
        videos.read_into(db, row, videos.course_at(folder, True), Path(whole.path).parent)
        out[folder.name] = row
    whole.missing = True
    db.commit()
    return out


def _user(db) -> User:
    return db.scalar(select(User).order_by(User.id))


def _progress(db, c: VideoCourse, rel: str, position: float, *, days_ago: float = 0, done: bool = False) -> None:
    db.add(VideoProgress(user_id=_user(db).id, course_id=c.id, rel_path=rel, position=position, completed=done,
                         updated_at=utcnow() - timedelta(days=days_ago)))
    db.commit()


# --- anchors ----------------------------------------------------------------------------------------------------------

def test_an_accepted_course_is_never_taken_apart(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / CONF, *FILES)
        cid = _accepted(db, lib, CONF).id
        for _ in range(2):
            _scan(db, lib, force=True)
            assert _live(db, lib) == {CONF: cid}
        row = db.get(VideoCourse, cid)
        assert row.lesson_count == 4 and row.category == "Talks" and row.title == "Zed Days 2031"


def test_without_a_user_the_folders_decide(lib):
    with session_scope() as db:
        _put(Path(db.get(Library, lib).path) / CONF, *FILES)
        _scan(db, lib)
        assert set(_live(db, lib)) == {f"{CONF}/Main Stage", f"{CONF}/VOD"}


def test_a_title_that_starts_with_a_number_is_a_course_not_a_chapter(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / "Mira Zorn" / "10 Things to Know", "talk.mp4")
        _put(root / "Zed Guru" / "3D Modelling", "1.mp4")
        _put(root / "Cloud Course", "01 - Start/1.mp4", "02 - Run/1.mp4", "02 - Run/Demo/1.mp4")
        _scan(db, lib)
        assert set(_live(db, lib)) == {"Mira Zorn/10 Things to Know", "Zed Guru/3D Modelling", "Cloud Course"}


def test_a_watched_course_keeps_its_folder(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / "Zorn Academy", "a.mp4", "Extra/b.mp4")
        _scan(db, lib)
        rows = _live(db, lib)
        assert set(rows) == {"Zorn Academy"}
        _progress(db, db.get(VideoCourse, rows["Zorn Academy"]), "a.mp4", 5)
        _put(root / "Zorn Academy", "Extra/Deeper/c.mp4", size=50)  # a deeper folder would make it an author's folder
        _scan(db, lib)
        assert _live(db, lib) == rows and db.get(VideoCourse, rows["Zorn Academy"]).lesson_count == 3


def test_an_accepted_course_that_was_away_comes_back_as_one(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / CONF, *FILES)
        cid = _accepted(db, lib, CONF).id
        os.rename(root / CONF, root.parent / "away")
        _scan(db, lib)
        assert _live(db, lib) == {}
        os.rename(root.parent / "away", root / CONF)
        _scan(db, lib)
        assert _live(db, lib) == {CONF: cid}


def test_a_course_swallowed_by_its_authors_folder_lives_again(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / "Mira Zorn" / "10 Things to Know", "talk.mp4")
        cid = _accepted(db, lib, "Mira Zorn/10 Things to Know").id
        db.get(VideoCourse, cid).missing = True
        author = VideoCourse(path=str(root / "Mira Zorn"), library_id=lib, added_at=utcnow())
        db.add(author)
        db.flush()
        videos.read_into(db, author, videos.course_at(root / "Mira Zorn", True), root)
        db.commit()
        _scan(db, lib)
        assert _live(db, lib) == {"Mira Zorn/10 Things to Know": cid}


def _book_link(status: str):
    def put(db, c):
        lib = Library(name="Anchor books", path=f"{c.path}-books", kind=KIND_BOOK, sort_order=61)
        db.add(lib)
        db.flush()
        series = Series(library_id=lib.id, name="Zed", key="zed")
        db.add(series)
        db.flush()
        book = Comic(library_id=lib.id, series_id=series.id, path=f"{c.path}-books/zed.epub", file_name="zed.epub", file_ext=".epub",
                     title="Zed")
        db.add(book)
        db.flush()
        db.add(VideoLink(book_id=book.id, course_id=c.id, status=status))
    return put


def _job(status: str):
    return lambda db, c: db.add(Job(type="video_subtitles", status=status, params_json=json.dumps({"course_id": c.id})))


def _correction(status: str):
    return lambda db, c: db.add(Correction(kind="course title", entity="course", entity_id=c.id, status=status,
                                           old_json='{"title": "a"}', new_json='{"title": "b"}'))


USERS_OWN = {
    "a typed title": lambda db, c: videos.lock(c, ["title"]),
    "a lesson's title": lambda db, c: videos.rename_lesson(c, FILES[0], "Opening"),
    "a chosen cover": lambda db, c: (setattr(c, "cover_mode", "frame"), videos.lock(c, ["cover_mode"])),
    "a category without a lock": lambda db, c: setattr(c, "category", "Talks"),
    "a description without a lock": lambda db, c: setattr(c, "description", "Two days of talks"),
    "progress": lambda db, c: _progress(db, c, FILES[0], 5),
    "queue": lambda db, c: db.add(QueueItem(user_id=_user(db).id, kind="video", course_id=c.id, position=1)),
    "favourite": lambda db, c: db.add(Favorite(user_id=_user(db).id, kind="video", course_id=c.id)),
    "a confirmed book": _book_link("confirmed"),
    "a refused book": _book_link("rejected"),
    "notes": lambda db, c: db.add(OwnPlace(kind="video", entity_id=c.id, path=f"{c.path}/My notes")),
    "a YouTube video": lambda db, c: db.add(VideoYoutubeMatch(course_id=c.id, rel_path=FILES[0], video_id="a1B2c3D4e5F")),
    "subtitles": lambda db, c: db.add(VideoSubtitleFile(course_id=c.id, rel_path="Main Stage/alpha.pl.srt", sha1="0" * 40)),
    "subtitles being made": _job("running"),
    "a lesson in the trash": lambda db, c: db.add(TrashItem(video_id=c.id, original_path="/x", trash_path="/y", file_name="x")),
    "an applied correction": _correction("applied"),
}
NOBODYS = {
    "nothing": lambda db, c: None,
    "a suggested book": _book_link("suggested"),
    "a finished job": _job("done"),
    "a correction left alone": _correction("left"),
    "a proposed category": lambda db, c: setattr(c, "category_ai_json", '{"state": "open", "category": "Talks"}'),
}


def _plain(db, lib_id: int, rel: str) -> VideoCourse:
    """The course at ``rel`` as a scan of an older version filed it: one row, nothing of a user's on it."""
    c = _accepted(db, lib_id, rel)
    c.locked_fields_json, c.category = "[]", None
    db.commit()
    return c


def _clean(db, cid: int) -> None:
    for row in (*db.scalars(select(Job).where(Job.type == "video_subtitles")),
                *db.scalars(select(Correction).where(Correction.entity == "course", Correction.entity_id == cid)),
                *db.scalars(select(TrashItem).where(TrashItem.video_id == cid)),
                *db.scalars(select(OwnPlace).where(OwnPlace.kind == "video")),
                *db.scalars(select(Library).where(Library.name == "Anchor books"))):
        db.delete(row)
    db.commit()


@pytest.mark.parametrize("name", USERS_OWN)
def test_everything_a_user_can_put_on_a_course_keeps_it_one(lib, name):
    """The folders alone would make two courses of it (``test_without_a_user_the_folders_decide``)."""
    with session_scope() as db:
        _put(Path(db.get(Library, lib).path) / CONF, *FILES)
        cid = _plain(db, lib, CONF).id
        try:
            USERS_OWN[name](db, db.get(VideoCourse, cid))
            db.commit()
            _scan(db, lib, force=True)
            assert _live(db, lib) == {CONF: cid}
        finally:
            _clean(db, cid)


@pytest.mark.parametrize("name", NOBODYS)
def test_what_nobody_decided_leaves_it_to_the_folders(lib, name):
    with session_scope() as db:
        _put(Path(db.get(Library, lib).path) / CONF, *FILES)
        cid = _plain(db, lib, CONF).id
        try:
            NOBODYS[name](db, db.get(VideoCourse, cid))
            db.commit()
            _scan(db, lib, force=True)
            assert set(_live(db, lib)) == {f"{CONF}/Main Stage", f"{CONF}/VOD"}
        finally:
            _clean(db, cid)


def test_a_course_with_notes_is_not_swallowed_by_its_authors_folder(lib):
    """The other way round: a scan would make one course of the folder around two of them."""
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / "Zed Academy", "01 - Rust/1.mp4", "02 - Go/1.mp4")
        ids = {rel: _plain(db, lib, rel).id for rel in ("Zed Academy/01 - Rust", "Zed Academy/02 - Go")}
        noted = ids["Zed Academy/01 - Rust"]
        db.add(OwnPlace(kind="video", entity_id=noted, path=str(root / "Zed Academy/01 - Rust/My notes")))
        db.commit()
        try:
            _scan(db, lib, force=True)
            assert _live(db, lib) == ids
        finally:
            _clean(db, noted)


# --- putting a course together again ----------------------------------------------------------------------------------

def test_a_course_taken_apart_is_put_together_with_what_its_parts_got(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / CONF, *FILES)
        whole = _accepted(db, lib, CONF)
        cid = whole.id
        _progress(db, whole, "Main Stage/alpha.mp4", 100, days_ago=5, done=True)
        parts = _split(db, whole)
        _progress(db, parts["Main Stage"], "alpha.mp4", 3, days_ago=9)  # older than the course's own: dropped
        _progress(db, parts["VOD"], "Security/gamma.mp4", 42, days_ago=1)
        (Path(parts["VOD"].path) / "Security" / "gamma.pl.srt").write_text("x", encoding="utf-8")
        db.add(VideoSubtitleFile(course_id=parts["VOD"].id, rel_path="Security/gamma.pl.srt", lang="pl", sha1="0" * 40))
        db.commit()
        ids = [p.id for p in parts.values()]
        assert all(videos.cover_file(i).exists() for i in ids)
        _scan(db, lib)
        assert _live(db, lib) == {CONF: cid} and all(db.get(VideoCourse, i) is None for i in ids)
        row = db.get(VideoCourse, cid)
        assert row.category == "Talks" and videos.locked(row) == {"title", "author"} and row.lesson_count == 4
        progress = {p.rel_path: (p.position, p.completed)
                    for p in db.scalars(select(VideoProgress).where(VideoProgress.course_id == cid))}
        assert progress == {"Main Stage/alpha.mp4": (100, True), "VOD/Security/gamma.mp4": (42, False)}
        assert [f.rel_path for f in db.scalars(select(VideoSubtitleFile).where(VideoSubtitleFile.course_id == cid))] \
            == ["VOD/Security/gamma.pl.srt"]
        gamma = next(x for x in row.lessons if x.rel_path.endswith("gamma.mp4"))
        assert json.loads(gamma.subtitles_json) == [{"rel_path": "VOD/Security/gamma.pl.srt", "lang": "pl"}]
        assert not any(videos.cover_file(i).exists() for i in ids)
        assert all((root / CONF / rel).is_file() for rel in FILES)


def test_subtitles_in_the_data_folder_come_along(lib):
    from app.config import get_config

    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / CONF, *FILES)
        whole = _accepted(db, lib, CONF)
        db.get(Library, lib).mode = LIBRARY_IN_PLACE
        part = _split(db, whole)["VOD"]
        kept = get_config().data_dir / "extras" / f"video-{part.id}" / "Cloud" / "delta.en.srt"
        kept.parent.mkdir(parents=True)
        kept.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
        db.add(VideoSubtitleFile(course_id=part.id, rel_path="Cloud/delta.en.srt", lang="en", sha1="0" * 40))
        db.commit()
        _scan(db, lib)
        assert _live(db, lib) == {CONF: whole.id} and not kept.exists()
        delta = next(x for x in db.get(VideoCourse, whole.id).lessons if x.rel_path.endswith("delta.mp4"))
        assert json.loads(delta.subtitles_json) == [{"rel_path": "VOD/Cloud/delta.en.srt", "lang": "en"}]


def _edit(db, whole, part):
    videos.lock(part, ["title"])


def _newer(db, whole, part):
    _progress(db, whole, "Main Stage/alpha.mp4", 10, days_ago=5)
    _progress(db, part, "alpha.mp4", 20, days_ago=1)


def _new_file(db, whole, part):
    _put(Path(part.path), "omega.mp4", size=90)
    videos.refresh(db, part)


def _changed_file(db, whole, part):
    (Path(part.path) / "alpha.mp4").write_bytes(b"another recording")


def _queued(db, whole, part):
    db.add(QueueItem(user_id=_user(db).id, kind="video", course_id=part.id, position=1))


def _favourite(db, whole, part):
    db.add(Favorite(user_id=_user(db).id, kind="video", course_id=part.id))


def _matched(db, whole, part):
    db.add(VideoYoutubeMatch(course_id=part.id, rel_path="alpha.mp4", video_id="a1B2c3D4e5F"))


def _noted(db, whole, part):
    db.add(OwnPlace(kind="video", entity_id=part.id, path=f"{part.path}/My notes"))


@pytest.mark.parametrize("change, why", [
    (_noted, "has notes"),
    (_edit, "edited"), (_newer, "newer watching progress"), (_new_file, "files are not the same"),
    (_changed_file, "changed on disk"), (_queued, "queued"), (_favourite, "queued"), (_matched, "matched")])
def test_anything_of_a_users_on_a_part_leaves_all_as_it_is(lib, caplog, monkeypatch, change, why):
    monkeypatch.setattr(video_anchors, "_told", set())
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / CONF, *FILES)
        whole = _accepted(db, lib, CONF)
        parts = _split(db, whole)
        change(db, whole, parts["Main Stage"])
        db.commit()
        before = _live(db, lib)
        with caplog.at_level(logging.WARNING, logger=video_anchors.log.name):
            _scan(db, lib)
            _scan(db, lib)
        assert _live(db, lib) == before and db.get(VideoCourse, whole.id).missing
        told = [r.getMessage() for r in caplog.records if "stay as they are" in r.getMessage()]
        _clean(db, whole.id)
        assert why in told[0] and len(told) == len(set(told)) <= 2  # each reason once, not at every scan


# --- one odd folder ---------------------------------------------------------------------------------------------------

def test_one_odd_folder_never_stops_the_scan(lib, monkeypatch):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / "Ann Zorn" / "Good Course", "1.mp4")
        _put(root / "Odd Zorn" / "Odd Course", "1.mp4")
        _scan(db, lib)
        before = _live(db, lib)
        assert set(before) == {"Ann Zorn/Good Course", "Odd Zorn/Odd Course"}
        _put(root / "Ola Zorn" / "New Course", "1.mp4")
        real = videos._folder_course

        def odd(node):
            if "Odd" in str(node.path):
                raise ValueError("a name nobody thought of")
            return real(node)

        monkeypatch.setattr(videos, "_folder_course", odd)
        stats = _scan(db, lib)
        assert stats["errors"] == 1 and stats["missing"] == 0
        assert set(_live(db, lib)) == {*before, "Ola Zorn/New Course"}  # the odd one keeps its row


def test_digit_characters_that_are_no_numbers(lib):
    with session_scope() as db:
        root = Path(db.get(Library, lib).path)
        _put(root / "Ann Zorn" / "Maths", "Module 10²/a.mp4", "Module 2/b.mp4", "①/c.mp4")
        _scan(db, lib)
        assert set(_live(db, lib)) == {"Ann Zorn/Maths"}


def test_the_dump_goes_on_past_an_odd_folder(tmp_path, monkeypatch):
    _put(tmp_path / "Videos", "Odd/1.mp4", "Good/1.mp4")
    real = videos._folder_course
    monkeypatch.setattr(videos, "_folder_course",
                        lambda node: real(node) if node.path.name != "Odd" else 1 / 0)
    unlisted: set[str] = set()
    found = videos.discover(tmp_path / "Videos", dump=True, unlisted=unlisted)
    assert [c.path.name for c in found] == ["Good"] and unlisted == {str(tmp_path / "Videos" / "Odd")}
