"""A merged Dump audiobook (services/audiobook_merge.py) and the online cover lookup (services/audiobook_covers.py)
together: the merged book without a picture gets ONE cover.jpg in the merged folder (never inside a
part folder), and a rescan keeps it one audiobook with that cover. Made-up names only."""

from pathlib import Path

from app.db import session_scope
from app.models import Audiobook
from app.services import audiobook_covers as covers
from app.services import audiobooks
from tests.test_audiobook_covers import _itunes, _run, net  # noqa: F401 (fixture)
from tests.test_audiobook_merge import AUTHOR, _dump_rows, _saga
from tests.test_audiobooks import _admin, _dump, _row, _scan
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


def test_a_merged_audiobook_gets_one_cover_in_its_folder_and_stays_one(libs, net):  # noqa: F811
    net.itunes["Zmerge First Wish"] = [_itunes("Zmerge First Wish", AUTHOR, 7)]
    with session_scope() as db:
        dump = _dump(db)
        parent = _saga(Path(dump.path), counts=(2, 1, 2), series="Zmergecov")
        _scan(db, dump)
        ids = [_row(db, parent / str(i)).id for i in range(1, 4)]
    admin = _admin()
    res = admin.post("/api/dump/audiobooks/merge", headers=H,
                     json={"ids": ids, "title": "Zmerge First Wish", "author": AUTHOR})
    assert res.status_code == 200, res.text
    aid = res.json()["id"]
    with session_scope() as db:
        assert db.get(Audiobook, aid).cover_source == "placeholder"
    assert "Found covers for 1 of 1" in _run(aid)
    assert (parent / "cover.jpg").is_file()
    assert not any((parent / str(i) / "cover.jpg").exists() for i in range(1, 4))
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        assert a.cover_source == "folder" and covers.state(a)["state"] == "found"
        assert (parent / audiobooks.PARTS_FILE).is_file()
        _scan(db, _dump(db))
        rows = [r for r in _dump_rows(db) if str(r.path).startswith(str(parent))]
        assert [r.id for r in rows] == [aid]
        assert rows[0].cover_source == "folder" and rows[0].track_count == 5
