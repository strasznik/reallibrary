"""Corrections of stored course names (services/video_corrections.py): what is proposed, what is sure, apply and undo.
Made-up names."""

import json
from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Library, VideoCourse
from app.services import corrections, video_corrections, videos
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)
from tests.test_video_rules import _lib_course
from tests.test_videos import _scan, _video_lib


def _stored(db, libs, folder: str, title: str, author: str | None, *locks: str) -> int:  # noqa: F811
    row = _lib_course(db, libs, folder, "1.mp4", "2.mp4")
    row.title, row.author, row.locked_fields_json = title, author, json.dumps(list(locks))
    videos.store_cover(row, None)
    db.commit()
    return row.id


def test_corrections_of_course_names(libs):  # noqa: F811
    both = ("author", "title")
    with session_scope() as db:
        swapped = _stored(db, libs, "Zc one", "Udemy", "Zcourse on Everything", *both)
        person = _stored(db, libs, "Zc two", "YouTube", "Anna Zorn")
        ident = _stored(db, libs, "Zc three", "Zhow to Fly？-a1B2c3D4e5F", None, *both)
        plain = _stored(db, libs, "Zc four", "Zc Four, my own words", "Anna Zorn", *both)
        folder = _stored(db, libs, "Zc five 1080p", "Zc five 1080p", "Zrules Trainer")
        author = _stored(db, libs, "Zc six", "Zc six", "Zsomebody Else")
        found = {f.entity_id: f for f in video_corrections._propose(db)}
        assert plain not in found
        assert (found[swapped].new, found[swapped].sure) == ({"title": "Zcourse on Everything", "author": "Udemy"}, False)
        assert found[person].new == {"title": "Anna Zorn", "author": "YouTube"} and not found[person].sure
        assert (found[ident].old, found[ident].new) == ({"title": "Zhow to Fly？-a1B2c3D4e5F"}, {"title": "Zhow to Fly?"})
        assert not found[ident].sure and found[ident].reason == video_corrections.CLEANED
        assert found[folder].new == {"title": "Zc five"} and found[folder].sure
        assert found[author].new == {"author": "Zrules Trainer"} and found[author].reason == video_corrections.FOLDER

        kind = corrections.KINDS["course_names"]
        cover = videos.cover_file(folder)
        old = cover.read_bytes()
        kind.apply(db, found[folder])
        db.commit()
        assert db.get(VideoCourse, folder).title == "Zc five" and cover.read_bytes() != old
        _scan(db, _video_lib(db, libs))
        assert db.get(VideoCourse, folder).title == "Zc five"
        assert folder not in {f.entity_id for f in kind.propose(db)}
        kind.undo(db, found[folder])
        db.commit()
        assert db.get(VideoCourse, folder).title == "Zc five 1080p"


def test_no_correction_for_the_dump(libs):  # noqa: F811
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        row = VideoCourse(path=str(Path(dump.path) / "Videos" / "Zd"), library_id=dump.id, title="Zd 1080p",
                          added_at=videos.utcnow())
        db.add(row)
        db.commit()
        assert row.id not in {f.entity_id for f in video_corrections._propose(db)}
        db.delete(row)
