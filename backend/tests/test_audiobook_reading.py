"""What an audiobook's files say (services/audiobooks.py): the playing order from playlists, names and track tags; the
title, the author, the reader and the year from the layout, the names and the tags; letters of another code page;
chapters of a cue sheet. Invented names, files without sound (the tags are given)."""

import json
import os
import time
from pathlib import Path

import pytest

from app.models import Audiobook, AudioTrack
from app.services import audiobooks
from app.services.audiobook_known import Known
from app.services.audiobooks import TrackInfo
from app.services.authors import author_key


@pytest.fixture
def book(tmp_path, monkeypatch):
    """``read(folder, files, tags=..., dump=..., root=...)`` -> the audiobook as a new import would store it. ``files``:
    names, or {name: tags}; ``texts``: other files with their text."""
    tags: dict[str, TrackInfo] = {}
    monkeypatch.setattr(audiobooks, "read_track", lambda path, **_kw: tags.get(str(path)) or TrackInfo(duration=600.0))

    def read(folder: str, files=("01.mp3", "02.mp3"), *, dump: bool = True, texts: dict[str, bytes] | None = None,
             people=frozenset(), old: dict[str, AudioTrack] | None = None, **common) -> Audiobook:
        given = files if isinstance(files, dict) else {name: {} for name in files}
        for i, (name, own) in enumerate(given.items()):
            path = tmp_path / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
            os.utime(path, (1_700_000_000 + i,) * 2)
            tags[str(path)] = TrackInfo(**{"duration": 600.0} | common | own)
        for name, data in (texts or {}).items():
            (tmp_path / folder / name).write_bytes(data)
        [unit] = [u for u in audiobooks.discover(tmp_path, Known()) if (tmp_path / folder) in (u.path, u.path.parent)]
        a = Audiobook()
        audiobooks.apply_read(a, unit, tmp_path, audiobooks.read_unit(unit, old or {}), dump=dump, people=people)
        return a

    return read


def _order(a: Audiobook) -> list[str]:
    return [t.rel_path for t in a.tracks]


def _chapters(a: Audiobook) -> list[dict]:
    return json.loads(a.chapters_json)


# --- the playing order ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ordered", [
    ["Prolog.mp3", "Rozdział 1.mp3", "Rozdział 2.mp3", "Rozdział 10.mp3", "Epilog.mp3"],
    ["Opening Credits.mp3", "Chapter 1.mp3", "Chapter 2.mp3", "End Credits.mp3"],
    ["I - Ferry.mp3", "II - Lock.mp3", "IV - Rain.mp3", "V - Bridge.mp3", "IX - Home.mp3"],
    ["CD 1/01.mp3", "CD2/01.mp3", "Disk 3/01.mp3", "CD 10/01.mp3"],
    ["Intro.mp3", "CD1/01.mp3", "CD2/01.mp3", "Epilogue.mp3"],
    ["CD1/01.mp3", "CD1/Epilogue.mp3", "CD2/01.mp3"],
    ["1-01 Lock.mp3", "1-02 Bridge.mp3", "2-01 Anchor.mp3"],
    ["Alpha.mp3", "Ferry.mp3", "Lock.mp3"],  # nothing to go by: the names
])
def test_the_order_the_names_give(book, ordered):
    assert _order(book("B", sorted(ordered, key=lambda n: n[::-1]))) == ordered


def test_track_tags_order_names_without_numbers(book):
    names = ["The Lock.mp3", "A Letter.mp3", "Night Train.mp3", "Beacon.mp3"]
    assert _order(book("Own", {n: {"number": i} for i, n in enumerate(names, 1)})) == names
    discs = {"The Lock.mp3": {"disc": 1, "number": 2}, "A Letter.mp3": {"disc": 2, "number": 1},
             "Beacon.mp3": {"disc": 1, "number": 1}}
    assert _order(book("Discs", discs)) == ["Beacon.mp3", "The Lock.mp3", "A Letter.mp3"]
    # a title with a digit among them is no count
    titles = ["The Lock.mp3", "Room 12.mp3", "A Letter.mp3"]
    assert _order(book("Digit", {n: {"number": i} for i, n in enumerate(titles, 1)})) == titles
    # the same number on every track, or one without: they say nothing
    assert _order(book("Same", {n: {"number": 1} for n in names})) == sorted(names)
    assert _order(book("Gap", {n: {"number": i or None} for i, n in enumerate(names)})) == sorted(names)
    # names with numbers are not asked again
    counted = {"01 Lock.mp3": {"number": 2}, "02 Ferry.mp3": {"number": 1}}
    assert _order(book("Counted", counted)) == ["01 Lock.mp3", "02 Ferry.mp3"]


@pytest.mark.parametrize("files, playlist, ordered", [
    (["alpha.mp3", "beta.mp3", "gamma.mp3"], "gamma.mp3\nalpha.mp3\nbeta.mp3\n", ["gamma.mp3", "alpha.mp3", "beta.mp3"]),
    # made on another computer: full paths, addresses, another writing of a letter
    (["alpha.mp3", "beta.mp3", "gamma.mp3"], "D:\\Audio\\B\\gamma.mp3\nD:\\Audio\\B\\alpha.mp3\nD:\\Audio\\B\\beta.mp3",
     ["gamma.mp3", "alpha.mp3", "beta.mp3"]),
    (["a b.mp3", "c.mp3"], "#EXTM3U\n./c.mp3\n./a%20b.mp3\n", ["c.mp3", "a b.mp3"]),
    (["ćma.mp3", "bąk.mp3"], "c\u0301ma.mp3\nba\u0328k.mp3\n", ["ćma.mp3", "bąk.mp3"]),
    # an old playlist that does not know the tracks that count themselves
    (["01.mp3", "02.mp3", "03.mp3", "04.mp3"], "04.mp3\n03.mp3\n", ["01.mp3", "02.mp3", "03.mp3", "04.mp3"]),
    (["a.mp3", "b.mp3", "c.mp3", "d.mp3", "e.mp3"], "d.mp3\nc.mp3\n", ["a.mp3", "b.mp3", "c.mp3", "d.mp3", "e.mp3"]),
    # a playlist that names most: the rest follow
    (["a.mp3", "b.mp3", "c.mp3"], "c.mp3\na.mp3\n", ["c.mp3", "a.mp3", "b.mp3"]),
    # a bare name that two discs have says nothing
    (["CD1/01.mp3", "CD2/01.mp3"], "01.mp3\n", ["CD1/01.mp3", "CD2/01.mp3"]),
])
def test_a_playlist_orders_the_tracks_it_knows(book, files, playlist, ordered):
    assert _order(book("B", files, texts={"list.m3u": playlist.encode()})) == ordered


def test_a_playlist_in_an_old_code_page(book):
    for page in ("cp1250", "iso8859-2", "cp852"):
        a = book(page, ["żółw.mp3", "ćma.mp3", "łoś.mp3"], texts={"list.m3u": "żółw.mp3\nłoś.mp3\nćma.mp3".encode(page)})
        assert _order(a) == ["żółw.mp3", "łoś.mp3", "ćma.mp3"], page


# --- names -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("folder, title, author, narrator, year", [
    ("Nora Vale - Winter Ferry (read by Tom Reader)", "Winter Ferry", "Nora Vale", "Tom Reader", None),
    ("Jan Zagrodny - Cichy most - czyta Ewa Lektorska [2019]", "Cichy most", "Jan Zagrodny", "Ewa Lektorska", 2019),
    ("Karl Brenner - Der stille Hafen (Ungekürzte Lesung)", "Der stille Hafen", "Karl Brenner", None, None),
    ("Audiobook - Jan Zagrodny - Cichy most", "Cichy most", "Jan Zagrodny", None, None),
    ("Terry Holt/Sword Saga/Vol. 1 - 1994 - First Rule {Sam Reeder}", "Sword Saga - Vol. 1 - First Rule", "Terry Holt",
     "Sam Reeder", 1994),
    ("Terry Holt/1994 - First Rule", "First Rule", "Terry Holt", None, 1994),
    ("Terry Holt/Terry Holt - First Rule", "First Rule", "Terry Holt", None, None),
    ("Terry Holt/Quiet Power - A Short History", "Quiet Power - A Short History", "Terry Holt", None, None),
    ("Fantastyka/Jan Zagrodny/Cichy most", "Cichy most", "Jan Zagrodny", None, None),
    ("First Rule ({Terry Holt}) [2023]", "First Rule", "Terry Holt", None, 2023),
    ("Cichy most", "Cichy most", None, None, None),
    ("Terry Holt - 1994 - First Rule", "First Rule", "Terry Holt", None, 1994),
    ("Terry Holt - 1984", "1984", "Terry Holt", None, None),
    # a long dash: only beside a person, titles have it too
    ("Jan Zagrodny \u2013 Cichy most", "Cichy most", "Jan Zagrodny", None, None),
    ("Cichy most \u2013 Jan Zagrodny", "Cichy most", "Jan Zagrodny", None, None),
    ("Quiet Power \u2013 A Short History", "Quiet Power \u2013 A Short History", None, None, None),
    # a folder that only holds audiobooks is no author
    ("Audiobooki PL/Jan Zagrodny - Cichy most", "Cichy most", "Jan Zagrodny", None, None),
    ("Audiobooks/Terry Holt/First Rule", "First Rule", "Terry Holt", None, None),
    # a series folder is no author whose name the title may lose
    ("Harbour Tales/Harbour Tales - Tom IV - Winter Ferry", "Harbour Tales - Tom IV - Winter Ferry", "Harbour Tales", None,
     None),
])
def test_names_without_tags(book, folder, title, author, narrator, year):
    a = book(folder)
    assert (a.title, a.author, a.narrator, a.year) == (title, author, narrator, year)


def test_the_author_may_stand_on_either_side(book):
    a = book("Winter Ferry - Zed Quillwright", people=frozenset({author_key("Zed Quillwright")}))
    assert (a.title, a.author) == ("Winter Ferry", "Zed Quillwright")
    a = book("Night Train - Zorro Quax", artist="Zorro Quax")  # nobody knows him, the tags do
    assert (a.title, a.author) == ("Night Train", "Zorro Quax")


def test_a_publisher_beside_an_author_nobody_knows(book):
    a = book("dl_77", album="Winter Ferry", artist="Zed Quillwright", album_artist="Northwind Audio Publishing")
    assert (a.title, a.author) == ("Winter Ferry", "Zed Quillwright")
    assert book("dl_78", album="Winter Ferry", artist="Northwind Audio").author == "Northwind Audio"  # nothing better


@pytest.mark.parametrize("blank", [" ", "\u00a0", "\u3000", "\u00a0 "])
def test_a_long_run_of_blanks_in_a_tag_is_one_blank(book, blank):
    started = time.process_time()
    tags = {"artist": ["Zed" + blank * 40_000 + "Quillwright"], "albumartist": ["Northwind Audio Publishing"]}
    artist, album_artist = (audiobooks._first(tags, key) for key in ("artist", "albumartist"))
    assert artist == "Zed Quillwright"
    a = book("dl_77", album="Winter Ferry", artist=artist, album_artist=album_artist)
    assert (a.title, a.author) == ("Winter Ferry", "Zed Quillwright")
    assert time.process_time() - started < 5


@pytest.mark.parametrize("tags, title, author", [
    ({"album": "Cichy most", "artist": "portNOVA"}, "Cichy most", "Jan Zagrodny"),  # a publisher
    ({"album": "Cichy most", "artist": "Example Audio", "album_artist": "Jan Zagrodny"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "Unknown Album (1)", "artist": "Unknown Artist"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "Nieznany album", "artist": "Nieznany wykonawca"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "Audiobook", "artist": "www.example.com"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "Cichy most (Unabridged)", "artist": "Jan Zagrodny"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "Cichy most CD1", "artist": "Jan Zagrodny"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "CD 1", "artist": "Jan Zagrodny"}, "Cichy most", "Jan Zagrodny"),
    ({"album": "Inny tytuł", "artist": "Ewa Zielna"}, "Inny tytuł", "Ewa Zielna"),  # real tags win in the Dump
    ({"album": "Cichy most", "artist": "Cichy most"}, "Cichy most", "Jan Zagrodny"),
])
def test_tags_that_name_nobody_leave_the_folder_its_say(book, tags, title, author):
    a = book("Jan Zagrodny - Cichy most", **tags)
    assert (a.title, a.author) == (title, author)


def test_the_library_keeps_its_layout_and_an_author_folder_with_one_book_is_no_title(book):
    a = book("Nora Vale/Winter Ferry", dump=False, album="Something Else", artist="Tom Reader")
    assert (a.title, a.author) == ("Winter Ferry", "Nora Vale")
    a = book("Zed Quillwright", ["The Lock.m4b"], dump=False, title="The Lock", artist="Zed Quillwright")
    assert (a.title, a.author) == ("The Lock", "Zed Quillwright")


def test_the_reader_from_the_comment_and_no_note_as_a_description(book):
    a = book("Nora Vale - Winter Ferry", comment="Czyta: Ewa Lektorska")
    assert (a.narrator, a.description) == ("Ewa Lektorska", None)
    a = book("Nora Vale - Night Train", comment="A traveller misses the last train.")
    assert (a.narrator, a.description) == (None, "A traveller misses the last train.")


def test_letters_of_another_code_page(book):
    files = {"01.mp3": {"title": "Rozdzia³ 1"}, "02.mp3": {"title": "£ódka"}, "03.mp3": {"title": "Legêdy"}}
    a = book("Cichy most", files, artist="Jaros³aw Zagrodny", album="Cichy most")
    assert a.author == "Jarosław Zagrodny" and [t.title for t in a.tracks] == ["Rozdział 1", "Łódka", "Legędy"]
    a = book("Der Hafen", {"01.mp3": {"title": "Größe"}, "02.mp3": {"title": "10 m³"}}, artist="Jörg Müller")
    assert a.author == "Jörg Müller" and [t.title for t in a.tracks] == ["Größe", "10 m³"]


# --- chapters --------------------------------------------------------------------------------------------------------

_CUE = """TITLE "Winter Ferry"
FILE "Winter Ferry.mp3" MP3
  TRACK 01 AUDIO
    TITLE "Przystań"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "The Lock"
    INDEX 00 04:58:00
    INDEX 01 05:00:15
  TRACK 03 AUDIO
    INDEX 01 08:30:00
"""


@pytest.mark.parametrize("page", ["utf-8-sig", "cp1250"])
def test_a_cue_sheet_gives_a_file_its_chapters(book, page):
    a = book("Nora Vale - Winter Ferry", ["Winter Ferry.mp3"], texts={"Winter Ferry.cue": _CUE.encode(page)})
    assert [(c["title"], c["start"]) for c in _chapters(a)] == [("Przystań", 0.0), ("The Lock", 300.2), ("3", 510.0)]


def test_a_cue_sheet_of_another_recording_or_beside_real_chapters_is_not_used(book):
    cue = {"Winter Ferry.cue": _CUE.encode()}
    assert _chapters(book("Short", {"Winter Ferry.mp3": {"duration": 400.0}}, texts=cue)) == []
    own = [(0.0, "One"), (100.0, "Two")]
    a = book("Own", {"Winter Ferry.m4b": {"chapters": own}}, texts=cue)
    assert [c["title"] for c in _chapters(a)] == ["One", "Two"]
    assert _chapters(book("Mixed up", ["Winter Ferry.mp3"], texts={
        "Winter Ferry.cue": _CUE.replace("08:30:00", "03:30:00").encode()})) == []
    # a book of several files keeps its files as chapters
    assert [c["title"] for c in _chapters(book("Files", ["01.mp3", "02.mp3"], texts=cue))] == ["01", "02"]


def test_chapters_of_several_files_with_chapters_of_their_own(book):
    files = {"Ferry - Part 1.m4b": {"chapters": [(0.0, "One"), (300.0, "Two")]},
             "Ferry - Part 2.m4b": {"chapters": [(0.0, "Three"), (250.0, "Four")]}}
    a = book("Ferry", files)
    assert [(c["title"], c["start"], c["track"], c["offset"]) for c in _chapters(a)] == [
        ("One", 0.0, 0, 0.0), ("Two", 300.0, 0, 300.0), ("Three", 600.0, 1, 0.0), ("Four", 850.0, 1, 250.0)]


def test_the_cue_sheet_is_part_of_what_a_scan_compares(tmp_path):
    (tmp_path / "Ferry.mp3").write_bytes(b"x")
    before = audiobooks.unit_stamp(audiobooks.unit_at(tmp_path / "Ferry.mp3", False))
    Path(tmp_path / "Ferry.cue").write_text(_CUE, encoding="utf-8")
    unit = audiobooks.unit_at(tmp_path / "Ferry.mp3", False)
    assert audiobooks.unit_stamp(unit) != before
    assert audiobooks.own_files(unit) == [tmp_path / "Ferry.mp3", tmp_path / "Ferry.cue"]  # it moves along
