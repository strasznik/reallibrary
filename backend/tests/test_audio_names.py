"""The names of audiobook files, folders and tags (services/audio_names.py) and tag texts in a wrong code page
(services/code_pages.py): what they say and, as important, the names they must leave alone. All names are invented."""

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import audio_names as names
from app.services import code_pages


def _files(*items):
    """("a.mp3", 90) -> listing entries of 90 MB; a plain name has 5 MB."""
    out = []
    for item in items:
        name, mb = item if isinstance(item, tuple) else (item, 5)
        out.append((Path("/x") / name, SimpleNamespace(st_size=int(mb * 1_000_000), st_mtime=0.0)))
    return out


# --- discs -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("folder, number", [
    ("CD1", 1), ("cd 02", 2), ("Disc_3", 3), ("Disk-4", 4), ("Płyta 5", 5), ("Plyta 5", 5), ("DVD 2", 2),
    ("cz.1", 1), ("Część II", 2), ("CZĘŚĆ 3", 3), ("Teil 4", 4), ("Pt. 2", 2), ("Partie 2", 2), ("Диск 2", 2),
    ("Disc 1 of 3", 1), ("CD 2 z 10", 2), ("Disc 2/3", 2), ("(Disc 2)", 2), ("CD 3 - The Harbour", 3),
    ("Winter Ferry CD1", 1), ("Winter Ferry (Disc 2)", 2), ("Winter Ferry - cz. III", 3), ("Winter_Ferry_-_CD_4", 4),
    ("Czéść 1".replace("Czé", "Czę"), 1),  # accents written as signs of their own
])
def test_a_disc_folder_of_the_book_winter_ferry(folder, number):
    assert names.disc_number(folder, ["Winter Ferry"]) == number


@pytest.mark.parametrize("folder", [
    "Winter Ferry", "Tom 1", "Volume 2", "Book 3", "Part 1 - The Harbour", "Winter Ferry 2", "2", "Discworld 1",
    "Night Train CD1", "The CD Shop", "Cdx", "Parti", "1984", "Partition 3", "Teiler 2", "Extras", "Tape Letters",
])
def test_a_folder_of_its_own(folder):
    assert names.disc_number(folder, ["Winter Ferry"]) is None


def test_a_title_without_its_disc():
    assert names.without_disc("Winter Ferry CD1") == "Winter Ferry"
    assert names.without_disc("Winter Ferry (Disc 1 of 2)") == "Winter Ferry"
    assert names.without_disc("Winter Ferry 2") == "Winter Ferry 2"
    assert names.without_disc("CD1") == "CD1"
    assert names.tail_disc("Night Train - CD2") == 2 and names.tail_disc("Night Train 2") is None


# --- the files of one folder --------------------------------------------------------------------------------------

@pytest.mark.parametrize("stems, one", [
    (["Winter Ferry - Part 1", "Winter Ferry - Part 2"], True),
    (["Winter Ferry (1 of 2)", "Winter Ferry (2 of 2)"], True),
    (["Winter Ferry - 01 - Opening Credits", "Winter Ferry - 02 - Chapter 1", "Winter Ferry - 03 - Epilogue"], True),
    (["01 - Rozdział 1", "02 - Rozdział 2", "03 - Posłowie"], True),
    (["Winter Ferry cz. I", "Winter Ferry cz. II"], True),
    (["Winter Ferry [B01], Part 1", "Winter Ferry [B01], Part 2"], True),
    (["01 Winter Ferry - Opening Credits", "02 Winter Ferry - Prologue", "03 Winter Ferry - Chapter 1"], True),
    (["01 Harbour Tales - Winter Ferry", "02 Harbour Tales - Night Train"], False),
    (["1. Harbour Tales 1", "2. Harbour Tales 2"], False),
    (["Winter Ferry", "Night Train"], False),
    (["Harbour Tales 1 - Winter Ferry", "Harbour Tales 2 - Night Train"], False),
    (["Harbour Tales 1", "Harbour Tales 2"], False),
    (["01 - Winter Ferry", "02 - Night Train"], False),
    (["Partisans", "Chaptering"], False),
    (["Winter Ferry"], False),
    (["Introduction to Harbours", "Night Train"], False),
])
def test_the_pieces_of_one_book(stems, one):
    assert names.pieces_of_one(stems) is one


def test_a_track_kept_in_two_formats_is_played_once():
    def kept(*files):
        return sorted(p.name for p, _ in names.one_format(_files(*files)))

    assert kept("01.mp3", "01.ogg", "02.mp3", "02.ogg") == ["01.mp3", "02.mp3"]
    assert kept(("01_64kb.mp3", 3), ("01_128kb.mp3", 6), ("02_64kb.mp3", 3), ("02_128kb.mp3", 6)) == [
        "01_128kb.mp3", "02_128kb.mp3"]
    assert kept(("Winter Ferry.m4b", 80), ("Winter Ferry.mp3", 90)) == ["Winter Ferry.m4b"]
    assert kept("01.mp3", "01.ogg", "02.mp3", "02.ogg", "03.ogg") == ["01.ogg", "02.ogg", "03.ogg"]  # the complete one
    # nothing repeated, or only a few names: left as it is
    assert len(kept("01.mp3", "02.mp3", "03.ogg")) == 3
    assert len(kept("01.mp3", "01.ogg", "02.mp3", "03.mp3", "04.mp3")) == 5


def test_a_folder_of_whole_books_and_one_long_book():
    def whole(*files):
        return names.whole_books(_files(*files))

    assert whole(("Winter Ferry.mp3", 300), ("Night Train.mp3", 250), ("The Harbour.mp3", 400))
    assert not whole(("Winter Ferry.mp3", 300), ("Night Train.mp3", 9))  # a short file is a track
    assert not whole(("Winter Ferry 1.mp3", 300), ("Winter Ferry 2.mp3", 300))
    assert not whole(("Winter Ferry A.mp3", 300), ("Winter Ferry B.mp3", 300))  # one name in two halves
    assert not whole(("Prologue.mp3", 90), ("Harbour.mp3", 90))
    assert not whole(("Winter Ferry.mp3", 300),)


def test_places_of_tracks_without_numbers():
    assert [names.place(s) for s in ("Prologue", "Opening Credits", "Wstęp", "The Harbour", "Intro 2",
                                     "Epilogue", "Posłowie", "End Credits", "Introvert")] == [-1, -1, -1, 0, 0, 1, 1, 1, 0]
    assert names.roman_numbers(["I - Ferry", "IX - Harbour", "V. Train"]) == [1, 9, 5]
    assert names.roman_numbers(["I - Ferry", "Harbour"]) is None
    assert names.roman_numbers(["I"]) is None
    assert names.numbered(["01", "02", "03", "04", "Epilogue"]) and not names.numbered(["01", "Prologue", "Epilogue"])


@pytest.mark.parametrize("paths, gone", [
    ([f"{i:03d} - Winter Ferry.mp3" for i in range(1, 31) if i not in (7, 8)], {"": [7, 8]}),
    ([f"CD1/{i:02d}.mp3" for i in range(1, 13) if i != 7] + [f"CD2/{i:02d}.mp3" for i in range(1, 7)], {"CD1": [7]}),
    ([f"Ferry 2 - Chapter {i}.mp3" for i in range(3, 12) if i != 5], {"": [5]}),
    # nothing is missing, or the numbers count something else
    ([f"{i:02d}.mp3" for i in range(1, 9)], {}),
    ([f"{i:02d}.mp3" for i in range(12, 20)], {}),  # the second disc goes on counting
    (["Chapter 1-2.mp3", "Chapter 3.mp3", "Chapter 4-5.mp3", "Chapter 6.mp3", "Chapter 7.mp3"], {}),
    ([f"1-{i:02d}.mp3" for i in (1, 2, 4)] + [f"2-{i:02d}.mp3" for i in (1, 2, 3)], {}),
    (["3 Things.mp3", "7 Habits.mp3", "10 Tips.mp3", "50 Ways.mp3", "99 Problems.mp3"], {}),
    (["01.mp3", "03.mp3"], {}),
    (["Prologue.mp3", *(f"{i:02d}.mp3" for i in (1, 2, 4, 5, 6))], {}),
])
def test_the_numbers_a_run_of_tracks_leaves_out(paths, gone):
    assert names.missing_numbers(paths) == gone


# --- readers and titles -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, reader, title", [
    ("Winter Ferry (czyta Jan Kowalski)", "Jan Kowalski", "Winter Ferry"),
    ("Winter Ferry (czyta: Jan Kowalski, 2011)", "Jan Kowalski", "Winter Ferry"),
    ("Winter Ferry [read by Ann Vale]", "Ann Vale", "Winter Ferry"),
    ("Winter Ferry - narrated by Ann Vale", "Ann Vale", "Winter Ferry"),
    ("Winter Ferry (gelesen von Tom Rehberg)", "Tom Rehberg", "Winter Ferry"),
    ("Winter Ferry (Sprecherin: Åsa Öberg)", "Åsa Öberg", "Winter Ferry"),
    ("Winter Ferry (lu par Élise Vernay) [2019]", "Élise Vernay", "Winter Ferry"),
    ("Зимний паром (читает Иван Петров)", "Иван Петров", "Зимний паром"),
    ("Winter_Ferry_czyta_Jan_Kowalski", "Jan Kowalski", "Winter Ferry"),
    ("Winter Ferry (czyta zespół lektorów)", "zespół lektorów", "Winter Ferry"),
    ("Winter Ferry (read by the author)", "", "Winter Ferry"),
    ("Winter Ferry (audiobook) czyta Jan", "Jan", "Winter Ferry"),
    ("Тихий мост (чит. Олег Голос)", "Олег Голос", "Тихий мост"),
    ("Tysta hamnen (uppläsare Nils Röst)", "Nils Röst", "Tysta hamnen"),
    # titles that only look like a note
    ("Dziewczyna, która czyta w metrze", "", "Dziewczyna, która czyta w metrze"),
    ("The Lektor Affair", "", "The Lektor Affair"),
    ("Ona czyta Prousta nocą", "", "Ona czyta Prousta nocą"),
    ("Kto czyta Prousta", "", "Kto czyta Prousta"),
    ("Winter Ferry (read by candlelight)", "", "Winter Ferry"),
])
def test_the_reader_named_in_a_name(name, reader, title):
    assert names.narrator(name)[0] == reader
    assert names.clean(name) == title


@pytest.mark.parametrize("name, title", [
    ("Winter Ferry (audiobook) [MP3 128kbps]", "Winter Ferry"),
    ("Audiobook - Nora Vale - Winter Ferry", "Nora Vale - Winter Ferry"),
    ("Audiobook PL - Winter Ferry", "Winter Ferry"),
    ("Winter Ferry audiobook PL", "Winter Ferry"),
    ("Winter Ferry (Unabridged)", "Winter Ferry"),
    ("Winterfähre (Ungekürzte Lesung)", "Winterfähre"),
    ("Winterfaehre - Hoerbuch", "Winterfaehre"),
    ("Winter_Ferry", "Winter Ferry"),
    # nothing to clean
    ("Winter Ferry (Harbour Tales, Book 1)", "Winter Ferry (Harbour Tales, Book 1)"),
    ("Winter Ferry - Second Crossing", "Winter Ferry - Second Crossing"),
    ("The Integral Trees", "The Integral Trees"),
    ("Audiobook", "Audiobook"),
    ("[Untitled]", "[Untitled]"),
    ("MP3", "MP3"),
])
def test_a_name_as_a_title(name, title):
    assert names.clean(name) == title


def test_the_reader_in_a_comment_tag():
    assert names.narrator_in_comment("Czyta: Jan Kowalski") == "Jan Kowalski"
    assert names.narrator_in_comment("Winter Ferry\nLektor: Ewa Nowak.\n") == "Ewa Nowak"
    assert names.narrator_in_comment("Czyta zespół lektorów") == "zespół lektorów"
    assert names.narrator_in_comment("Full Cast") == "Full Cast"
    for text in ("", None, "Read by the author", "She reads by the window. Then she leaves.",
                 "Narrator Jan meets 3 people. They sail.", "Ripped by nobody"):
        assert names.narrator_in_comment(text) == "", text


@pytest.mark.parametrize("value, person, title", [
    ("Nora Vale", True, True), ("Various Artists", False, True), ("Unknown Artist", False, True),
    ("Nieznany wykonawca", False, True), ("Różni wykonawcy", False, True), ("[PZG]", False, True),
    ("www.example.com", False, False), ("example.pl", False, False), ("me@example.com", False, False),
    ("Ivona Text to Speech", False, True), ("Audiobook", False, False), ("12", False, False), ("", False, False),
    ("Unknown Album (12/3/2009)", True, False), ("CD1", True, False), ("Track 01", True, False),
    ("Chapter 3", True, False), ("Untitled", True, False), ("1984", False, True), ("Bez tytułu", True, False),
    ("J.R. Vale", True, True), ("M.de Vries", True, True), ("Unknown Harbour", True, True), ("Prologue", True, True),
])
def test_tag_values_that_name_somebody_or_something(value, person, title):
    assert names.is_person(value) is person
    assert names.is_title(value) is title


@pytest.mark.parametrize("folder, shelf", [
    ("Audiobooks", True), ("Audiobooki PL", True), ("Moje_audiobooki", True), ("Hörbücher (Deutsch)", True),
    ("Nora Vale", False), ("Nora Vale Audiobooks", False), ("Audio", False), ("Books", False), ("", False),
])
def test_a_folder_that_only_holds_audiobooks(folder, shelf):
    assert names.is_shelf(folder) is shelf


def test_companies_among_the_tags():
    assert all(map(names.is_company, ("Northwind Audio Publishing", "Wydawnictwo Port", "Hafen Verlag", "Harbour Studios")))
    assert not any(map(names.is_company, ("Nora Vale", "Audiard", "Pressman", "Studiow", "")))


def test_a_damaged_tag_costs_no_time():
    started = time.perf_counter()
    for text in ("(" * 50_000, "[mp3 " * 20_000, "- czyta A " * 20_000, "(czyta A " * 20_000, "-" * 50_000,
                 " - " * 20_000, "a" * 100_000, "a." * 50_000):
        names.clean(text), names.is_title(text), names.is_person(text), names.narrator_in_comment(text)
        names.pieces_of_one([text, text + " part 1"])
    assert time.perf_counter() - started < 2


# --- covers ------------------------------------------------------------------------------------------------------

STEMS = ("cover", "folder", "front")


@pytest.mark.parametrize("pictures, cover", [
    ([("back.jpg", 9), ("front.jpg", 3), ("inlay.jpg", 15)], "front.jpg"),
    ([("Winter Ferry - Back.jpg", 9), ("Winter Ferry - Front.jpg", 4), ("Winter Ferry - CD.jpg", 12)],
     "Winter Ferry - Front.jpg"),
    ([("back_cover.jpg", 9), ("front_cover.jpg", 3)], "front_cover.jpg"),
    ([("cover back.jpg", 9), ("cover front.jpg", 3)], "cover front.jpg"),
    ([("okładka tył.jpg", 9), ("okladka przod.jpg", 4)], "okladka przod.jpg"),
    ([("Rückseite.jpg", 9), ("Vorderseite.jpg", 4)], "Vorderseite.jpg"),
    ([("winter_ferry.jpg", 2), ("photo.png", 9)], "winter_ferry.jpg"),
    ([("scan0002.jpg", 9), ("scan0001.jpg", 8)], "scan0001.jpg"),
    ([("cover 2.jpg", 9), ("cover 1.jpg", 3)], "cover 1.jpg"),
    ([("cd1.jpg", 9)], "cd1.jpg"),
])
def test_the_front_cover_of_a_folder(pictures, cover):
    assert min(_files(*pictures), key=lambda i: names.cover_rank(i, STEMS, "Winter Ferry"))[0].name == cover


# --- code pages --------------------------------------------------------------------------------------------------

POLISH = ["Jarosław Głąb", "Rozdział 1 - Świt nad Łodzią", "Legendy żeglarzy", "Winter Ferry"]


@pytest.mark.parametrize("page", ["cp1250", "iso8859-2", "utf-8"])
def test_polish_tags_read_as_latin_1_are_put_right(page):
    broken = [t.encode(page).decode("latin-1") for t in POLISH]
    assert broken[0] != POLISH[0]
    assert code_pages.repair(broken) == POLISH


def test_one_text_is_the_evidence_for_the_others():
    broken = [t.encode("cp1250").decode("latin-1") for t in ("Kępa", "Rozdziały")]
    assert code_pages.repair([broken[0]]) == [broken[0]]  # alone it could be a word of another language
    assert code_pages.repair(broken) == ["Kępa", "Rozdziały"]


def test_russian_tags():
    broken = ["Иван Петров", "Глава 1"]
    assert code_pages.repair([t.encode("cp1251").decode("latin-1") for t in broken]) == broken


@pytest.mark.parametrize("texts", [
    ["Jarosław Głąb", "Rozdział 1"], ["Élise Vernay", "Où vas-tu ?"], ["Åsa Öberg", "Tjörn"], ["Woody®", "word¹", "9 m³"],
    ["¿Qué tal, capitán?"], ["10 £ a day", "£5"], ["Иван Петров"], ["Winterfähre", "Grüße"], ["Mañana"], ["Winter Ferry"],
    ["“Winter” – Ferry…"], ["½ mile", "20°C"], ["東京の港"], [""], ["Rozdział", "Jarosław – Świt"],
])
def test_good_texts_stay(texts):
    assert code_pages.repair(texts) == texts


def test_two_broken_letters_side_by_side():
    assert code_pages.repair(["Z³¹b"]) == ["Złąb"] and code_pages.repair(["£¹ka"]) == ["Łąka"]
    assert code_pages.repair(["10 £¹", "m³¹ 2", "a·°b"]) == ["10 £¹", "m³¹ 2", "a·°b"]


def test_repair_keeps_the_order_and_empty_values():
    assert code_pages.repair([None, "", "Rozdzia³ 1"]) == ["", "", "Rozdział 1"]
