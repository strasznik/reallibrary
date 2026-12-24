"""Does a catalogue's record speak of this item (``services/isbn_match.py``)? Invented books, and names it must let pass."""

import time

import pytest

from app.services.isbn_match import AUTHOR, TITLE, VOLUME, other_book, words
from app.services.isbn_pages import volume_numbers


def verdict(names, authors, number, title, credited=(), *, retold=True, **record):
    return other_book(names, authors, number, {"title": title, "authors": list(credited), **record}, retold=retold)


@pytest.mark.parametrize("names, authors, number, title, credited", [
    # another edition's title, subtitle, series in the title, inflected and misread words
    (["Der Nachtwald", "Nachtwald-Saga"], ["Anna Berg"], "2", "Der Nachtwald: Roman", ["Berg, Anna"]),
    (["Moon Rangers 03 - Tide", "Moon Rangers"], [], "3", "Tide (Moon Rangers, book 3)", []),
    (["Moon Rangers Omnibus 1", "Moon Rangers"], [], "1", "Moon Rangers, Volume One", []),
    (["Zeglarze i zegarmistrze", None], [], None, "Żeglarz i zegarmistrz", ["Jan Zorn"]),
    (["Lighthoose keepers", None], ["Dana Quill"], None, "Lighthouse Keepers", ["Quill, D."]),
    # a translation: the original's title, but the author is the same
    (["Szklany ogród", "Szklany ogród"], ["Luc Morel"], None, "Le Jardin de verre", ["Luc Morel"]),
    (["Luc Morel - Szklany ogród", None], [], None, "Le Jardin de verre", ["Luc Morel"]),  # ... in the file's name
    # the item's whole name is in the title: the same, whoever is credited
    (["Bad Tides", "Moon Ranger"], ["Dana Quill"], None, "Moon Ranger: the Saga of Old Harbor", ["Luc Morel"]),
    (["The Glass Garden", None], ["L. M. Rivers"], None, "The glass garden", ["Luc Morel"]),
    (["The Glass Garden: a novel of the sea", None], ["L. M. Rivers"], None, "Glass garden", ["Moonlit Press"]),
    # a collection in other volumes than the item's own number
    (["Moon Rangers Deluxe 2 (vol. 3-4)", "Moon Rangers Deluxe"], [], "2", "Moon Rangers Vol. 3", []),
    (["Moon Rangers Deluxe 2 (vol. 3-4)", "Moon Rangers Deluxe"], [], "2", "Moon Rangers 4", []),
    # a file called by its glued title or by a number, two scripts, one word that is a common one
    (["moonkeeper_9781234567897", "moonkeeper"], [], None, "The Moon Keeper", []),
    (["月の番人 3", "月の番人"], [], "3", "Moon Keeper Vol. 3", []),
    (["月の番人 3", "月の番人"], [], "3", "月の番人 3", []),
    (["The New Book", None], ["Dana Quill"], None, "Night Harbor", ["Luc Morel"]),
    (["1984", None], ["George Orwell"], None, "Nineteen eighty-four", ["George Orwell"]),
    (["Night Harbor", None], ["Dana Quill"], None, None, ["Luc Morel"]),
    (["Night Harbor", None], ["Dana Quill"], None, "", []),
    # a number in the series' own name
    (["Sector 51", "Sector 51"], [], "3", "Sector 51", []),
    (["Tide", "Moon Rangers"], [], "3", "Moon Rangers 3", []),
    (["Tide", "Moon Rangers"], [], "3", "Moon Rangers 2099", []),
])
def test_the_items_own_record(names, authors, number, title, credited):
    assert verdict(names, authors, number, title, credited) is None


@pytest.mark.parametrize("names, authors, number, title, credited, reason", [
    (["Night Harbor", "Night Harbor"], ["Dana Quill"], None, "The Glass Garden", ["Luc Morel"], TITLE),
    (["Night Harbor", "Night Harbor"], [], None, "The Glass Garden", [], TITLE),
    # one common surname part is not the same author
    (["Strażnicy", None], ["Jan Nowak"], None, "Gwiazdy i planety", ["Adam Nowak"], TITLE),
    # a publisher's other title about the same hero
    (["Moon Ranger: Bad Tides", "Moon Ranger: Bad Tides"], ["Dana Quill", "Ivo Brandt"], None,
     "Moon Ranger: the Saga of Old Harbor", ["Luc Morel"], AUTHOR),
    (["Moon Rangers", "Moon Rangers"], [], "3", "Moon Rangers Vol. 1", [], VOLUME),
    (["Księżycowi strażnicy tom 2", "Księżycowi strażnicy"], [], "2", "Księżycowi strażnicy. T. 1, Przypływ", [], VOLUME),
    (["Moon Rangers Book Two", "Moon Rangers"], ["Dana Quill"], None, "Moon Rangers, Volume 1", ["Dana Quill"], VOLUME),
    (["月の番人 3", "月の番人"], [], "3", "月の番人 vol. 1", [], VOLUME),
    (["Moon Rangers: The Complete Files", "Moon Rangers: The Complete Files"], [], "20", "Moon Rangers: The Complete Files 19",
     [], VOLUME),
])
def test_another_books_record(names, authors, number, title, credited, reason):
    assert verdict(names, authors, number, title, credited) == reason


def test_a_shared_author_is_enough_only_where_a_title_may_differ():
    """A comic in English with an English ISBN: publishers advertise the writer's other books on its pages."""
    args = (["Night Harbor", "Night Harbor"], ["Dana Quill"], None, "The Glass Garden", ["Dana Quill"])
    assert verdict(*args) is None and verdict(*args, retold=False) == TITLE
    # the title is the item's: the same whoever is named
    args = (["Night Harbor", "Night Harbor"], ["Dana Quill"], None, "Night Harbor", ["Luc Morel"])
    assert verdict(*args, retold=False) is None


def test_the_title_of_a_part():
    names = ["The Tide", "Moon Rangers"]
    assert verdict(names, [], "2", "Moon Rangers", part="Vol. 2 The Tide") is None
    assert verdict(names, [], "2", "Moon Rangers", part="Vol. 3 The Lamp") == VOLUME
    assert verdict(["Przypływ", None], [], None, "Dzieła wybrane", part="T. 2 Przypływ") is None


def test_an_item_of_the_library():
    from app.models import Comic, Library
    from app.services.isbn_match import against

    def comic(kind, **fields):
        return Comic(library=Library(kind=kind, is_dump=False), **{
            "title": "Night Harbor", "series_name": "Night Harbor", "file_name": "Night Harbor (2021).cbz",
            "creators_json": '{"writer": ["Dana Quill"], "artist": ["Ivo Brandt"]}', "isbn": "9781234567897",
            "language": "en", **fields})

    garden = {"title": "The Glass Garden", "authors": ["Ivo Brandt"]}
    assert against(comic("comic"), garden) == TITLE
    assert against(comic("comic", language="pl"), garden) is None  # a translation's record of the original
    assert against(comic("comic", isbn="9788312345671"), garden) is None
    assert against(comic("book"), garden) is None
    assert against(comic("book"), {"title": "The Glass Garden", "authors": ["Luc Morel"]}) == TITLE
    assert against(comic("book", creators_json="junk", title=None, series_name=None, file_name=None), garden) is None


def test_the_records_series_number():
    same = dict(series="The Moon Rangers series", volume="4")
    assert verdict(["Tide", "Moon Rangers"], [], "3", "Tide", **same) == VOLUME
    assert verdict(["Tide", "Moon Rangers"], [], "4", "Tide", **same) is None
    # a publisher's line counts its own way
    assert verdict(["Tide", "Moon Rangers"], [], "3", "Tide", series="Harbor Library", volume="117") is None
    assert verdict(["Tide", "Moon Rangers"], [], None, "Tide", **same) is None


@pytest.mark.parametrize("text, expected", [
    ("Moon Rangers Vol. 2", {2}), ("Moon Rangers, Book Two", {2}), ("Strażnicy t. II", {2}), ("Tide #3", {3}),
    ("Moon Rangers vol. 3-5", {3, 4, 5}), ("Moon Rangers vols. 1 & 2", {1, 2}), ("Wächter Bd. 7", {7}),
    ("Strażnicy. T. 1, Przypływ", {1}), ("Moon Rangers Vol. 5 (2016)", {5}), ("Gardiens tome 12", {12}),
    ("Moon Rangers 2", set()), ("Volume Mixed", set()), ("Vol. 2021", set()), ("Apollo 13", set()), ("", set()), (None, set()),
    ("The Bookkeeper 4", set()), ("Vol. 9-1", {9}),
])
def test_volume_numbers(text, expected):
    assert volume_numbers(text) == expected


def test_the_words_of_a_name():
    assert words("The Collected Night Harbor, Vol. 2 (2021)") == ["night", "harbor", "2021"]
    assert words("Tom 2") == words(None) == []


def test_long_names_take_no_long_time():
    long = " ".join(f"harbor{i:05d}" for i in range(5000))
    began = time.process_time()
    verdict([long, long, long], [long] * 50, "2", long.replace("harbor", "garden"), [long] * 50, series=long, volume="3")
    assert time.process_time() - began < 3
