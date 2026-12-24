"""A new audiobook whose tags carry only a web address as the comment gets no description (a release's or a
catalogue's link is no text about the book); an audiobook read before keeps what its tags give, as before."""

import os
import sys
from pathlib import Path

import pytest

from app.db import session_scope
from app.services.audiobooks import real_description
from tests.test_audiobooks import _audio_lib, _row, _scan
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402


def _comment(path: Path, text: str) -> None:
    from mutagen.id3 import COMM, ID3

    tags = ID3(str(path))
    tags.delall("COMM")
    tags.add(COMM(encoding=3, lang="eng", desc="", text=[text]))
    tags.save(str(path), v2_version=3)


@pytest.mark.parametrize("text,real", [
    ("https://example.org/zz-time-travel-book/", False),
    ("  http://example.org/a?b=1  ", False),
    ("www.example.org", False),
    ("example.org/zz-book", False),
    ("https://example.org/one https://example.org/two", False),
    ("<https://example.org/x>", False),
    ("", False),
    ("   ", False),
    ("A traveller builds a machine and goes far into the future.", True),
    ("Read by a volunteer. More at https://example.org/zz", True),
    ("A short story about a long journey", True),
    ("First text.", True),
    # a signature or a note about the recording
    ("by-NightOwl", False),
    ("Ripped by NightOwl", False),
    ("example.org/shop", False),
    ("FULL CAST", False),
    ("zespół lektorów", False),
    ("Czyta: Jan Zewski", False),
    ("czyta Jan Zewski.", False),
    ("Read by Ann Vale", False),
    ("...", False),
])
def test_only_a_link_is_no_description(text, real):
    assert real_description(text) is real


def test_a_new_audiobook_with_a_link_as_its_comment_gets_no_description(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        link = Path(lib.path) / "Zz Link Author" / "Zz Link Book"
        track = audiofiles.make_mp3(link / "01 Part.mp3", 1.0, title="Part 1", artist="Zz Link Author")
        _comment(track, "https://example.org/zz-link-book/")
        text = Path(lib.path) / "Zz Link Author" / "Zz Text Book"
        track2 = audiofiles.make_mp3(text / "01 Part.mp3", 1.0, title="Part 1", artist="Zz Link Author")
        _comment(track2, "A short story about a long journey.")
        _scan(db, lib)
        assert _row(db, link).description is None
        assert _row(db, text).description == "A short story about a long journey."


def test_an_audiobook_read_before_keeps_what_its_tags_say(libs):  # noqa: F811
    with session_scope() as db:
        lib = _audio_lib(db, libs)
        folder = Path(lib.path) / "Zz Link Author" / "Zz Kept Book"
        track = audiofiles.make_mp3(folder / "01 Part.mp3", 1.0, title="Part 1", artist="Zz Link Author")
        _comment(track, "First text.")
        _scan(db, lib)
        assert _row(db, folder).description == "First text."
        _comment(track, "https://example.org/zz-kept-book/")  # the tags change later: read as before
        st = track.stat()
        os.utime(track, (st.st_atime, st.st_mtime - 100))
        _scan(db, lib)
        a = _row(db, folder)
        assert a.description == "https://example.org/zz-kept-book/"
        a.description = None  # taken away in the corrections review: a scan does not bring the note back
        os.utime(track, (st.st_atime, st.st_mtime - 200))
        _scan(db, lib)
        assert _row(db, folder).description is None
