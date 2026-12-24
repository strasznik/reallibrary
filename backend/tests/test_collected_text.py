"""``services/collected_text.py``: the "collects" list out of damaged page text, and the best page of a book."""

import io

import pytest
from PIL import Image

from app.services import collected
from app.services.collected_text import (
    ACCEPT,
    CERTAIN,
    IssueRange,
    Reading,
    ranges_in,
    read,
)


def got(text, own=""):
    return [(r.title, r.start, r.end, r.year) for r in read(text, own).ranges]


@pytest.mark.parametrize("text, expected", [
    # the opening word and the title read as one word, the numbers without "#"
    ("COLLECTINGEXAMPLE HEROES OF THE CITY (2019) 1-12 AND EXAMPLE HEROES OF THE CITY ANNUAL (2019) #1\n— BY ANN WRITER",
     [("Example Heroes of the City", "1", "12", 2019), ("Example Heroes of the City Annual", "1", None, 2019)]),
    ("Collecting Example Hero 72-78, written by Ann", [("Example Hero", "72", "78", None)]),
    ("Originally serialised in 2000 Example Progs 984-1028 & The Example Magazine\nvol 3 1-4",
     [("2000 Example", "984", "1028", None), ("The Example Magazine", "1", "4", None)]),
    # "#" read as another character, a zero as a letter, a one as an I
    ("Collecting Example Hero (1998) 41-33, Sidekick (1997) #44 and material",
     [("Example Hero", "1", "33", 1998), ("Sidekick", "44", None, 1997)]),
    ("Collecting Example Hero #112, 4#600-603", [("Example Hero", "112", None, None), ("Example Hero", "600", "603", None)]),
    ("COLLECTING EXAMPLE HERO (2016) £11-15 — BY ANN WRITER", [("Example Hero", "11", "15", 2016)]),
    ("COLLECTING EXAMPLE HERO (e020) 6-10 — BY ANN WRITER", [("Example Hero", "6", "10", 2020)]),
    ("Originally published in single magazine form as EXAMPLE I-6.", [("Example", "1", "6", None)]),
    ("Collecting Example Hero (2016B) #9-10", [("Example Hero", "9", "10", 2016)]),
    ("Collecting Example Team [1981] 4475-486", [("Example Team", "475", "486", 1981)]),
    ("Collects Example Hero (1998) #1/2 and #26-32", [("Example Hero", "0.5", None, 1998), ("Example Hero", "26", "32", 1998)]),
    ("Collecting Example Hero (2019) 1139-42", [("Example Hero", "39", "42", 2019)]),
    ("Collecting Example Hero #141-45", [("Example Hero", "141", "145", None)]),
    # a series numbered downwards
    ("Collecting Example Team-Up #893-889", [("Example Team-Up", "889", "893", None)]),
    ("COLLECTING 1 AM HERO #1-5", [("I Am Hero", "1", "5", None)]),
    ("Originally published in magazine for as EXAMPLE HERO #97-100", [("Example Hero", "97", "100", None)]),
    # "and" inside a title, and between two titles
    ("Collecting Hero and Sidekick #1-5, Hero & Sidekick Annual #1 and Villain #4",
     [("Hero and Sidekick", "1", "5", None), ("Hero & Sidekick Annual", "1", None, None), ("Villain", "4", None, None)]),
    ("Originally published as EXAMPLE: THE FALL and EXAMPLE: THE RISE Issues #1-8", [("Example: The Rise", "1", "8", None)]),
    # an annual of the title before it
    ("Collecting Example Hero 22-26 and Annual #1 — by Ann", [("Example Hero", "22", "26", None),
                                                              ("Example Hero Annual", "1", None, None)]),
    # numbers that belong to a title
    ("COLLECTING X-23 (2018) #1-12", [("X-23", "1", "12", 2018)]),
    ("collects Example 2099 (1992) #1-10", [("Example 2099", "1", "10", 1992)]),
    ("Originally published in single magazine form as 100 EXAMPLES 1-5, HERO 0, HERO ANNUAL 2",
     [("100 Examples", "1", "5", None), ("Hero", "0", None, None), ("Hero Annual", "2", None, None)]),
    # the numbers before the title
    ("Collecting issues #1-6 of Example Hero: Graduation, written by Ann, this volume also contains design material",
     [("Example Hero: Graduation", "1", "6", None)]),
    ("Collects issues #37-43 of Example Bots, Example Bots: War's End #1-4. and Example Bots: Fate by writer Ann",
     [("Example Bots", "37", "43", None), ("Example Bots: War's End", "1", "4", None)]),
    ("collects issues 7-12 of the Some Press comic book series Example Rabbit Volume Three, first published in 1998",
     [("Example Rabbit", "7", "12", None)]),
    ("COLLECTING ALL 16 ISSUES OF EXAMPLE TEAM-UP, PLUS THE HERO SUPER SPECIAL!", [("Example Team-Up", "1", "16", None)]),
    ("collects the complete 7 issue run of EXAMPLE DARE by Ann and Bob", [("Example Dare", "1", "7", None)]),
    # words before the title, abbreviations, a list that goes on after a gap
    ("Collected in this volume: the complete limited series EXAMPLE: BLAZE #1-3", [("Example: Blaze", "1", "3", None)]),
    ("Collecting Dr. Example #1-5, Mr. Sample (2017) #1-12. Dr. Example returns",
     [("Dr. Example", "1", "5", None), ("Mr. Sample", "1", "12", 2017)]),
    ("Collecting Example Hero #1-5, #8, and\n\nVillain (2018) #3",
     [("Example Hero", "1", "5", None), ("Example Hero", "8", None, None), ("Villain", "3", None, 2018)]),
    ("Collecting Example: Director of Everything #15-32", [("Example: Director of Everything", "15", "32", None)]),
    ("zawiera materiały opublikowane pierwotnie w Bohater #26-28 oraz Bohater Annual #1 ze scenariuszami",
     [("Bohater", "26", "28", None), ("Bohater Annual", "1", None, None)]),
])
def test_damaged_lists(text, expected):
    assert got(text) == expected


@pytest.mark.parametrize("text", [
    "collects the entire 8-issue mini-series into one thick volume — that's 40 extra pages",
    "Collected Editions JANE EXAMPLE Senior VP - Sales & Trade Marketing JOHN SAMPLE VP - Business Affairs 8",
    "He was born in 1974 and lived 12-14 years there. Ages 9-12 only. EXAMPLE 1974-1975",
    "This volume contains violence and gore. Issue 5, page 5", "Collecting issues #1-6 of the hit series!", "Collects issues 1-14 of the hit series by Writer and Artist",
    "", None,
])
def test_what_is_no_list(text):
    assert got(text) == []


def test_a_list_that_never_says_collecting():
    text = "It is their biggest year yet.\nEXAMPLE HERO (1998) #85-100 and HERO FAMILY (2005) #1\nVOLUME 6"
    assert got(text, "Example Hero v06") == [("Example Hero", "85", "100", 1998), ("Hero Family", "1", None, 2005)]
    # one range of a title the book does not carry may be anything
    assert got("NEXT MONTH\nVILLAIN 1-4\n", "Example Hero") == []
    # credits name issues too
    assert got("Colorists\nANN PAINTER (#1-3)\nVC's BOB LETTERER #4-6\n", "Example Hero") == []


def test_a_comma_inside_a_title():
    assert got("COLLECTING HERO: BLACK, WHITE & BLOOD (2023) #1-4") == [("Hero: Black, White & Blood", "1", "4", 2023)]
    text = "Collecting Stars, Stripes and Heroes #1-6, Villain #2"
    assert got(text, "Stars, Stripes and Heroes (2019)") == [("Stars, Stripes and Heroes", "1", "6", None),
                                                             ("Villain", "2", None, None)]
    assert "Black, White" in read("COLLECTING HERO: Black, White & Blood #1-4").sentence


def test_the_better_passage_and_its_score():
    page = ("Also available: Villain #1-6 $19.99\n\n"
            "Collecting Example Hero (2011) #1-6 and Annual #1. Copyright 2012")
    best = read(page, "Example Hero v01")
    assert best.ranges[0] == IssueRange("Example Hero", "1", "6", 2011) and best.score >= CERTAIN
    assert ACCEPT <= read("Collecting Villain #1-6", "Example Hero").score < CERTAIN
    assert "Copyright" not in best.sentence


def test_two_columns_read_as_one_are_no_certain_list():
    text = "COLLECTING GRAND a surprising horror film featuring several mutant girls from space, __ HERO (2024) #17-21"
    best = read(text, "Grand Hero v03")
    assert [r.title for r in best.ranges] == ["Hero"] and ACCEPT <= best.score < CERTAIN


@pytest.mark.parametrize("text, expected", [
    # titles that follow each other without a comma, on one line or one a line
    ("Collects Example Prime #1-16 Villain Troopers #1-6", [("Example Prime", "1", "16", None), ("Villain Troopers", "1", "6", None)]),
    ("Collecting Example Hero (2021) #1-5 Hero: Before the Fall (2022) #1 Sidekick (2023) #1-3",
     [("Example Hero", "1", "5", 2021), ("Hero: Before the Fall", "1", None, 2022), ("Sidekick", "1", "3", 2023)]),
    ("Collecting Legacy of Hero #1 Villain and Team Sample #1 Hero Annual #5",
     [("Legacy of Hero", "1", None, None), ("Villain and Team Sample", "1", None, None), ("Hero Annual", "5", None, None)]),
    ("Collects\n\nExample Comics #1\n\nHero #0-11, 13-17, 51\n\nHero Annual #3 a\n\nHero & Friend #15-16 va\n\nVillain #2 | ",
     [("Example Comics", "1", None, None), ("Hero", "0", "11", None), ("Hero", "13", "17", None), ("Hero", "51", None, None),
      ("Hero Annual", "3", None, None), ("Hero & Friend", "15", "16", None), ("Villain", "2", None, None)]),
    ("COLLECTING THE EXAMPLE HERO Nos. 11-19 ANNUAL No. 1",
     [("The Example Hero", "11", "19", None), ("The Example Hero Annual", "1", None, None)]),
    # numbers without a mark in a list of them
    ("Originally published in single magazine form in Example Pride 20221, Hero: City Tales 4-6 & 10, Villain 1025 and Hero 1960",
     [("Example Pride 2022", "1", None, None), ("Hero: City Tales", "4", "6", None), ("Hero: City Tales", "10", None, None),
      ("Villain", "1025", None, None)]),
    ("Originally published in single magazine form in Example: Guidebook |, Example: Crisis \\, Example: Origin 1",
     [("Example: Guidebook", "1", None, None), ("Example: Crisis", "1", None, None), ("Example: Origin", "1", None, None)]),
    ("Collecting Example Hero (1963) #4, #363 and 4415", [("Example Hero", "4", None, 1963), ("Example Hero", "363", None, 1963),
                                                         ("Example Hero", "415", None, 1963)]),
    # a year after "Annual" is no issue
    ("Collecting Example Hero #1-5, Hero & Friend Annual '98, Hero Annual 99", [("Example Hero", "1", "5", None)]),
    # damaged numbers
    ("Originally published as EXAMPLE PALACE issues #-3.", [("Example Palace", "1", "3", None)]),
    ("COLLECTING EXAMPLE TEAM (1991) #62-64 AND #-7", [("Example Team", "62", "64", 1991), ("Example Team", "-1", None, 1991)]),
    ("COLLECTING EXAMPLE TEAM (1991) 341-350 AND 4-1, HERO #2",
     [("Example Team", "341", "350", 1991), ("Example Team", "-1", None, 1991), ("Hero", "2", None, None)]),
    ("Collecting Example Hero (2003) +56 and #62-65", [("Example Hero", "56", None, 2003), ("Example Hero", "62", "65", 2003)]),
    ("collects issues #1] through #4 of the Some Press Comics series Example 2077: Blackout.", [("Example 2077: Blackout", "1", "4", None)]),
    ("collects issues #1—-#9 of the Some Press comic-book series Example Gods: Shadows, and #1-#8 of Example Gods: The Storm.",
     [("Example Gods: Shadows", "1", "9", None), ("Example Gods: The Storm", "1", "8", None)]),
    # the owners named inside a list, a scrap before a title in capitals, the numbers on the next line
    (("Originally published in single magazine form as\ns\n\nEXAMPLE No. 1-3.™ & © 2014 Ann Writer & Bob Painter; VILLAIN No. 1-3.™ & © 2015\n"
      "xy Ann Writer; and HERO No, 1-4. ™ & © 2017 Ann Writer. All rights reserved."),
     [("Example", "1", "3", None), ("Villain", "1", "3", None), ("Hero", "1", "4", None)]),
    ("Originally published in single magazine form as EXAMPLE ACADEMY No.\n\n9-12.™ & © 2024 Owner", [("Example Academy", "9", "12", None)]),
    # numbers in words
    (("This volume collects issues twenty through twenty-two of the Some Press comic book series Example (published by Some Press); issues\n"
      "zero through ten of the Some Press comic book series Example: God and the Devil; and issues forty-nine and fifty of Hero Extra."),
     [("Example", "20", "22", None), ("Example: God and the Devil", "0", "10", None), ("Hero Extra", "49", "50", None)]),
    ("collects issue one hundred fifty-three of Example Presents", [("Example Presents", "153", None, None)]),
    ("collects issues one through four of Example: Black, White, & Red; issues 2 and 3 of Hero",
     [("Example: Black, White, & Red", "1", "4", None), ("Hero", "2", "3", None)]),
    # a blank line before the number, a full stop after the opening words
    ("Originally published in single magazine form in EXAMPLE ORIGINS\n\n36, HERO SPECIAL 1, VILLAIN 1-12",
     [("Example Origins", "36", None, None), ("Hero Special", "1", None, None), ("Villain", "1", "12", None)]),
    ("Originally published in single magazine form in. Example Hero 795-800. Copyright", [("Example Hero", "795", "800", None)]),
    # words that lead to a title
    ("this collection presenting the Some Award-nominated Hero & Friend #1°8.", [("Hero & Friend", "1", "8", None)]),
    ("Collects the complete Hero: House of Example story from Sample Comics #1047-1058.", [("Sample Comics", "1047", "1058", None)]),
    ("Collecting stories that originally debuted in Hero: City Tales #7-18.", [("Hero: City Tales", "7", "18", None)]),
    ("Collects the Some Press Comics series Example: Fading #1-4, the heart-wrenching Hero #96-98 and Tomorrow s Heroes #1",
     [("Example: Fading", "1", "4", None), ("Hero", "96", "98", None), ("Tomorrow's Heroes", "1", None, None)]),
    # damaged years
    ("Collecting Example Hero (20 | 3) #1-13, Hero Annual (201 4) #1, Villain (1961!) #48-50 and Sidekick (196%) #354",
     [("Example Hero", "1", "13", 2013), ("Hero Annual", "1", None, 2014), ("Villain", "48", "50", 1961), ("Sidekick", "354", None, None)]),
    # "Originally published by ... as", a misread opening word, words between it and the title
    ("Originally published by Some Press, Inc. as THE EXAMPLES Issues #39-50.", [("The Examples", "39", "50", None)]),
    ("G@ollecting Example Hero #1-9, written by", [("Example Hero", "1", "9", None)]),
    ("Coflecting Example Hero (2001) #2-7", [("Example Hero", "2", "7", 2001)]),
    ("Protecting Example Hero #1-6", []),
    ("The run is collected across three trade paperbacks! Collecting Example Hero 66-81, Villain #2",
     [("Example Hero", "66", "81", None), ("Villain", "2", None, None)]),
    ("Collecting ae. Example Hero #1-3 and Villain #1-4.", [("Example Hero", "1", "3", None), ("Villain", "1", "4", None)]),
    # a digit apart from its number, and a "#1" that counts no issue
    ("Collecting Example Factor #1 8-26, Hero #1 46-153 and Villain #2 4-6",
     [("Example Factor", "18", "26", None), ("Hero", "146", "153", None), ("Villain", "2", None, None),
      ("Villain", "4", "6", None)]),
    ("the collected edition of the New York Times and #1 Some Shop bestselling series", []),
    ("Collects trade paperback volumes 6-8.", []),
    ("Collecting Example Mice from Mars #1-3", [("Example Mice from Mars", "1", "3", None)]),
    ("Collecting Hero: On Trial #1-3 — by Ann Writer and Bob Painter — plus the classic Villain (1968) #182",
     [("Hero: On Trial", "1", "3", None), ("Villain", "182", None, 1968)]),
    ("Collects Hero: Night #0 and Hero: Example parts 1-5 from Sample Presents #28-32",
     [("Hero: Night", "0", None, None), ("Sample Presents", "28", "32", None)]),
    ("Collects chapters 12-23 of the digital series.", []),
    ("COLLECTED HERO (1963) #109 AND VILLAIN #75. ITS COVER USED A MODIFIED VERSION OF VILLAIN #79'S COVER",
     [("Hero", "109", None, 1963), ("Villain", "75", None, None)]),
])
def test_lists_with_more_than_one_title(text, expected):
    assert got(text) == expected


@pytest.mark.parametrize("text, own, expected", [
    # "and" and a blank line inside the title of the book
    ("Originally published in single magazine form in Example: Rise and Fall 1-3", "Example - Rise and Fall (2021)",
     [("Example: Rise and Fall", "1", "3")]),
    ("Originally published in single magazine form in Example Hero: The Series: Legion\n\nof Cats! 1-6. Copyright",
     "Example Hero: The Series: Legion of Cats!", [("Example Hero: The Series: Legion of Cats!", "1", "6")]),
    # letters misread and words lost
    ("Collecting American Comft #28-34", "American Comet", [("American Comet", "28", "34")]),
    ("Collecting Gothman Underground #1-9", "Hero: Gotham Underground", [("Gotham Underground", "1", "9")]),
    ("Collecting Marve/ Example Kids #1-4", "Marvel Example Kids", [("Marvel Example Kids", "1", "4")]),
    ("Collecting Example-Gir! (1998) #16-32", "Example-Girl", [("Example-Girl", "16", "32")]),
    ("Collecting Legends the Dark Example #11-13", "Hero - Legends of the Dark Example", [("Legends of the Dark Example", "11", "13")]),
    ("Collecting W.E.B. of Example (2021) #1-5", "W.E.B. of Example", [("W.E.B. of Example", "1", "5")]),
    ("of the American dream. Collects 7\n\nCountry - The Glass House #1-6 and The", "Example Tales - A Far Country - The Glass House",
     [("Example Tales: A Far Country: The Glass House", "1", "6")]),
    ("this collection includes stories from\n\nape p Pionped Laughing #1-6.", "The Example Who Kept Laughing",
     [("The Example Who Kept Laughing", "1", "6")]),
    ("Originally published in single magazine form as EXAMPLE:\n\nHM HOUSE FALLING No. 1:3. All rights", "Example - House Falling",
     [("Example: House Falling", "1", "3")]),
    ("Collecting artists, Somebody in Example/Hero: Bad Sanity 1-8", "Example - Hero - Bad Sanity", [("Example/Hero: Bad Sanity", "1", "8")]),
    # ... but another title stays another title
    ("Collecting Example Men #1-4", "Example Man", [("Example Men", "1", "4")]),
    ("Collecting Hero Girls #1-4", "Hero Girl", [("Hero Girls", "1", "4")]),
    ("Collecting Catwatch: Haunted #1-4", "Batwatch - Haunted", [("Catwatch: Haunted", "1", "4")]),
    ("Collecting Spider-Example #1-4", "Ultimate Spider-Example", [("Spider-Example", "1", "4")]),
    ("Collecting The Glass House #1-6", "Example Tales - The Glass House", [("The Glass House", "1", "6")]),
    ("Collecting Phases of Example #1-4", "Phases Of The Example", [("Phases of Example", "1", "4")]),
])
def test_the_books_name_mends_a_title(text, own, expected):
    assert [(r.title, r.start, r.end) for r in read(text, own).ranges] == expected


@pytest.mark.parametrize("text, own, title", [
    ("Collects issues 13-26 of Ann Writer and Bob Painter's award-winning SAMPLE series", "Example Hero - Book 02 (2010)", "Example Hero"),
    ("HERO: EXAMPLE\nUNLIMITED (collecting issues #26-38).", "Example Hero v04 - Unlimited", "Example Hero"),
    ("COLLECTS #1-37, SIDEKICK KILLS EVERYBODY, SIDEKICK: ZONE #1-6", "Example Hero by Ann Writer Omnibus", "Example Hero"),
])
def test_a_list_without_a_title_is_of_the_books_own(text, own, title):
    first = read(text, own).ranges[0]
    assert (first.title, first.guessed) == (title, True)
    assert got(text) == [] or not got(text)[0][0].startswith("Example")  # without a name there is none to give


def test_all_issues_of_the_books_own_series():
    ranges = read("collects the original four-issue Prestige series and includes a new afterword", "Hero - The Night (2026)").ranges
    assert [(r.title, r.start, r.end, r.guessed) for r in ranges] == [("Hero: The Night", "1", "4", True)]


def test_the_books_own_words_before_a_library_record():
    text = ("This volume collects issues #20-22 of Example Tales.\n\nLCCN 2020 | Description: Second edition. | Series: Example ; 1 | "
            "This volume collects issues #1-4 of Example Tales: Red; issues #1-4 of Example Tales: Blue.")
    assert [(r.title, r.start) for r in read(text, "Example Tales v03").ranges] == [("Example Tales", "20")]


def test_of_two_readings_as_good_the_longer_one():
    one, two = IssueRange("Example", "4"), IssueRange("Example", "1", "4")
    assert Reading([two, one], None, 4.5).rank > Reading([one], None, 4.5).rank > Reading([two, one], None, 4.0).rank


def test_a_series_named_beside_its_numbers():
    assert [r.title for r in read("Collects Example Saga II, issues #1-#6, featuring art", "Example Saga").ranges] == ["Example Saga II"]
    assert [r.title for r in read("collects issues 1-4 of the Some Press series, The Example.", "The Example").ranges] == ["The Example"]


def test_a_list_guessed_from_the_name_is_not_certain():
    assert ACCEPT <= read("collecting issues #26-38", "Example Hero").score < CERTAIN


def test_the_book_of_another_title_with_a_word_in_common():
    page = ("DISCOVER MORE\nCollects Example: The Waters #1-#4\nISBN 978-0-00-000001-9 | $24.99 US\n\n"
            "Collects Example: Blood #1\nISBN 978-0-00-000002-6 | $24.99 US\n\nISBN 978-0-00-000003-3 | $24.99 US")
    own = "Example - House Falling"
    assert read(page, own).ranges == []  # a page of other books
    alone = read("Collects Example: The Waters #1-#4", own)
    assert ACCEPT <= alone.score < CERTAIN < read("Collects Example: House Falling #1-4", own).score


def test_a_typed_list_may_use_any_word():
    assert ranges_in("Cover Stories #1-3") == []
    assert [r.title for r in ranges_in("Cover Stories #1-3", typed=True)] == ["Cover Stories"]


# ------------------------------------------------------------------------------------------ the pages of a book


class _Book:
    solid = False

    def __init__(self, *_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def read(self, name):
        page = Image.new("RGB", (60, 90), "white")
        page.info["name"] = name
        out = io.BytesIO()
        page.save(out, "PNG")
        return name.encode() + b"|" + out.getvalue()


@pytest.fixture
def book(monkeypatch):
    """``find_in_file`` over pages given as {page: text}, and {page: text} of the second, closer look."""
    state = {"pages": {}, "close": {}, "looked": [], "closely": []}

    def ocr(data, _langs):
        n = int(data.split(b"|", 1)[0].decode())
        state["looked"].append(n)
        return state["pages"].get(n, "")

    def closely(data, langs, own, seen):
        n = int(data.split(b"|", 1)[0].decode())
        state["closely"].append(n)
        return read(state["close"].get(n, ""), own)

    monkeypatch.setattr(collected, "open_container", _Book)
    monkeypatch.setattr(collected, "tesseract_available", lambda: True)
    monkeypatch.setattr(collected, "_ocr_image", ocr)
    monkeypatch.setattr(collected, "_read_closely", closely)

    def find(own="Example Hero v01", pages=30):
        return collected.find_in_file("x.cbz", [str(i) for i in range(pages)], pages, "eng", True, None, own)

    state["find"] = find
    return state


def test_the_best_page_wins_not_the_first(book):
    book["pages"] = {2: "Reprinting Other Hero #1", 29: "COLLECTING EXAMPLE HERO (2011) #1-6"}
    ranges, _sentence, source = book["find"]()
    assert [(r.title, r.year) for r in ranges] == [("Example Hero", 2011)] and source == "ocr"
    assert book["closely"] == []


def test_a_certain_list_ends_the_search(book):
    book["pages"] = {1: "Collecting Example Hero (2011) #1-6"}
    assert book["find"]()[0] and book["looked"] == [1]


def test_a_closer_look_at_pages_of_print_only_when_no_page_has_a_list(book):
    printed = "their biggest adventure begins here when everything they believed about themselves turns upside down again"
    book["pages"] = {1: printed, 2: "BOOM", 29: printed}
    book["close"] = {29: "COLLECTING EXAMPLE HERO #1-6"}
    assert [r.title for r in book["find"]()[0]] == ["Example Hero"]
    assert book["closely"] == [29]  # the back cover first, never the page that is a drawing
    book["closely"].clear()
    book["close"] = {}
    assert book["find"]() == ([], None, None) and book["closely"] == [29, 1]


def test_the_parts_of_a_page_cover_it_and_come_in_two_tones():
    page = Image.new("RGB", (200, 300), (200, 30, 30))
    parts = list(collected._tiles(page))
    assert len(parts) == 12 and all(p.mode == "L" for p in parts)
    assert parts[0].width > 200  # a half of the page, enlarged
    corner = Image.new("RGB", (200, 300), (20, 20, 20))
    corner.paste((240, 240, 240), (120, 0, 200, 40))  # light print on a dark page
    light_first = [p.resize((1, 1)).getpixel((0, 0)) for p in collected._tiles(corner)]
    assert min(light_first[:6]) > max(light_first[6:])  # every part turned to dark on light, then every part as it is


def test_the_publishers_catalogue_is_no_list():
    page = ("THE LIBRARY OF THE WORLD'S GREATEST EXAMPLES\n\nTHE EXAMPLE TEAM VOLS. 1-22\nEXAMPLE HERO VOLS. 1-19\nVILLAIN VOL. 1\n"
            "SIDEKICK VOLS. 1-4\nTHE EXAMPLE FAMILY VOLS. 1-26\n")
    own = "Example Hero Library\nExample Hero Library v17 (2023)"
    assert read(page, own).ranges == []
    assert [(r.title, r.start, r.end) for r in read("EXAMPLE HERO Nos. 182-191", own).ranges] == [("Example Hero", "182", "191")]
    # books of the series itself, numbered as its volumes
    assert [(r.start, r.end) for r in read("Collects Example: Planet One Volumes 1-3", "Example - Planet One").ranges] == [("1", "3")]


def test_the_list_of_the_book_outweighs_its_credits():
    own = "All-New Hero - The Four Friends"
    credits = "COLOR ARTISTS:\nAnn Painter (#1-10) and\nBob Painter (#11-12)\n\nALL-NEW HERO #13-14, #16 & #18\nWRITER:\nCid Writer\n"
    cover = "ALL-NEW HERO #1-18 & ANNUAL #1"
    assert read(cover, own).rank > read(credits, own).rank
    assert read("WRITERS:\n\nAnn Hand (#76-81)\nBob Hand (#66-75)", own).ranges == []
    # without another list the issues named beside the people are better than none
    named = read("WRITERS:\n\nAnn Hand (All-New Hero #622-636)\nBob Hand (All-New Hero #626.1)", own)
    assert [(r.title, r.start) for r in named.ranges] == [("All-New Hero", "622"), ("All-New Hero", "626.1")]


def test_a_series_named_only_in_the_file_name():
    own = "Journey Into Example\nJourney Into Example v06 - The End (with Mighty Hero) (2014)"
    assert read("MIGHTY HERO #18-21\nWRITER ANN WRITER", own).score >= ACCEPT


@pytest.mark.parametrize("own, title", [
    ("Example Origins Collection\nExample Origins Collection v10", "Example"),
    ("Example Hero By Ann Writer - The Complete Collection", "Example Hero"),
    ("Example & Hero - Bound By Blood", "Example & Hero: Bound By Blood"),
])
def test_the_run_a_list_without_a_title_is_of(own, title):
    assert [r.title for r in read("COLLECTING ISSUES 57-62", own).ranges] == [title]


def test_versus_is_no_scrap():
    ranges = read("Collecting Example: Hero vs. Villain #1-3", "Example: Hero/Villain").ranges
    assert [r.title for r in ranges] == ["Example: Hero vs. Villain"]
