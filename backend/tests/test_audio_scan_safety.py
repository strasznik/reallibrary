"""One audiobook or podcast whose files cannot be put in order never stops the scan of the others."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Audiobook, Library, Podcast
from app.services import audiobooks, podcasts, scanner
from tests.test_audiobooks import _audio_lib
from tests.test_podcasts import _leave_no_trace, _podcast_lib  # noqa: F401 (fixture)
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402


@pytest.mark.parametrize("module, make_library, model", [(audiobooks, _audio_lib, Audiobook),
                                                        (podcasts, _podcast_lib, Podcast)])
def test_one_broken_name_never_stops_the_scan(libs, monkeypatch, module, make_library, model):  # noqa: F811
    with session_scope() as db:
        lib = make_library(db, libs)
        root = Path(lib.path) / "Scan Safety"
        for name in ("A First", "B Broken", "C Last"):
            audiofiles.make_mp3(root / name / "01.mp3", 0.3)
        db.commit()
        scanner.scan_library(db, lib)
        db.commit()
        ids = {Path(r.path).name: r.id for r in db.scalars(select(model).where(model.path.startswith(str(root))))}
        assert set(ids) == {"A First", "B Broken", "C Last"}
        for name in ("B Broken", "C Last", "D New"):
            audiofiles.make_mp3(root / name / "02.mp3", 0.3)
        plain = module.unit_stamp

        def stamp(unit):
            if unit.path.name == "B Broken":
                raise ValueError("a name no order can be made of")
            return plain(unit)

        monkeypatch.setattr(module, "unit_stamp", stamp)
        stats = scanner.scan_library(db, lib)
        db.commit()
        assert stats["errors"] == 1
        rows = {Path(r.path).name: r for r in db.scalars(select(model).where(model.path.startswith(str(root))))}
        size = (lambda r: r.track_count) if model is Audiobook else (lambda r: r.episode_count)
        assert {n: size(r) for n, r in rows.items()} == {"A First": 1, "B Broken": 1, "C Last": 2, "D New": 1}
        assert rows["B Broken"].id == ids["B Broken"] and not rows["B Broken"].missing  # kept as it was
        for r in rows.values():
            db.delete(r)
        import shutil

        shutil.rmtree(root)
        db.commit()
        assert db.get(Library, lib.id) is not None
