"""A move whose own marker file (audiobooks.Move ``made`` / ``drop``) would not go at first: the journal waits for it, and ends
once it is gone."""

from pathlib import Path

import pytest

from app.db import session_scope
from app.services import audiobooks


@pytest.mark.parametrize("finished", [True, False])
def test_a_marker_that_would_not_go_keeps_the_journal_only_until_it_goes(tmp_path, monkeypatch, finished):
    marker = tmp_path / audiobooks.PARTS_FILE
    marker.write_text("{}", encoding="utf-8")
    (tmp_path / "a.mp3").write_bytes(b"a")
    move = audiobooks.Move(tmp_path / "x", [(tmp_path / "a.mp3", tmp_path / "b.mp3")],
                           **{"drop" if finished else "made": [marker]})
    move.write_journal(None)
    move.run()
    unlink = Path.unlink

    def refuses(self, missing_ok=False):
        if self == marker:
            raise PermissionError("in use")
        unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "unlink", refuses)
        move.finish() if finished else move.undo()
        with session_scope() as db:
            audiobooks.retry_moves(db)
        assert len(audiobooks.pending_moves()) == 1
    with session_scope() as db:
        audiobooks.retry_moves(db)
    assert not audiobooks.pending_moves() and not marker.exists()
    assert [f.name for f in tmp_path.iterdir()] == ["b.mp3" if finished else "a.mp3"]
