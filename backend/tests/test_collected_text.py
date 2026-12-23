"""``services/collected_text.py``: the "collects" list out of damaged page text, and the best page of a book."""

import io

import pytest
from PIL import Image

from app.services import collected
from app.services.collected_text import ACCEPT, CERTAIN, IssueRange, ranges_in, read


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
