"""A name without a known magazine title in it (services/magazines.py ``_says_periodical``, ``detect``): what is an
issue's name, and the books, comics and documents that look like one. All names are invented."""

import pytest

from app.models import Comic
from app.services import magazines

ISSUES = [  # (name, title, number)
    ("Example Monthly nr 7", "Example Monthly", "7"),
    ("Example Weekly #45", "Example Weekly", "45"),
    ("Przykładowy Miesięcznik nr 7", "Przykładowy Miesięcznik", "7"),
    ("Example Beispiel nr 12 2020", "Example Beispiel", "12"),
    ("Example World 05/2024", "Example World", "5"),
    ("Example Stories Vol. 2 No. 11", "Example Stories", "11"),
]
OTHERS = """The Last Moon (Star Saga #3)
The Last Moon (Star Saga, #3) - Jan Example
Star Saga #3 The Last Moon
Mambo No. 5
Room No. 13
Zagadka nr 3
Faktura nr 12
Order #55
Chapter No. 3
Lekcja nr 4
Example Physics (Lecture #4)
The Psalms, No. 3
The Magazine Murders 3
Report 2023-11
Windows 11 2024.05 poradnik""".split("\n")


@pytest.mark.parametrize("name, title, number", ISSUES)
def test_an_issue_of_an_unknown_title(name, title, number):
    guess = magazines.parse(name, generic=True)
    assert guess is not None and (guess.title, guess.number) == (title, number)


@pytest.mark.parametrize("name", OTHERS)
def test_a_book_or_a_document_is_no_issue(name):
    assert magazines.parse(name, generic=True) is None
    assert not magazines.issue_name(name + ".epub")


def test_the_intake_folder_takes_every_name():
    assert magazines.parse("Room No. 13", generic=True, bare=True).number == "13"
    assert magazines.parse("Star Saga #3", generic=True, bare=True).number == "3"


@pytest.mark.parametrize("ext", [".cbz", ".cbr", ".cb7", ".cbt"])
@pytest.mark.parametrize("title", ["Star Hero #56", "Star Hero 3/2015", "Star Hero Monthly No. 12", "Issue #3", "Chapter No. 3"])
def test_a_comic_archive_is_no_magazine_by_a_loose_name(ext, title):
    assert not magazines.issue_name(title.replace("/", ".") + ext)
    file = Comic(file_name=title.replace("/", ".") + ext, file_ext=ext)
    embedded = Comic(file_name="Star Hero 056 (2015)" + ext, file_ext=ext, title=title, series_name="Star Hero")
    assert magazines.detect(file) is None and magazines.detect(embedded) is None


def test_a_known_title_counts_in_an_archive_too():
    assert magazines.issue_name("Retro Gamer 187 (2018).cbz")
    assert magazines.detect(Comic(file_name="scan.cbz", file_ext=".cbz", title="Retro Gamer 187")).title == "Retro Gamer"


def test_a_title_of_the_users_library_counts_in_an_archive_with_a_number(monkeypatch):
    own = (magazines.Known("Zz Moto Weekly", own=True),)
    monkeypatch.setattr(magazines, "library_titles", lambda db: own)
    assert magazines.detect(Comic(file_name="Zz Moto Weekly 45.cbz", file_ext=".cbz")).number == "45"
    assert magazines.detect(Comic(file_name="Zz Moto Weekly Racers.cbz", file_ext=".cbz")) is None


def test_a_number_sign_on_a_file_of_pictures_is_a_comics():
    assert magazines.issue_name("Star Hero Monthly #12.pdf")
    assert not magazines.issue_name("Star Hero Monthly #12.pdf", pictures=True)
    pdf = Comic(file_name="Star Hero Monthly #12.pdf", file_ext=".pdf")
    assert magazines.detect(pdf, pictures=True) is None and magazines.detect(pdf, pictures=False).number == "12"
    assert magazines.detect(Comic(file_name="Retro Gamer #187.pdf", file_ext=".pdf"), pictures=True).number == "187"
