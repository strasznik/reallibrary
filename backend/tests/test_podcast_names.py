"""What the names of podcast episodes say (services/podcast_names.py): dates in every spelling, episode numbers of
several languages, the numbers that are none, the order with a trailer or a bonus among the episodes, season and year
folders named after their show, the front cover, broken letters in the tags."""

import shutil
import sys
import time
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import get_config
from app.db import session_scope
from app.models import Library, Podcast
from app.services import podcast_names as names
from app.services import podcasts, scanner
from app.services.podcast_names import PLAIN, Style, date_in, is_season, number_in, order_episodes, style_of
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import audiofiles  # noqa: E402


# --- one name ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, day, title", [
    ("2024-05-01 Harbour Talk", "2024-05-01", "Harbour Talk"),
    ("Harbour_Talk_20240501", "2024-05-01", "Harbour Talk"),
    ("[2024-05-01] Harbour Talk", "2024-05-01", "Harbour Talk"),
    ("2024-05-01T06_00_00Z Harbour Talk", "2024-05-01", "Harbour Talk"),
    ("2024-05-01_0600_Harbour_Talk", "2024-05-01", "Harbour Talk"),
    ("20240501060000 Harbour Talk", "2024-05-01", "Harbour Talk"),
    ("1.5.2024 Rozmowa", "2024-05-01", "Rozmowa"),
    ("05-31-2024 Harbour Talk", "2024-05-31", "Harbour Talk"),  # no month 31: the month goes first
    ("May 1, 2024 - Harbour Talk", "2024-05-01", "Harbour Talk"),
    ("Harbour Talk 3rd Sep 2024", "2024-09-03", "Harbour Talk"),
    ("1 maja 2024 - Rozmowa", "2024-05-01", "Rozmowa"),
    # what follows the date stays in the title unless it is a time
    ("2024-05-01 2001 A Space Odyssey", "2024-05-01", "2001 A Space Odyssey"),
    ("2024-05-01 - 1200 Miles", "2024-05-01", "1200 Miles"),
    ("2024-05-01 99 Balloons", "2024-05-01", "99 Balloons"),
    # no dates
    ("240501 Harbour Talk", None, "240501 Harbour Talk"),  # one name alone cannot tell
    ("2024-13-45 Harbour Talk", None, "2024-13-45 Harbour Talk"),
    ("Harbour Talk 2024-05", None, "Harbour Talk 2024-05"),
    ("May 2024 Harbour Talk", None, "May 2024 Harbour Talk"),
])
def test_dates_and_the_title_without_them(name, day, title):
    assert (date_in(name)[0], names.title_from_name(name)) == (day, title)


@pytest.mark.parametrize("name, number", [
    ("S02E05 Talk", 2005), ("S2 E5 Talk", 2005), ("2x05 Talk", 2005),
    ("Season 2 Episode 5 - Talk", 2005), ("Sezon 2 odcinek 5", 2005), ("Staffel 2 Folge 5", 2005),
    ("Episode 12: Talk", 12), ("EP#12", 12), ("Odcinek nr 12", 12), ("Épisode 12", 12), ("Episodio 12 - Charla", 12),
    ("Puntata 12", 12), ("Avsnitt 12", 12), ("Выпуск 12", 12), ("harbour-talk-episode-12", 12),
    ("E12 - Talk", 12), ("e12_talk", 12), ("#42 Talk", 42), ("(12) Talk", 12), ("nr 12 Rozmowa", 12),
    ("No. 5 Talk", 5), ("012 - Talk", 12), ("0123 Talk", 123), ("00 - Trailer", 0), ("7.", 7),
    ("Harbour Talk 007 - The Lock", 7),
    # no episode numbers
    ("3 Things About Harbours", None), ("10 Tips for Sailors", None), ("99% Harbour", None), ("1984 and Us", None),
    ("2023 Review", None), ("Harbour Talk Part 2", None), ("No Country for Radio", None), ("Shop no1 in town", None),
    ("Bonus Episode 3", None), ("2024-05-01_0600_Talk", None), ("12-13 Double", None), ("1716875349_talk", None),
    ("Interview with 50 Cent", None), ("Apollo 13", None), ("Harbour Talk 45", None), ("1.5 Hours of Rain", None),
    ("Hope 2 Folge", None), ("Trailer", None), ("Harbour Talk 45 - The Lock", None), ("Agent 007", None),
])
def test_episode_numbers(name, number):
    assert number_in(name) == number


def test_names_are_read_in_the_style_of_their_podcast():
    counted = [f"Harbour Talk {n}" for n in range(40, 48)]
    assert style_of(counted).counted and number_in("Harbour Talk 45", style_of(counted)) == 45
    titled = [f"Harbour Talk {n} - {w}" for n, w in enumerate(("Ferry 7", "Lock", "Rain", "Fog"), 9)]
    assert [number_in(n, style_of(titled)) for n in titled] == [9, 10, 11, 12]
    lead = [f"{n} The Lock" for n in range(1, 6)]
    assert [number_in(n, style_of(lead)) for n in lead] == [1, 2, 3, 4, 5]
    lists = ["3 Things About Harbours", "7 Habits of Sailors", "10 Tips", "5 Minutes with Nora", "50 Ways"]
    assert not style_of(lists).counted
    american = ["05-13-2024 Talk", "05-02-2024 Talk", "04-01-2024 Talk"]
    assert [date_in(n, style_of(american))[0] for n in american] == ["2024-05-13", "2024-05-02", "2024-04-01"]
    european = ["13-05-2024 Talk", "02-05-2024 Talk"]
    assert [date_in(n, style_of(european))[0] for n in european] == ["2024-05-13", "2024-05-02"]
    short = ["240501 Talk", "240508 Lock", "240515 Ferry"]
    assert [date_in(n, style_of(short))[0] for n in short] == ["2024-05-01", "2024-05-08", "2024-05-15"]
    assert style_of(["Talk 240501", "Ferry", "Lock", "Rain"]) == PLAIN and style_of([]) == PLAIN


@pytest.mark.parametrize("folder, season", [
    ("2023", True), ("Season 1", True), ("season_02", True), ("S03", True), ("Sezon 3 (2021)", True),
    ("Staffel 2", True), ("1. Staffel", True), ("2021-2022", True), ("Season IV", True),
    ("Harbour Talk", False), ("Harbour Talk 2023", False), ("Season of Storms", False), ("S", False), ("12", False),
    ("Bonus", False), ("1999 Radio", False), ("2023 Season Finale Special", False),
])
def test_season_and_year_folders(folder, season):
    assert is_season(folder) is season


def test_long_names_cost_no_time():
    began = time.perf_counter()
    for text in ("a-" * 50_000, "1 " * 50_000, "season " * 20_000, "(" * 100_000, "é" * 100_000, "ep" + "_" * 90_000):
        number_in(text)
        date_in(text)
        is_season(text)
        style_of([text, text + "1"])
    assert time.perf_counter() - began < 1.0


# --- the order -----------------------------------------------------------------------------------------------------

def _rows(*keys: str, days: list[int] | None = None, numbers: list[int | None] | None = None) -> list[dict]:
    style = style_of(keys)
    return [{"key": k, "date": date_in(k, style)[0], "number": numbers[i] if numbers else number_in(k, style),
             "mtime": float(days[i] if days else 5)} for i, k in enumerate(keys)]


def _order(rows: list[dict]) -> tuple[list[str], str]:
    ordered, rule = order_episodes(rows)
    return [r["key"] for r in ordered], rule


def test_one_episode_without_a_date_or_number_keeps_the_order_of_the_others():
    dated = ["Zebra 20240105", "Apple 20240210", "Mango 20240301"]
    assert _order(_rows(*dated, "Trailer")) == (["Trailer", *dated], "date")
    assert _order(_rows(*dated, "Outtakes")) == ([*dated, "Outtakes"], "date")
    # the files' dates follow the episodes: they say where the bonus belongs
    keys = ["#1 Zed", "#2 Alpha", "Bonus chat", "#3 Mid", "#4 Low"]
    assert _order(_rows(*keys, days=[1, 2, 3, 4, 5])) == (keys, "number")
    dated = [f"2024-0{m}-02 {w}" for m, w in enumerate(("Quay", "Ember", "Moss", "Anchor"), 1)]
    assert _order(_rows("Zero hour", *dated, "Farewell", days=[1, 2, 3, 4, 5, 6])) == (
        ["Zero hour", *dated, "Farewell"], "date")  # two of three have a date
    many = [f"Talk 202401{d:02}" for d in range(1, 13)]
    assert _order(_rows("Outtakes", "Teaser", "Pilot", *many)) == (["Pilot", "Teaser", *many, "Outtakes"], "date")


def test_seasons_written_as_words_follow_each_other():
    keys = ["Season 1 Episode 1", "Season 1 Episode 2", "Season 2 Episode 1", "Season 2 Episode 2"]
    assert _order(_rows(*reversed(keys))) == (keys, "number")


def test_numbers_that_are_all_the_same_say_nothing():
    keys = ["Zebra", "Apple", "Mango"]
    assert _order(_rows(*keys, days=[1, 2, 3], numbers=[1, 1, 1])) == (keys, "file_date")


def test_a_title_with_a_digit_does_not_switch_the_file_dates_off():
    keys = ["Zebra", "Apollo 13", "Mango"]
    assert _order(_rows(*keys, days=[1, 2, 3])) == (keys, "file_date")
    named = ["Part 9 y", "Part 10 x"]
    assert _order(_rows("Part 10 x", "Part 9 y", days=[1, 2])) == (named, "name")
    assert _order([]) == ([], "name")


# --- podcasts in the library ---------------------------------------------------------------------------------------

@pytest.fixture
def shows(libs):  # noqa: F811
    """An empty podcast library of this file's own; it and its podcasts go afterwards."""
    root = get_config().library_dir / "Znames Podcasts"
    root.mkdir(parents=True, exist_ok=True)
    with session_scope() as db:
        lib = Library(name="Znames Podcasts", path=str(root), kind="podcast", sort_order=9)
        db.add(lib)
        db.flush()
        lib_id = lib.id
    yield root, lib_id
    with session_scope() as db:
        for p in db.scalars(select(Podcast).where(Podcast.path.like("%Znames%"))):
            db.delete(p)
        db.flush()
        db.delete(db.get(Library, lib_id))
    shutil.rmtree(root, ignore_errors=True)


def _scan(lib_id: int, **kw) -> dict:
    with session_scope() as db:
        return scanner.scan_library(db, db.get(Library, lib_id), **kw)


def _shows(lib_id: int) -> dict[str, list[tuple]]:
    with session_scope() as db:
        rows = db.scalars(select(Podcast).where(Podcast.library_id == lib_id, Podcast.missing.is_(False)))
        return {p.title: [(e.key, e.number, e.date) for e in p.episodes] for p in rows}


def test_season_and_year_folders_carry_the_name_of_their_show(shows):
    root, lib_id = shows
    for rel in ("Ferry Show/Season 1/Ep 1.mp3", "Ferry Show/Season 2/Ep 1.mp3", "Ferry Show/2023/Ep 9.mp3",
                "Ferry Show/Bonus talks/Ep 1.mp3", "2024/Ep 1.mp3"):
        audiofiles.make_mp3(root / rel, 1.0)
    _scan(lib_id)
    assert set(_shows(lib_id)) == {"Ferry Show - Season 1", "Ferry Show - Season 2", "Ferry Show - 2023", "Bonus talks",
                                   "2024"}


def test_a_podcast_known_by_its_folder_name_keeps_it(shows):
    root, lib_id = shows
    folder = root / "Ferry Show" / "2023"
    audiofiles.make_mp3(folder / "Ep 1.mp3", 1.0)
    with session_scope() as db:
        db.add(Podcast(path=str(folder), library_id=lib_id, title="2023"))
    audiofiles.make_mp3(folder / "Ep 2.mp3", 1.0)
    _scan(lib_id)
    assert set(_shows(lib_id)) == {"2023"}


def test_the_dump_shows_the_season_under_its_show_and_the_top_folder_as_it_is(libs):  # noqa: F811
    with session_scope() as db:
        dump = db.scalar(select(Library).where(Library.is_dump.is_(True)))
        root = Path(dump.path) / "Podcasts"
        p = Podcast(path=str(root / "Ferry Show" / "Sezon 2"), library_id=dump.id, library=dump)
        assert podcasts.folder_title(p, Path(p.path)) == "Ferry Show - Sezon 2"
        assert podcasts.folder_title(p, root / "2023") == "2023"
        db.expunge(p) if p in db else None


def test_an_added_episode_gives_the_unchanged_ones_todays_numbers_without_opening_them(shows, monkeypatch):
    root, lib_id = shows
    folder = root / "Ferry Show"
    for name in ("Season 1 Episode 1", "Season 1 Episode 2", "3 Things About Rain"):
        audiofiles.make_mp3(folder / f"{name}.mp3", 1.0)
    _scan(lib_id)
    with session_scope() as db:  # as an earlier version read them
        p = db.scalar(select(Podcast).where(Podcast.path == str(folder)))
        for e in p.episodes:
            e.number = {"Season 1 Episode 1": 1, "Season 1 Episode 2": 2, "3 Things About Rain": 3}[e.key]
            e.title = f"Kept {e.idx}"
    audiofiles.make_mp3(folder / "Season 2 Episode 1.mp3", 1.0)
    opened: list[str] = []
    real = podcasts.audiobooks.read_track
    monkeypatch.setattr(podcasts.audiobooks, "read_track",
                        lambda path, **kw: opened.append(Path(path).name) or real(path, **kw))
    monkeypatch.setattr(podcasts, "_cover_image", lambda unit: (folder, folder.stat()))  # no picture wanted
    _scan(lib_id)
    assert opened == ["Season 2 Episode 1.mp3"]
    [episodes] = _shows(lib_id).values()
    assert {k: n for k, n, _d in episodes} == {"Season 1 Episode 1": 1001, "Season 1 Episode 2": 1002,
                                              "3 Things About Rain": None, "Season 2 Episode 1": 2001}
    assert [k for k, _n, _d in episodes if k.startswith("S")] == ["Season 1 Episode 1", "Season 1 Episode 2",
                                                                "Season 2 Episode 1"]
    with session_scope() as db:
        assert sum(e.title.startswith("Kept") for e in
                   db.scalar(select(Podcast).where(Podcast.path == str(folder))).episodes) == 3


def test_a_number_from_the_tags_stays_with_an_unchanged_episode(tmp_path):
    e = podcasts.EpisodeFiles("Harbour Talk")
    prev = podcasts.PodcastEpisode(key=e.key, title="T", number=7, date="2024-05-01", audio_duration=1.0,
                                   video_duration=0.0)
    assert (podcasts._as_read_before(e, prev, PLAIN).number, podcasts._as_read_before(e, prev, PLAIN).date) == (
        7, "2024-05-01")
    assert podcasts._as_read_before(podcasts.EpisodeFiles("7 Habits"), prev, PLAIN).number is None
    assert podcasts._as_read_before(podcasts.EpisodeFiles("7 Locks"), prev, Style(counted=True)).number == 7


def test_the_front_cover_is_chosen_not_the_biggest_picture(tmp_path):
    def unit(*pictures: tuple[str, int]) -> podcasts.Unit:
        for name, side in pictures:
            Image.effect_noise((side, side), 90).convert("RGB").save(tmp_path / name)
        found = [(tmp_path / n, (tmp_path / n).stat()) for n, _s in pictures]
        return podcasts.Unit(tmp_path, [podcasts.EpisodeFiles("Ep 1")], found)

    assert podcasts._cover_image(unit(("Ferry Show - Front.jpg", 40), ("back.jpg", 200)))[0].name == "Ferry Show - Front.jpg"
    assert podcasts._cover_image(unit(("banner.png", 200), ("cover.png", 30)))[0].name == "cover.png"
    assert podcasts._cover_image(unit(("Ep 1.jpg", 60))) is None  # an episode's own picture


def test_broken_letters_in_the_tags_are_read_right(shows):
    root, lib_id = shows
    folder = root / "Rozmowy"
    for n, title in ((1, "Rozdzia³ o rzece"), (2, "Jaros³aw i ³ódka"), (3, "¯aglowce")):
        audiofiles.make_mp3(folder / f"Odcinek {n}.mp3", 1.0, title=title, artist="Micha³ Zewski")
    _scan(lib_id)
    with session_scope() as db:
        p = db.scalar(select(Podcast).where(Podcast.path == str(folder)))
        assert (p.author, [e.title for e in p.episodes]) == ("Michał Zewski", ["Rozdział o rzece", "Jarosław i łódka",
                                                                           "Żaglowce"])
