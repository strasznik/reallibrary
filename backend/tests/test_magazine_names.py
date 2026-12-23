"""What the Dump reads out of a magazine's file name (services/magazines.py ``parse``): one table of names, the
expected reading next to each, false positives included. The titles are public periodicals of the shipped list
(``app/data/magazine_titles.json``) or invented ones ("Zz ..."); the topics are made up. A new title or rule gets its
rows here."""

import pytest

from app.services import magazines
from app.services.magazines import Known

BOOK = {"generic": True}  # a PDF or an e-book outside the comic folders
ARCHIVE = {"special_words": False}  # a comic archive (CBZ, CBR) in the Dump
INTAKE = {"generic": True, "bare": True}  # Dump/Magazines
SURE = {"generic": True, "bare": True, "sure": True}  # known to be a magazine (the AI, the user's library)
OWN = {"generic": True, "own": (Known("Zz Moto Weekly", own=True), Known("Zzcycle", own=True))}


def issue(title, number, year=None, month=None, topic=None):
    return title, number, year, month, topic, False


def special(title, topic, year=None, month=None):
    return title, None, year, month, topic, True


NAMES = [
    # --- issues of a known title: the country's edition, months by name, separators
    ("Retro_Gamer_UK_187_2018", BOOK, issue("Retro Gamer", "187", 2018)),
    ("Retro Gamer UK - Issue 187, 2018", BOOK, issue("Retro Gamer", "187", 2018)),
    ("Retro Gamer 187 UK 2018", BOOK, issue("Retro Gamer", "187", 2018)),
    # a number and its year: whatever follows them was added by the one who shared the file
    ("Retro Gamer 187 2018 hybrid magazine", BOOK, issue("Retro Gamer", "187", 2018)),
    ("Retro Gamer 187 (2018) zz scans", ARCHIVE, issue("Retro Gamer", "187", 2018)),
    ("Retro.Gamer.Issue.187.2018-ZZG", BOOK, issue("Retro Gamer", "187", 2018)),
    ("Retro.Gamer.187.2018.RETAIL.ZZG", BOOK, issue("Retro Gamer", "187", 2018)),
    ("Retro Gamer 187 May 2018 zz scans", BOOK, issue("Retro Gamer", "187", 2018, 5)),
    ("Retro Gamer 187 2018 - The Pocket Years", BOOK, issue("Retro Gamer", "187", 2018, None, "The Pocket Years")),
    ("Retro Gamer 50 1980s Games to Remember", BOOK, special("Retro Gamer", "50 1980s Games to Remember", 1980)),
    ("Retro Gamer 12 2018 Annual", BOOK, special("Retro Gamer", "12 2018 Annual", 2018)),
    ("PC Gamer USA - January 2024", BOOK, issue("PC Gamer", "1", 2024, 1)),
    ("PC Gamer US Edition 380", BOOK, issue("PC Gamer", "380")),
    ("CHIP PL 05/2024", BOOK, issue("CHIP", "5", 2024, 5)),
    ("CHIP maj 2024", BOOK, issue("CHIP", "5", 2024, 5)),
    ("CHIP Sierpień 2023", BOOK, issue("CHIP", "8", 2023, 8)),
    ("CHIP lipiec-sierpień 2024", BOOK, issue("CHIP", "7-8", 2024, 7)),
    ("Linux Magazine (May 2024)", BOOK, issue("Linux Magazine", "5", 2024, 5)),
    ("Linux Format 300 - April 2023", BOOK, issue("Linux Format", "300", 2023, 4)),
    ("New Scientist - 16 November 2024", BOOK, issue("New Scientist", "2024-11-16", 2024, 11)),
    ("Retro Gamer - Issue 187 The Pocket Years", BOOK, issue("Retro Gamer", "187", None, None, "The Pocket Years")),
    ("Classic Rock - Winter 2023", BOOK, issue("Classic Rock", None, 2023, None, "Winter")),
    ("CDAction 2024.05", BOOK, issue("CD-Action", "5", 2024, 5)),
    ("cd-action_2023_11", BOOK, issue("CD-Action", "11", 2023, 11)),
    ("wydawca-autoswiat-2017_03", BOOK, issue("Auto Świat", "3", 2017, 3)),
    ("auto_swiat-wydawca-2018_04", BOOK, issue("Auto Świat", "4", 2018, 4)),
    ("chip-wydawca-2018_04", BOOK, issue("CHIP", "4", 2018, 4)),
    ("Auto Swiat 03 2018", BOOK, issue("Auto Świat", "3", 2018)),
    ("Auto Swiat 2018 04", BOOK, issue("Auto Świat", "4", 2018, 4)),
    ("Linux User and Developer 180", BOOK, issue("Linux User & Developer", "180")),
    ("PC World Komputer 12/2010", BOOK, issue("PC World Komputer", "12", 2010, 12)),
    ("Retro Gamer 001", ARCHIVE, issue("Retro Gamer", "1")),
    ("Retro Gamer 2023", BOOK, issue("Retro Gamer", None, 2023)),  # a year is no issue number
    # --- specials of a title every file of which is a magazine
    ("Retro Gamer The Book of Hedgehogs - 7th Edition, 2019", BOOK,
     special("Retro Gamer", "The Book of Hedgehogs", 2019)),
    ("Retro Gamer All You Want To Know About - Pocket Beasts 3rd Edition 2019", BOOK,
     special("Retro Gamer", "All You Want To Know About Pocket Beasts", 2019)),
    ("Retro Gamer The 16-Bit Book [2016]", BOOK, special("Retro Gamer", "The 16-Bit Book", 2016)),
    ("Retro Gamer Presents - The Pocket Gaming Collection - June 2019", BOOK,
     special("Retro Gamer", "The Pocket Gaming Collection", 2019, 6)),
    ("Retro Gamer - The Pocket Gaming Collection - 06 2019", BOOK,
     special("Retro Gamer", "The Pocket Gaming Collection", 2019, 6)),
    ("The Pocket Gaming Collection (Retro Gamer Special)", BOOK, special("Retro Gamer", "The Pocket Gaming Collection")),
    ("Retro Gamer 40 Pixel Heroes to Remember [2023, 5nd edition]", BOOK,
     special("Retro Gamer", "40 Pixel Heroes to Remember", 2023)),
    ("Retro Gamer 2023 Annual", BOOK, special("Retro Gamer", "Annual", 2023)),
    ("Retro Gamer Annual Volume 9", ARCHIVE, special("Retro Gamer", "Annual Volume 9")),
    ("Retro Gamer Best Games of 1989", BOOK, special("Retro Gamer", "Best Games of 1989", 1989)),
    ("Retro Gamer Special", BOOK, special("Retro Gamer", None)),
    ("All About History Book of Castles 3rd Edition", BOOK, special("All About History", "Book of Castles")),
    ("Zz Castles of the North -- All About History, 2, 2025 -- 0123456789abcdef -- Zz Archive", BOOK,
     special("All About History", "Zz Castles of the North", 2025)),
    # --- specials of any known title: only when the name says so
    ("CHIP Extra 1/2024", BOOK, special("CHIP", "Extra 1/2024", 2024)),
    ("CHIP Extra 3.2015 - Nieznany", BOOK, special("CHIP", "Extra 3.2015", 2015)),
    ("chip-extra-2018_04", BOOK, special("CHIP", "Extra-2018.04", 2018)),
    ("CHIP Wydanie Specjalne - Domowe sieci 2024", BOOK, special("CHIP", "Domowe sieci", 2024)),
    ("PCFormat Handheld Bonus", BOOK, special("PC Format", "Handheld Bonus")),
    ("Metal Hammer Presents - The Zz Riffs", BOOK, special("Metal Hammer", "The Zz Riffs")),
    ("Dodatek do CHIP 05/2024", BOOK, special("CHIP", "Dodatek do CHIP 05/2024", 2024, 5)),
    # --- titles of the user's own Magazines library
    ("Zz Moto Weekly 12", OWN, issue("Zz Moto Weekly", "12")),
    ("Zz Moto Weekly Extra", OWN, special("Zz Moto Weekly", "Extra")),
    ("Zz Moto Weekly - How to Buy a Scooter", OWN, special("Zz Moto Weekly", "How to Buy a Scooter")),
    ("Zz Moto Weekly Touring Guide 2022", OWN, special("Zz Moto Weekly", "Touring Guide", 2022)),
    ("Zzcycle 05/2023", OWN, issue("Zzcycle", "5", 2023, 5)),
    ("Zzcycle Repair for Beginners", OWN, None),  # one word: a number, a date or a special word is needed
    ("Riding the Zz Moto Weekly 12", OWN, None),  # only at the start of a name
    ("Zz Moto Weekly by Jan Example", OWN, None),
    ("Zz Moto Weekly Historia pisma", OWN, None),
    ("Zz Moto Weekly v01 (2019) (Digital)", OWN, None),
    # --- known to be a magazine: any known title with words is its special
    ("Bajtek Wspomnienia", SURE, special("Bajtek", "Wspomnienia")),
    ("Zz Unknown Topic 1st Edition", SURE, None),
    ("Zz Gazeta 2023", INTAKE, issue("Zz Gazeta", None, 2023)),
    ("Zz Gazeta 17", INTAKE, issue("Zz Gazeta", "17")),
    # --- no magazines
    ("dodatek do zzkursu nr 1", BOOK, None),
    ("Zz Suplement do podrecznika nr 2", BOOK, None),
    ("Bajtek Wspomnienia", BOOK, None),
    ("Zz Albums of the Decade -- Rolling Stone, 2, 2004 -- 0123456789abcdef -- Zz Archive", BOOK, None),
    ("Rolling Stone Guide to Zz Albums", BOOK, None),
    ("The Metal Hammer's Guide to Zz Forging", BOOK, None),
    ("Rolling Stones - Zz Biografia", BOOK, None),
    ("Zz Hero by Chip Example Special", BOOK, None),
    ("Zz Hero by Chip Example 12", BOOK, None),
    ("Zz Hero by Chip Example 012 (2019) (Digital)", ARCHIVE, None),
    ("Micro Chip 12 Projects", BOOK, None),
    ("The Retro Gamers 12", ARCHIVE, None),
    ("Metal Hammer of Zz (2019)", ARCHIVE, None),
    ("Newsweekly Zz 5", ARCHIVE, None),
    ("CHIP", BOOK, None),
    ("Retro Gamer", BOOK, None),
    ("Zz Hero 1st Edition 2023", BOOK, None),
    ("Zz Python w praktyce. Wydanie II", BOOK, None),
    ("Zz Hero Annual 001 (2019)", ARCHIVE, None),
    ("Zz Notes May 2024", BOOK, None),
]


@pytest.mark.parametrize("name, kw, expected", NAMES, ids=[f"{n}|{len(kw)}" for n, kw, _ in NAMES])
def test_names(name, kw, expected):
    g = magazines.parse(name, **kw)
    if expected is None:
        assert g is None, g
    else:
        assert g is not None, name
        assert (g.title, g.number, g.year, g.month, g.topic, g.special) == expected


def test_the_edition_is_kept_apart_and_written_right():
    def edition(name):
        return magazines.parse(name, generic=True).edition

    assert edition("Retro Gamer The Book of Hedgehogs - 7th Edition, 2019") == "7th Edition"
    assert edition("Retro Gamer 40 Pixel Heroes to Remember [2023, 5nd edition]") == "5th Edition"
    assert edition("Retro Gamer The Book of Hedgehogs Revised Edition") == "Revised Edition"
    assert edition("Retro Gamer The Book of Hedgehogs") is None


def test_the_year_in_the_name_wins_over_the_files_own():
    assert magazines.parse("Retro Gamer The 16-Bit Book [2016]", generic=True, meta_year=2017).year == 2016
    assert magazines.parse("Retro Gamer The 16-Bit Book", generic=True, meta_year=2017).year == 2017


def test_an_overlay_title_is_always_a_magazine(monkeypatch):
    from app.services import data_lists

    name = "Zzpixel The Joystick Years"
    assert magazines.parse(name, generic=True) is None
    monkeypatch.setitem(data_lists._overlays, "extra_magazine_titles", ("Zzpixel",))
    g = magazines.parse(name, generic=True)
    assert (g.title, g.topic, g.special, g.always) == ("Zzpixel", "The Joystick Years", True, True)
    assert magazines.parse("Zzpixel 12", special_words=False).number == "12"
    assert magazines.parse("The Art of Zzpixel Drawing", generic=True) is None


def test_a_library_file_is_read_as_when_it_came_in():
    # ``new_forms`` off (a rescan of a file already in a library): none of the newer readings
    assert magazines.parse("Retro Gamer The 16-Bit Book [2016]", generic=True, new_forms=False) is None


def test_a_special_filed_as_a_series_of_its_own_is_seen():
    titles = magazines.known_titles((Known("Zzcycle", own=True), Known("Zz Moto Weekly", own=True)))

    def found(name):
        hit = magazines.special_of(name, titles)
        return (hit[0].title, hit[1]) if hit else None

    assert found("Zz Moto Weekly Extra") == ("Zz Moto Weekly", "Extra")
    assert found("Zzcycle - How to Buy a Scooter") == ("Zzcycle", "How to Buy a Scooter")
    assert found("PCFormat Handheld Bonus") == ("PC Format", "Handheld Bonus")
    assert found("Zz Moto Weekly") is None and found("Zzcycle Monthly") is None
