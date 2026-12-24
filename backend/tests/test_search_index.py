"""How a search text finds items (services/search_index.py). Table tests over a small made-up shelf; the few real
names are well-known ones used as examples of a spelling. No database, no files."""

import gc
import random
import tracemalloc

import pytest

from app.services.search_index import Hits, Item, Query, WordIndex, among, slips, tokens

COMICS, BOOKS, MANGA = 1, 2, 3


def _run(first_id, series_id, name, start, numbers, library=COMICS, **more):
    return [Item(id=first_id + i, library_id=library, series_id=series_id, series=(name,), numbers=(float(n),),
                 year=start + i, start=start, number=float(n), **more)
            for i, n in enumerate(numbers)]


SHELF = [
    *_run(100, 10, "Quillfeather", 1980, [1, 2, 3], people=("Anna Kowalska", "Łukasz Żuraw")),
    *_run(110, 11, "Quillfeather", 2011, [1, 2]),
    *_run(120, 12, "Quillfeather: Ember", 2005, [1]),
    *_run(130, 13, "The Quillfeather Affair", 1999, [1, 2]),
    *_run(140, 14, "Star-Warden", 2001, [1, 2]),
    *_run(150, 15, "Lanternman & Fox", 1990, [1], people=("O'Hara, Joe",)),
    *_run(160, 16, "Nightjar 2099", 1993, [1, 2]),
    *_run(170, 17, "Death", 1992, [1]),
    *_run(180, 18, "Deathwing", 1994, [1]),
    Item(id=200, library_id=BOOKS, title="Ender's Harbour", people=("J. R. R. Falkner",), year=1985),
    Item(id=201, library_id=BOOKS, series_id=20, series=("Kroniki wypraw różanych",), title="Wyprawa Różana",
         numbers=(1.0,), people=("Zofia Nałęcz",), year=2003, start=2003),
    Item(id=202, library_id=BOOKS, title="Game Console 2.0", people=("Sam Smith",), other=("Printing House",), year=2014),
    Item(id=203, library_id=BOOKS, title="Pilot 1,000,000", year=1998),
    Item(id=204, library_id=BOOKS, title="The Pragmatic Gardener", people=("Joe Bloggs", "Andy Hunter"), year=1999,
         other=("Gardener Press", "gardener-9781234567897-retail.epub")),
    Item(id=205, library_id=BOOKS, title="Преступные ветры", people=("Фёдор Северный",), year=1970),
    *_run(300, 30, "星の図書館", 2010, [1, 2], library=MANGA),
]


@pytest.fixture(scope="module")
def shelf():
    index = WordIndex()
    for item in SHELF:
        index.put(item)
    return index


@pytest.mark.parametrize("text, words", [
    ("Ender's Game, vol. 02", ("ender", "game", "vol", "2")),
    ("O’Hara", ("ohara",)),
    ("1,000,000", ("1000000",)),
    ("3,5 and 2.50 and 007", ("3.5", "and", "2.5", "and", "7")),
    ("Żółw_łódź", ("zolw", "lodz")),
    ("100% (???)", ("100",)),
])
def test_the_words_of_a_text(text, words):
    assert tokens(text) == words


@pytest.mark.parametrize("text, words", [
    ("the Quillfeather and Fox", ("quillfeather", "fox")),
    ("Quillfeather vol. 5", ("quillfeather", "5")),
    ("Quillfeather tom 5", ("quillfeather", "5")),
    ("Quillfeather #005", ("quillfeather", "5")),
    ("volume control", ("volume", "control")),  # introduces no number
    ("part of the", ("part", "of", "the")),  # the last word may go on
    ("the", ("the",)),
    ("fox fox fox", ("fox",)),
    ("", ()), (None, ()), ("?!", ()),
])
def test_the_words_that_are_looked_for(text, words):
    assert Query.of(text).words == words


def test_a_long_text_is_cut():
    assert len(Query.of(" ".join(f"w{chr(97 + i)}" for i in range(26))).words) == 12
    assert len(Query.of("x" * 5000).words[0]) == 200


@pytest.mark.parametrize("text, first", [
    # any order, any field
    ("quillfeather kowalska", 100), ("kowalska quillfeather 2", 101), ("zuraw 1982", 102),
    # numbers: the item's, its year, the start of its run, however they are introduced
    ("quillfeather 2", 101), ("quillfeather #2", 101), ("quillfeather tom 3", 102), ("quillfeather vol. 03", 102),
    ("quillfeather 2011", 110), ("quillfeather 2011 2", 111), ("quillfeather (2011) #2", 111),
    ("nightjar 2099", 160), ("nightjar 2099 2", 161),
    # words written together or apart
    ("starwarden", 140), ("star warden", 140), ("star-warden 2", 141), ("lantern man", 150),
    # a possessive, an apostrophe, initials
    ("enders harbour", 200), ("ender harbour", 200), ("ender's harbour", 200), ("ohara", 150), ("o'hara", 150),
    ("jrr falkner", 200), ("j r r falkner", 200), ("j.r.r. falkner", 200),
    # little words
    ("lanternman and fox", 150), ("the lanternman", 150), ("pragmatic gardener by bloggs", 204), ("gardener by", 204),
    # another form, other letters
    ("wyprawy różane", 201), ("WYPRAWA ROZANA", 201), ("nalecz", 201),
    # the beginning and a part of a word, a word still being typed
    ("quillf", 100), ("feather", 100), ("quillfeather e", 120), ("gard", 204),
    # numbers with a comma or a point
    ("console 2.0", 202), ("console 2 0", 202), ("pilot 1000000", 203), ("pilot 1 000 000", 203),
    # publisher, file name
    ("gardener 9781234567897", 204), ("printing house", 202),
    # other scripts
    ("преступный ветер", None), ("преступные", 205), ("федор", 205), ("星の", 300), ("図書館 2", 301), ("書", 300),
])
def test_what_a_text_finds_first(shelf, text, first):
    hits = shelf.search(text)
    assert (hits.items[0] if hits.items else None) == first
    assert not hits.similar


@pytest.mark.parametrize("text", [
    "quillfeather bloggs",  # every word must be there
    "quillfeather 77",
    "batmobile", "writer", "retial", "%", "_", "\\", "'", '"',
    "falkner 9781234567897",
])
def test_what_a_text_does_not_find(shelf, text):
    assert shelf.search(text) == Hits()


def test_order_the_name_itself_then_its_beginning_then_the_rest(shelf):
    hits = shelf.search("quillfeather")
    assert hits.series == (10, 11, 13, 12)  # the older run first, then the longer names by age
    assert hits.items == (100, 101, 102, 110, 111, 130, 131, 120)
    assert shelf.search("the quillfeather affair").series == (13,)
    assert shelf.search("death").series == (17, 18)
    # the name with the number stands before the name alone, and before another name with that number
    assert shelf.search("quillfeather 1").items[:2] == (100, 110)


def test_a_series_is_named_only_by_its_own_name(shelf):
    hits = shelf.search("kowalska")
    assert hits.series == (10,) and hits.named == frozenset()  # by a person of its items
    assert shelf.search("quillfeather").named == {10, 11, 12, 13}
    assert shelf.search("wyprawa rozana").series == (20,)  # by the title of one of its books


def test_a_publisher_or_a_file_name_is_no_reason_to_show_a_series():
    index = WordIndex()
    index.put(Item(id=1, library_id=1, series_id=5, series=("Emberfall",), other=("Lantern Press", "zz-scan.cbz")))
    hits = index.search("lantern press")
    assert hits.items == (1,) and hits.series == ()


def test_only_the_asked_libraries(shelf):
    assert shelf.search("gardener", {COMICS}) == Hits()
    assert shelf.search("gardener", {BOOKS}).items == (204,)
    assert shelf.search("gardener", set()) == Hits()


@pytest.mark.parametrize("text, first", [
    ("quilfeather", 100), ("quillfaether", 100), ("quilfeather 2", 101), ("nihgtjar", 160), ("hunetr", 204),
    ("star wraden", 140),
])
def test_a_slip_of_the_keys_gives_similar_items_and_says_so(shelf, text, first):
    assert shelf.search(text) == Hits()  # not asked for: nothing
    hits = shelf.search(text, similar=True)
    assert hits.similar and hits.items[0] == first


@pytest.mark.parametrize("text", ["deth", "foxe", "quillfeather"])
def test_nothing_similar_is_added_to_what_matches(shelf, text):
    exact = shelf.search(text)
    if exact.items:
        assert shelf.search(text, similar=True) == exact and not exact.similar


@pytest.mark.parametrize("text", ["zzzzzz", "kot", "fix", "qqilfeathre"])
def test_no_similar_item_for_a_short_or_a_very_different_word(shelf, text):
    assert shelf.search(text, similar=True) == Hits()


def test_a_slip_in_a_short_word_is_let_go_next_to_two_longer_ones(shelf):
    hits = shelf.search("teh lanternman hara fxo", similar=True)  # "the lanternman ... fox"
    assert hits.similar and hits.items == (150,)
    assert shelf.search("lanternman fxo", similar=True) == Hits()  # one word alone says too little


def test_similar_without_the_number_when_no_item_has_it(shelf):
    hits = shelf.search("quilfeather 88", similar=True)
    assert hits.similar and set(hits.series) >= {10, 11}


@pytest.mark.parametrize("a, b, most, same", [
    ("abcd", "abcd", 0, True), ("abcd", "abc", 1, True), ("abcd", "abxd", 1, True), ("abcd", "abdc", 1, True),
    ("abcd", "xbcy", 1, False), ("abcd", "xbcy", 2, True), ("abcd", "a", 2, False), ("abcdefgh", "badcefgh", 2, True),
])
def test_slips(a, b, most, same):
    assert slips(a, b, most) is same and slips(b, a, most) is same


def test_an_item_is_changed_and_taken_away():
    index = WordIndex()
    index.put(Item(id=1, library_id=1, title="Emberfall", numbers=(3.0,), year=2001))
    index.put(Item(id=2, library_id=1, title="Emberfall Two"))
    assert index.search("emberfall").items == (1, 2)
    index.put(Item(id=1, library_id=1, title="Moonrise", numbers=(4.0,)))
    assert index.search("emberfall").items == (2,) and index.search("moonrise 4").items == (1,)
    assert index.search("moonrise 3").items == index.search("moonrise 2001").items == ()
    index.drop(2)
    index.drop(2)  # gone already
    assert index.search("emberfall") == Hits() and len(index) == 1
    index.drop(1)
    assert not index._words and not index._together and not index._numbers  # nothing is left behind


QUESTIONS = ["quillfeather", "quillfeather 2", "ember", "starwarden", "falkner", "wyprawy rozane", "2", "1993", "a", "death",
             "gardener press", "図書", "quilfeather", "zuraw", "ender"]


def _answers(index):
    return {q: index.search(q, similar=True) for q in QUESTIONS}


def test_items_that_come_and_go_leave_the_same_index():
    """Items put, changed and dropped in any order, with searches between: the answers of an index made at once."""
    draw = random.Random(4)
    index, here = WordIndex(), {}
    for n in range(300):
        item = draw.choice(SHELF)
        if item.id in here and draw.random() < 0.5:
            index.drop(item.id)
            del here[item.id]
        else:
            here[item.id] = item._replace(title=draw.choice([item.title, "Ember of Death", "Quillfeather"]), stamp=n)
            index.put(here[item.id])
        if n % 20 == 0:
            made = WordIndex()
            for other in here.values():
                made.put(other)
            assert _answers(index) == _answers(made)
            tidy = index.tidied()
            assert _answers(tidy) == _answers(made)
            assert (tidy._words.keys(), tidy._names.keys()) == (made._words.keys(), made._names.keys())
            assert {i: tidy.stamp(i) for i in tidy} == {i: item.stamp for i, item in here.items()}


def test_what_changed_items_leave_behind_is_tidied_away():
    index = WordIndex()
    for n in range(1500):
        index.put(Item(id=n % 40, library_id=1, title=f"Emberfall {n}"))
    assert index.worn and len(index) == 40
    index = index.tidied()
    assert not index.worn and len(index._words) == 41 and index.search("emberfall 1470").items == (30,)
    assert index.search("emberfall 3").items == ()


def test_an_item_costs_about_a_kilobyte():
    """A small machine keeps a hundred thousand of them. Rows as a scan makes them: a series, a title, two people."""
    draw = random.Random(9)
    syllables = [a + b for a in "bdfgklmnprstvz" for b in ("a", "e", "i", "o", "u", "ar", "en", "is")]
    words = ["".join(draw.choices(syllables, k=3)) for _ in range(3000)]
    names = [" ".join(draw.choices(words, k=2)).title() for _ in range(1500)]
    rows = []
    for n in range(4000):
        name = draw.choice(names)
        rows.append((n + 1, name, " ".join(draw.choices(words, k=3)), tuple(draw.choices(names, k=2)), draw.randint(1, 60)))
    WordIndex().put(Item(id=1, library_id=1, title="warm"))
    gc.collect()
    tracemalloc.start()
    index = WordIndex()
    for n, name, title, people, number in rows:
        index.put(Item(id=n, library_id=1, series_id=n % 1500, series=(name,), title=title, people=people,
                       other=("Lantern Press", f"{name} {number:03d} ({title}).cbz"), numbers=(float(number),),
                       number=float(number), year=2001, start=1999))
    index.search(names[0])
    index.search("qzxw", similar=True)  # what is only made for slips of the keys
    size = tracemalloc.get_traced_memory()[0] / len(rows)
    tracemalloc.stop()
    assert size < 1500, size


def test_a_short_list_is_searched_the_same_way():
    rows = [Item(id=1, library_id=0, title="Bridges of the North", people=("Eve Rowan",), other=("example.org",)),
            Item(id=2, library_id=0, title="A bridge too low", other=("example.com",))]
    assert among(rows, "rowan bridge").items == (1,)
    assert set(among(rows, "bridge").items) == {1, 2}
    assert among(rows, "brigde", similar=True).similar
    assert among([], "bridge") == Hits()
