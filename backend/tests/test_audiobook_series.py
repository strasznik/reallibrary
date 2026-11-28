"""An audiobook's series: proposed in the Dump from the folder above the audiobook's own folder
(services/audiobook_series.py), editable and locked by the user, locked by the accept, shown and searchable in the
lists. Made-up names only."""

import sys
from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook
from app.services import audiobook_series, audiobooks
from tests.test_audiobook_merge import _saga
from tests.test_audiobooks import _admin, _audio_lib, _dump, _row, _scan
from tests.test_file_safety_0_26 import H
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402

AUTHOR = "Zed Quillwright"


def _book(folder: Path, *, artist: str | None = AUTHOR, album: str | None = None, tracks: int = 1) -> Path:
    for k in range(1, tracks + 1):
        audiofiles.make_mp3(folder / f"{k:02d}.mp3", 0.4, title=f"Track {k}", album=album or folder.name,
                            artist=artist)
    return folder


def test_the_folder_rules():
    h = audiobook_series.hint
    # the typical shape before a merge: the part folder "1" counts as its volume folder
    assert h(["Zwiedzma", "Zwiedzma - Tom I - Pierwsze", "1"], author="A B", title=None, mates=2) == ("Zwiedzma", 1.0)
    assert h(["Zwiedzma", "Zwiedzma - Tom II -Drugie"], author="A B", title=None, mates=1) == ("Zwiedzma", 2.0)
    assert h(["Zcykl", "Tom3"], author=None, title=None, mates=1) == ("Zcykl", 3.0)
    assert h(["Zcykl", "02 - Druga"], author=None, title=None, mates=1) == ("Zcykl", 2.0)
    # several audiobooks in one folder: a series even without numbers (the volume from the title when it has one)
    assert h(["Zseria", "Alfa"], author=None, title="Alfa Vol. 4", mates=2) == ("Zseria", 4.0)
    assert h(["Zseria", "Alfa"], author=None, title=None, mates=2) == ("Zseria", None)
    # nothing: a top-level folder, a lone audiobook in an unrelated folder, the author's folder (the library layout)
    assert h(["Zjeden"], author=None, title=None, mates=1) is None
    assert h(["Zinne", "Beta"], author=None, title=None, mates=1) is None
    assert h(["Zed Quillwright", "Gamma"], author=AUTHOR, title=None, mates=3) is None
    assert h(["Quillwright Zed", "Gamma"], author=AUTHOR, title=None, mates=3) is None  # another order: one person
    assert h(["Zed Quillwright", "Zed Quillwright - Delta"], author=AUTHOR, title=None, mates=2) is None
    # a scan without tags takes the top folder as the author: "<Cycle>/<Cycle> - Tom N" is still the cycle
    assert h(["Zcykl", "Zcykl - Tom 2 - Delta"], author="Zcykl", title=None, mates=1) == ("Zcykl", 2.0)
    # deeper: the folder right above the own folder
    assert h(["Zautor", "Zsaga Lodu", "Zsaga Lodu 1"], author=None, title=None, mates=1) == ("Zsaga Lodu", 1.0)


def test_dump_scan_proposes_series_for_unchanged_rows_too_and_keeps_the_users_edit(libs):  # noqa: F811
    with session_scope() as db:
        _audio_lib(db, libs)
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks"
        parent = _saga(Path(dump.path), counts=(1, 1), series="Zsr1")  # Zsr1/Zsr1 - Tom I - First Wish/1, 2
        second = _book(intake / "Zsr1" / "Zsr1 - Tom II - Second Sword")
        lone = _book(intake / "Zsr1 Lone Book")
        authored = _book(intake / AUTHOR / "Zsr1 Epsilon")
        _scan(db, dump)
        p1, p2, s2 = _row(db, parent / "1"), _row(db, parent / "2"), _row(db, second)
        assert (p1.series, p1.series_index) == ("Zsr1", 1.0) and (p2.series, p2.series_index) == ("Zsr1", 1.0)
        assert (s2.series, s2.series_index) == ("Zsr1", 2.0)
        assert _row(db, lone).series is None and _row(db, authored).series is None
        # an older row (scanned before series existed): the next scan proposes it although nothing changed on disk
        s2.series, s2.series_index = None, None
        db.commit()
        _scan(db, dump)
        assert (_row(db, second).series, _row(db, second).series_index) == ("Zsr1", 2.0)
        sid, p1id = s2.id, p1.id
    admin = _admin()
    listed = {i["id"]: i for i in admin.get("/api/dump/audiobooks").json()["items"]}
    assert listed[sid]["series"] == "Zsr1" and listed[sid]["series_index"] == 2.0
    # the user's edit wins and is locked against the proposals
    res = admin.patch(f"/api/audiobooks/{sid}", json={"series": "Zsr1 Saga", "series_index": 2.5}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["series"] == "Zsr1 Saga" and {"series", "series_index"} <= set(res.json()["locked"])
    cleared = admin.patch(f"/api/audiobooks/{p1id}", json={"series": ""}, headers=H).json()
    assert cleared["series"] is None and "series" in cleared["locked"]
    with session_scope() as db:
        _scan(db, _dump(db))
        assert db.get(Audiobook, sid).series == "Zsr1 Saga" and db.get(Audiobook, sid).series_index == 2.5
        assert db.get(Audiobook, p1id).series is None


def test_accept_keeps_author_title_layout_locks_the_series_and_the_library_finds_it(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        dump = _dump(db)
        intake = Path(dump.path) / "Audiobooks"
        one = _book(intake / "Zsr2" / "Zsr2 - Tom 1 - Alpha")
        _book(intake / "Zsr2" / "Zsr2 - Tom 2 - Beta")
        _scan(db, dump)
        a = _row(db, one)
        assert (a.series, a.series_index) == ("Zsr2", 1.0)
        aid = a.id
    admin = _admin()
    res = admin.post(f"/api/dump/audiobooks/{aid}/accept", headers=H)
    assert res.status_code == 200, res.text
    with session_scope() as db:
        a = db.get(Audiobook, aid)
        assert Path(a.path).parent.parent == Path(lib.path)  # Author/Title, no series folder level
        assert {"series", "series_index"} <= audiobooks.locked(a)
        _scan(db, lib)
        assert (db.get(Audiobook, aid).series, db.get(Audiobook, aid).series_index) == ("Zsr2", 1.0)
    found = admin.get("/api/audiobooks?q=zsr2").json()["items"]
    assert [i["id"] for i in found] == [aid] and found[0]["series"] == "Zsr2"


def test_library_audiobooks_get_no_proposal(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = _book(Path(lib.path) / AUTHOR / "Zsr3 Saga" / "Zsr3 Saga - Tom 1")
        _scan(db, lib)
        a = db.scalar(select(Audiobook).where(Audiobook.path == str(folder)))
        assert a is not None and a.series is None  # existing library audiobooks are never regrouped
