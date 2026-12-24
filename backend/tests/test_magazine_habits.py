"""Magazine names in other people's habits (services/magazine_facts.py, services/magazines.py): the table
``fixtures/magazine_names.txt`` (name | title | number | year | month; a section per habit) and the folders a user's own
collection comes in. All titles are invented. A habit that is read wrong gets its rows here; what a name cannot say is
left out on purpose: "Studio 54 March 2024" (is 54 the number?), months in Roman numerals ("III 2024" ends a title as
often as it dates an issue)."""

import time
from pathlib import Path

import pytest

from app.models import KIND_MAGAZINE, Library
from app.services import magazines
from app.services.magazines import Known

SECTIONS: dict[str, list[tuple]] = {}
for line in (Path(__file__).parent / "fixtures" / "magazine_names.txt").read_text(encoding="utf-8").splitlines():
    if line.startswith("[") and "|" not in line:
        rows = SECTIONS.setdefault(line.strip("[]"), [])
    else:
        name, title, number, year, month = (v.strip() for v in line.split("|"))
        rows.append((name, title, number or None, int(year) if year else None, int(month) if month else None))


def read(guess):
    return guess and (guess.title, guess.number, guess.year, guess.month)


@pytest.mark.parametrize("section", SECTIONS)
def test_in_the_intake_folder(section):
    wrong = {row[0]: found for row in SECTIONS[section]
             if (found := read(magazines.parse(row[0], generic=True, bare=True))) != row[1:]}
    assert not wrong


def test_a_title_of_the_users_library_is_read_the_same_way_anywhere():
    """One reader for every title: known or not, the number and the date come out the same."""
    own = tuple(Known(t, own=True) for t in ("Example World", "Example Weekly", "Example Welt", "Przykładowy Świat"))
    wrong, seen = {}, 0
    for name, title, *facts in (row for rows in SECTIONS.values() for row in rows):
        if title in {k.title for k in own} and "Example World" not in name[4:]:
            seen += 1
            found = read(magazines.parse(name, generic=True, own=own))
            if found is None or (found[0], *found[1:]) != (title, *facts):
                wrong[name] = found
    assert seen > 200 and not wrong


SPECIALS = [  # (name, the title a card offers, the topic)
    ("Example World Special Edition - Trains 2024", "Example World", "Trains"),
    ("Example World Sonderheft 2024", "Example World", "Sonderheft"),
    ("Example World Wydanie Specjalne 1/2024", "Example World", "Wydanie Specjalne 1/2024"),
    ("Example World Extra 2024", "Example World", "Extra"),
]


@pytest.mark.parametrize("name, title, topic", SPECIALS)
def test_a_special_of_an_unknown_title_is_only_offered(name, title, topic):
    guess = magazines.parse(name, generic=True, bare=True)
    assert guess is not None and not guess.special and guess.parent == (title, topic)
    known = magazines.parse(name, generic=True, bare=True, own=(Known(title, own=True),))
    assert (known.title, known.topic, known.special, known.number) == (title, topic, True, None)


@pytest.mark.parametrize("name", ["Railways Special Interest - June 2019", "Extra Trains 45", "The Annual Railway Review 2019",
                                  "Example World - March 2024"])
def test_a_title_with_a_specials_word_in_it_is_no_special(name):
    assert magazines.parse(name, generic=True, bare=True).parent is None


# --- folders of a library read where it stands: (path, title, number, year, month)
EXAMPLE, GARDEN = "Example World", "Garden Railways Today"
OWN_TREES = [
    ("Example World/Example World - March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World/2024/03 - March.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World/2024/March.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World/2024/March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World/2024/03.pdf", EXAMPLE, "3", 2024, None),
    ("Example World/2024/2024-03.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World/March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World/Issue 512.pdf", EXAMPLE, "512", None, None),
    ("Example World/512.pdf", EXAMPLE, "512", None, None),
    ("Example World/512 - March 2024.pdf", EXAMPLE, "512", 2024, 3),
    ("Example World/2024/EW_512.pdf", EXAMPLE, "512", 2024, None),
    ("Example World/2024/ew-2024-03.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World (UK)/Example World UK 512.pdf", "Example World (UK)", "512", None, None),
    ("Example World 2024/Example World 03 2024.pdf", EXAMPLE, "3", 2024, None),
    ("Example World [2020-2024]/2024/Example World 03.pdf", EXAMPLE, "3", 2024, None),
    ("Example World/Volume 12/No 3.pdf", EXAMPLE, "3", None, None),
    ("Example World/2024/20240316.pdf", EXAMPLE, "2024-03-16", 2024, 3),
    ("Computers/Example World/2024/Example World - March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("E/Example World/Example World 512 (2024).pdf", EXAMPLE, "512", 2024, None),
    ("2024/Example World - March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("2024/Example World/Example World - March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("2024/03/Example World - March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("2024-03/Example World.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World 512 (2024).pdf", EXAMPLE, "512", 2024, None),
    ("Example World - March 2024/Example World - March 2024.pdf", EXAMPLE, "3", 2024, 3),
    ("Example World 512/Example World 512.pdf", EXAMPLE, "512", None, None),
    ("Garden Railways Today/2019/06 June 2019.pdf", GARDEN, "6", 2019, 6),
    ("Garden Railways Today/2019-2020/Garden Railways Today - June 2019.pdf", GARDEN, "6", 2019, 6),
    ("Garden Railways Today/2019/GRT June 2019.pdf", GARDEN, "6", 2019, 6),
    ("Garden Railways Today/2019/2019-06 Garden Railways Today.pdf", GARDEN, "6", 2019, 6),
    ("Garden Railways Today/Issues/045.pdf", GARDEN, "45", None, None),
    ("Garden Railways Today/2019/Winter 2019.pdf", GARDEN, None, 2019, None),
    ("Garden Railways Today/2019/lipiec.pdf", GARDEN, "7", 2019, 7),
    ("Hobby/Trains/Garden Railways Today/Garden Railways Today 045.pdf", GARDEN, "45", None, None),
    ("Garden Railways Today/Garden Railways Today 2019/Garden Railways Today 2019-06.pdf", GARDEN, "6", 2019, 6),
    ("Garden Railways Today/1987/Garden Railways Today 1987-06.pdf", GARDEN, "6", 1987, 6),
    ("Studio 54/2019/Studio 54 06.pdf", "Studio 54", "6", 2019, None),
    ("3D Example/2019/3D Example 45.pdf", "3D Example", "45", 2019, None),
]


@pytest.mark.parametrize("path, title, number, year, month", OWN_TREES, ids=[row[0] for row in OWN_TREES])
def test_a_users_own_folders(path, title, number, year, month):
    library = Library(name="Zz", path="/zz", kind=KIND_MAGAZINE, is_dump=False, mode="in_place")
    assert read(magazines._layout_guess(library, Path("/zz", path))) == (title, number, year, month)


@pytest.mark.parametrize("path, topic, year", [
    ("Example World/Special/Example World Special - Trains.pdf", "Trains", None),
    ("Example World/Specials 2023/Example World - Trains.pdf", "Trains", 2023),
    ("Example World/Sonderhefte/Example World - Trains (2022).pdf", "Trains", 2022),
    ("Example World/Wydania specjalne/Trains.pdf", "Trains", None),
])
def test_a_folder_of_specials(path, topic, year):
    library = Library(name="Zz", path="/zz", kind=KIND_MAGAZINE, is_dump=False, mode="in_place")
    guess = magazines._layout_guess(library, Path("/zz", path))
    assert (guess.title, guess.special, guess.topic, guess.year, guess.number) == (EXAMPLE, True, topic, year, None)


TITLES = ("Example World", "Example World UK", "Studio 54", "3D Example", "Example 2000", "Przykładowy Świat", "Пример Мира")


@pytest.mark.parametrize("title", TITLES)
def test_the_apps_own_layout_is_read_back_as_it_was_written(title):
    library = Library(name="Zz", path="/zz", kind=KIND_MAGAZINE, is_dump=False)
    for number in ("7", "7-8", "511-512", "1204", "12a", "2024-11-16", None):
        for year, month in ((2024, 11),) if number == "2024-11-16" else ((2024, 5), (2024, None), (1887, 3), (None, None)):
            if number is None and year is None:
                continue
            stem = magazines.file_stem_for(title, number, year, month, False, None)
            path = Path("/zz", title, *([str(year)] if year else []), stem + ".pdf")
            assert read(magazines._layout_guess(library, path)) == (title, number, year, month), path
    guess = magazines._layout_guess(library, Path("/zz", title, "Specials", f"{title} - 100 Things to See in 1990 (2023).pdf"))
    assert (guess.title, guess.topic, guess.year, guess.special) == (title, "100 Things to See in 1990", 2023, True)


@pytest.mark.parametrize("text", ["a ", "1 ", "- ", "Jan 1 ", "Vol 1 ", "a.1.", "(1) ", "may ", "2024 ", "2024-", "no ", "7-8 ",
                                  "Example World No "])
def test_a_long_name_takes_no_longer_than_its_length(text):
    started = time.perf_counter()
    magazines.parse((text * 512)[:magazines.TEXT_MAX], generic=True, bare=True)
    assert time.perf_counter() - started < 0.5
