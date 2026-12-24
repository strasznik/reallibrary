"""A book's file name and its metadata read together (services/book_readings.py, books.parse_book_filename): which side
of "A - B" is the author, the cycle, junk titles, folders, letters. Invented names; "Windows 10" and other public
titles only as generic examples."""

import time

import pytest

from app.services.authors import author_key
from app.services.book_readings import Seen, junk_title, read_book_names
from app.services.books import BookInfo, clean_book_title, clean_info, clean_text, file_stem, parse_book_filename


def _read(stem: str, seen: Seen | None = None) -> tuple:
    got = parse_book_filename(stem, seen=seen)
    return got["title"], got["authors"], got["series"], got["number"]


# --- the file name alone -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("stem,title,authors", [
    # both orders, in several languages
    ("The Silent Harbour - Mara Ellwood", "The Silent Harbour", ["Mara Ellwood"]),
    ("Mara Ellwood - The Silent Harbour", "The Silent Harbour", ["Mara Ellwood"]),
    ("Night Garden - Tom Verrill", "Night Garden", ["Tom Verrill"]),
    ("Tom Verrill - Night Garden", "Night Garden", ["Tom Verrill"]),
    ("Zimowy ogród - Jan Kowalewski", "Zimowy ogród", ["Jan Kowalewski"]),
    ("Der stille See - Klaus Bergmann", "Der stille See", ["Klaus Bergmann"]),
    ("Les ombres du quai - Hélène Marchand", "Les ombres du quai", ["Hélène Marchand"]),
    ("El puerto dormido - Lucía Ferrer", "El puerto dormido", ["Lucía Ferrer"]),
    ("Тихая гавань - Иван Соколов", "Тихая гавань", ["Иван Соколов"]),
    ("Соколов И. П. - Тихая гавань", "Тихая гавань", ["И. П. Соколов"]),
    # the family name first, several people, initials, capitals, apostrophes, particles
    ("Ellwood, Mara - The Silent Harbour", "The Silent Harbour", ["Mara Ellwood"]),
    ("The Silent Harbour - Ellwood, Mara", "The Silent Harbour", ["Mara Ellwood"]),
    ("Zimowy Ogrod - KOWALEWSKI JAN", "Zimowy Ogrod", ["Jan Kowalewski"]),
    ("Night Garden - Mara Ellwood, Tom Verrill", "Night Garden", ["Mara Ellwood", "Tom Verrill"]),
    ("Mara Ellwood & Tom Verrill - Night Garden", "Night Garden", ["Mara Ellwood", "Tom Verrill"]),
    ("The Glass Tower - J.K. Marlowe", "The Glass Tower", ["J.K. Marlowe"]),
    ("Patrick O'Hara - The Long Tide", "The Long Tide", ["Patrick O'Hara"]),
    ("Jürgen von der Heide - Weißes Moor", "Weißes Moor", ["Jürgen von der Heide"]),
    ("Night Garden - Mara Ellwood, M.D.", "Night Garden", ["Mara Ellwood"]),
    # a site's or a program's way to write a name
    ("The Silent Harbour (Mara Ellwood) (z-lib.org)", "The Silent Harbour", ["Mara Ellwood"]),
    ("The Silent Harbour by Mara Ellwood (z-lib.org)", "The Silent Harbour", ["Mara Ellwood"]),
    ("The Silent Harbour by Mara Ellwood", "The Silent Harbour", ["Mara Ellwood"]),
    ("The_Silent_Harbour_-_Mara_Ellwood", "The Silent Harbour", ["Mara Ellwood"]),
    ("The Silent Harbour_ A Novel - Mara Ellwood", "The Silent Harbour: A Novel", ["Mara Ellwood"]),
    ("Mara.Ellwood.-.The.Silent.Harbour.2019.Retail.EPUB", "The Silent Harbour", ["Mara Ellwood"]),
    ("Mara Ellwood - The Silent Harbour (retail) (epub)", "The Silent Harbour", ["Mara Ellwood"]),
    ("Ellwood Mara - The Silent Harbour [2019, EPUB]", "The Silent Harbour", ["Mara Ellwood"]),
    ("Ellwood et al. - 2019 - Harbour sediments and tides", "Harbour sediments and tides", ["Ellwood"]),
    # nobody
    ("Zimowy ogród - Nieznany", "Zimowy ogród", []),
    ("Unknown - The Silent Harbour", "The Silent Harbour", []),
    ("Antologia - Zimowy ogród", "Zimowy ogród", []),
    ("1984 - George Orwell", "1984", ["George Orwell"]),
    # a title with a dash of its own stays whole
    ("Valdor - Moon of the Heron", "Valdor - Moon of the Heron", []),
    ("The Silent Harbour - Notes on the Tides", "The Silent Harbour - Notes on the Tides", []),
    ("Harbour 2.0 - from tide to tide", "Harbour 2.0 - from tide to tide", []),
    ("The Road by the Harbour", "The Road by the Harbour", []),
    ("Step by Step", "Step by Step", []),
    ("1905.12345v2", "1905.12345v2", []),
])
def test_the_author_stands_on_either_side(stem, title, authors):
    assert _read(stem) == (title, authors, None, None)


@pytest.mark.parametrize("stem,title,authors,cycle,number", [
    ("Mara Ellwood - Harbour Saga 02 - The Salt Road", "The Salt Road", ["Mara Ellwood"], "Harbour Saga", "2"),
    ("Harbour Saga 02 - The Salt Road - Mara Ellwood", "The Salt Road", ["Mara Ellwood"], "Harbour Saga", "2"),
    ("Mara Ellwood - [Harbour Saga 02] - The Salt Road", "The Salt Road", ["Mara Ellwood"], "Harbour Saga", "2"),
    ("Mara Ellwood - The Salt Road (Harbour Saga #2)", "The Salt Road", ["Mara Ellwood"], "Harbour Saga", "2"),
    ("Harbour Saga, Book 2 - The Salt Road", "The Salt Road", [], "Harbour Saga", "2"),
    ("Harbour Saga Tom 2 - Droga soli", "Droga soli", [], "Harbour Saga", "2"),
    ("Harbour Saga 02 - The Salt Road", "The Salt Road", [], "Harbour Saga", "2"),
    ("Kroniki Boru T.3 - Wilczy dół - Jan Kowalewski", "Wilczy dół", ["Jan Kowalewski"], "Kroniki Boru", "3"),
    ("Klaus Bergmann - Nordlicht Band 2 - Der stille See", "Der stille See", ["Klaus Bergmann"], "Nordlicht", "2"),
    ("Hélène Marchand - Port-Noir T02 - Les ombres du quai", "Les ombres du quai", ["Hélène Marchand"], "Port-Noir", "2"),
    ("Ellwood Mara - Harbour Saga.02 - The Salt Road", "The Salt Road", ["Mara Ellwood"], "Harbour Saga", "2"),
    ("[Puerto 02] El puerto dormido - Lucía Ferrer", "El puerto dormido", ["Lucía Ferrer"], "Puerto", "2"),
])
def test_the_cycle_beside_the_author(stem, title, authors, cycle, number):
    assert _read(stem) == (title, authors, cycle, number)


@pytest.mark.parametrize("stem,title,authors", [
    ("Windows 10 - Guide for Everyone - Mara Ellwood", "Windows 10 - Guide for Everyone", ["Mara Ellwood"]),
    ("Studio 54 - Guide to the Night - Mara Ellwood", "Studio 54 - Guide to the Night", ["Mara Ellwood"]),
    ("World War II - The Long Winter - Mara Ellwood", "World War II - The Long Winter", ["Mara Ellwood"]),
    ("Part 02 - The Salt Road", "Part 02 - The Salt Road", []),
    ("Tom 2 - Droga soli", "Tom 2 - Droga soli", []),
])
def test_a_bare_number_is_no_cycle(stem, title, authors):
    """"Valdor 2 - Title - Author" and "Windows 10 - Guide - Author" have one shape: the number needs a zero or a word."""
    assert _read(stem) == (title, authors, None, None)


def test_a_volume_without_a_cycle_is_told_apart():
    got = parse_book_filename("02 - The Salt Road")
    assert (got["title"], got["number"], got["volume"]) == ("The Salt Road", None, "2")
    assert "volume" not in parse_book_filename("The Salt Road")
    assert parse_book_filename("Mara Ellwood - Valdor 2 - The Salt Road")["bare"] is True


def test_only_the_shape_is_a_guess():
    """Two sides that both read as a person and nobody listed: the first one is taken, and marked."""
    got = parse_book_filename("Zqbor Qadam - Quiet Rooms")
    assert (got["authors"], got["title"], got["unsure"]) == (["Zqbor Qadam"], "Quiet Rooms", True)
    assert "unsure" not in parse_book_filename("Adam Zornicki - Quiet Rooms")  # a listed given name
    assert "unsure" not in parse_book_filename("Zqbor Q. - Quiet Rooms")
    assert "unsure" not in parse_book_filename("Quiet Rooms")
    both = parse_book_filename("Mara Ellwood - Tom Verrill")
    assert both["authors"] == ["Mara Ellwood"] and both["unsure"]


def test_evidence_decides_which_side_is_the_author():
    known = {author_key("Quiet Rooms")}
    assert _read("Zqbor Qadam - Quiet Rooms", Seen(known=known))[:2] == ("Zqbor Qadam", ["Quiet Rooms"])
    for seen in (Seen(authors=("Quiet Rooms",)), Seen(titles=("Zqbor Qadam",)), Seen(folder="Quiet Rooms")):
        got = parse_book_filename("Zqbor Qadam - Quiet Rooms", seen=seen)
        assert got["authors"] == ["Quiet Rooms"] and not got.get("unsure"), seen
    # one word counts only for an author the metadata or the library names
    assert _read("Homer - Zqodyssey")[1] == []
    assert _read("Homer - Zqodyssey", Seen(known={author_key("Homer")}))[:2] == ("Zqodyssey", ["Homer"])


@pytest.mark.parametrize("written,composed", [
    ("Zimowy ogro\u0301d - Jan Kowalewski", "Zimowy ogród"),  # letters in two parts, as some systems store names
    ("Zimowy ogrÃ³d - Jan Kowalewski", "Zimowy ogród"),  # UTF-8 read as Latin-1
])
def test_letters_are_composed_before_anything_is_read(written, composed):
    assert _read(written)[:2] == (composed, ["Jan Kowalewski"])
    info = clean_info(BookInfo(title=written.split(" - ")[0], authors=["Jo\u0301zef Zq"], source="epub"))
    assert info.title == composed and info.authors == ["Józef Zq"]


@pytest.mark.parametrize("written,read", [
    ("Donâ€™t Zqlook", "Don’t Zqlook"), ("Å»ycie", "Życie"), ("Zqdom â€“ ogrÃ³d", "Zqdom – ogród"),
    ("Câmara", "Câmara"), ("Ångström", "Ångström"), ("Ã la carte", "Ã la carte"), ("Łódź", "Łódź"),  # real letters
])
def test_text_read_with_the_wrong_letters(written, read):
    assert clean_text(written) == read


def test_long_and_hostile_names_are_read_in_linear_time():
    start = time.process_time()
    for stem in ("a - " * 9000, " -" * 9000, "A. " * 9000, "(" * 20000, "Valdor 02 " * 5000, "[a] " * 9000, "a_-_" * 9000,
                 "Zorn, " * 5000, "by " * 9000, "Tom 1. " * 6000, "-" * 40000, "a-" * 20000, "Mara Ellwood & " * 3000,
                 "vol. " * 8000 + "- x", "ڤ" * 20000):
        parse_book_filename(stem)
        clean_book_title(stem)
        junk_title(stem, stem)
        read_book_names(BookInfo(title=stem, authors=[stem], source="pdf"), stem, folders=(stem, stem))
    assert time.process_time() - start < 20  # a pattern that backtracks takes minutes on these


# --- editions and shop names --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("written,title,edition", [
    ("Zqserwer. Przewodnik. Wydanie II", "Zqserwer. Przewodnik", "Wydanie II"),
    ("Zqserwer wyd. 3", "Zqserwer", "Wydanie 3"),
    ("Zqserwer. Wydanie II rozszerzone", "Zqserwer", "Wydanie II rozszerzone"),
    ("Zqserwer. Edycja polska", "Zqserwer", "Edycja polska"),
    ("Zqserver, 3rd Edition", "Zqserver", "3rd Edition"),
    ("Zqserver (Third Edition)", "Zqserver", "3rd Edition"),
    ("Zqserver, Second Revised Edition", "Zqserver", "2nd Revised Edition"),
    ("Zqserver. 2. Auflage", "Zqserver", "2. Auflage"),
    ("Zqserver, 2e édition", "Zqserver", "2e édition"),
    ("Zqserver. 2ª edición", "Zqserver", "2ª edición"),
    # no edition: words of the title
    ("The Zqserver Edition", "The Zqserver Edition", None), ("Zqserver Edition", "Zqserver Edition", None),
    ("Edition 7", "Edition 7", None), ("The Third Edition", "The Third Edition", None),
])
def test_the_edition_leaves_the_title(written, title, edition):
    assert clean_book_title(written) == (title, edition)


@pytest.mark.parametrize("stem,title,authors", [
    ("zimowy-ogrod-jan-kowalewski-Ebookpoint.pl", "Zimowy ogrod", ["Jan Kowalewski"]),
    ("zimowy-ogrod-jan-kowalewski-anna-zorn-ebookpoint", "Zimowy ogrod", ["Jan Kowalewski", "Anna Zorn"]),
    ("Ebookpoint.pl-zimowy-ogrod-jan-kowalewski", "Zimowy ogrod", ["Jan Kowalewski"]),
])
def test_a_shop_name_with_the_shops_address(stem, title, authors):
    got = parse_book_filename(stem)
    assert (got["title"], got["authors"], got.get("slug")) == (title, authors, True)
    assert got.get("unsure")  # only the list of given names says where the title ends
    known = {author_key(a) for a in authors}
    assert not parse_book_filename(stem, known).get("unsure")


# --- the metadata -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Untitled", "untitled-1", "Bez nazwy", "Full page photo", "book title", "C:\\work\\harbour.doc", "chapter_1.indd",
    "Microsoft Word - harbour.doc", "https://example.org/harbour", "www.example.org", "example.org", "Zqpress3",
    "9781111", "The Silent Harbour - some-site.net",
])
def test_a_title_no_book_has(title):
    assert junk_title(title, "Mara Ellwood - The Silent Harbour")


@pytest.mark.parametrize("title,stem", [
    ("The Silent Harbour", "Mara Ellwood - Harbour one"), ("1984", "George Orwell - 1984"), ("Harbours", "The Silent Harbour"),
    ("Dune", "Dune"), ("Dune", "dune"), ("It", "Quiet Rooms of the Harbour"), ("Книга", "Quiet Rooms of the Harbour"),
    ("Node.js", "Node.js"), ("Untitled Masterpiece", "Quiet Rooms"), ("", "x"), (None, "x"),
])
def test_a_real_title_stays(title, stem):
    assert not junk_title(title, stem)


def _join(title: str | None, authors: list[str], stem: str, source: str = "epub", **kw):
    got = read_book_names(BookInfo(title=title, authors=authors, source=source), stem, **kw)
    return got.title, got.authors, got.unsure


def test_the_metadata_goes_before_the_file_name_when_it_names_something():
    stem = "Mara Ellwood - The Silent Harbour"
    assert _join("Silent Harbour", ["Ann Zorn"], stem) == ("Silent Harbour", ["Ann Zorn"], set())
    assert _join("Untitled", ["Unknown author"], stem) == ("The Silent Harbour", ["Mara Ellwood"], set())
    assert _join(None, ["user"], stem) == ("The Silent Harbour", ["Mara Ellwood"], set())
    assert _join("The Silent Harbour.indd", [], stem) == ("The Silent Harbour", ["Mara Ellwood"], set())
    # a family name alone gives way to the whole name of the file name
    assert _join("The Silent Harbour", ["Ellwood"], stem)[1] == ["Mara Ellwood"]
    # and a name cut in the metadata to the one the file name has in full
    assert _join("The Silent Harbour", ["Mara Ellwo"], stem)[1] == ["Mara Ellwood"]
    assert _join("The Silent Harbour", ["Mára Ellwood"], stem)[1] == ["Mára Ellwood"]  # its letters are the better ones
    assert _join("The Silent Harbour", ["M. Ellwood"], stem)[1] == ["M. Ellwood"]
    # a piece of a sentence is nobody
    assert _join(None, ["who?! he asked", "Mara Ellwood"], "harbour")[1] == ["Mara Ellwood"]
    # the title in the author's place; a group, a pen name and a name the file does not have stay
    assert _join("Valdor 02", ["The Silent Harbour. The Long Way Home"], stem)[1] == ["Mara Ellwood"]
    assert _join("The Silent Harbour", ['Mara "Moth" Ellwood'], stem)[1] == ['Mara "Moth" Ellwood']
    assert _join("The Silent Harbour", ["Various authors"], stem)[1] == ["Various authors"]
    assert _join("The Silent Harbour", ["The Silent Harbour. The Long Way Home"], "harbour")[1] != []


def test_a_pdfs_single_word_is_mostly_a_login():
    stem = "Zimowy ogród"
    assert _join(None, ["mzorn"], stem, "pdf") == ("Zimowy ogród", [], set())
    assert _join(None, ["Mzorn"], stem, "pdf")[1] == []
    assert _join(None, ["Mystery"], "Mystery - Zimowy ogród", "pdf")[1] == ["Mystery"]
    assert _join(None, ["Mystery"], stem, "epub")[1] == ["Mystery"]  # a book format has a field for the author


def test_title_and_author_that_changed_places():
    stem = "Quiet Rooms - Mara Ellwood"
    assert _join("Mara Ellwood", ["Rooms of the Quiet"], stem)[:2] == ("Mara Ellwood", ["Rooms of the Quiet"])
    stem = "Rooms of the Quiet - Tom Verrill"
    assert _join("Tom Verrill", ["Rooms of the Quiet"], stem) == ("Rooms of the Quiet", ["Tom Verrill"], set())
    # a biography: both are people
    assert _join("Tom Verrill", ["Ann Zorn"], "Tom Verrill - Ann Zorn")[:2] == ("Tom Verrill", ["Ann Zorn"])


def test_what_the_other_fields_say_leaves_the_title():
    assert _join("Mara Ellwood - The Silent Harbour", ["Mara Ellwood"], "harbour")[0] == "The Silent Harbour"
    assert _join("The Silent Harbour - Ellwood Mara", ["Mara Ellwood"], "harbour")[0] == "The Silent Harbour"
    assert _join("Tom Verrill - A Life", ["Mara Ellwood"], "x")[0] == "Tom Verrill - A Life"  # somebody else
    info = BookInfo(title="Harbour Saga 02 - The Salt Road", authors=["Mara Ellwood"], series="Harbour Saga", series_index="2",
                    source="epub")
    assert read_book_names(info, "x").title == "The Salt Road"
    info.title = "02. The Salt Road"
    assert read_book_names(info, "x").title == "The Salt Road"
    info.title = "2 Hours to the Salt Road"
    assert read_book_names(info, "x").title == "2 Hours to the Salt Road"
    info.title = "Harbour Saga 02 - The Salt Road"
    info.series_index = "3"  # another volume: the title is not touched
    assert read_book_names(info, "x").title == "Harbour Saga 02 - The Salt Road"


# --- folders -----------------------------------------------------------------------------------------------------------

def test_the_folders_of_a_library_manager():
    """"Author/Title (12)/Title - Author.pdf": the folder with a number is the book, not a cycle."""
    got = read_book_names(BookInfo(source="pdf"), "Quiet Rooms - Zqbor Qadam", folders=("Zqbor Qadam", "Quiet Rooms (12)"))
    assert (got.title, got.authors, got.series, got.unsure) == ("Quiet Rooms", ["Zqbor Qadam"], None, set())
    got = read_book_names(BookInfo(source="pdf"), "harbour_scan", folders=("Zqbor Qadam", "Harbour Scan (12)"))
    assert (got.authors, got.series, got.unsure) == (["Zqbor Qadam"], None, set())


def test_author_and_cycle_folders():
    got = read_book_names(BookInfo(source="pdf"), "02 - The Salt Road", folders=("Mara Ellwood", "Harbour Saga"))
    assert (got.title, got.authors, got.series, got.number) == ("The Salt Road", ["Mara Ellwood"], "Harbour Saga", "2")
    got = read_book_names(BookInfo(source="pdf"), "The Salt Road", folders=("Zqbor Qadam", "Harbour Saga"))
    assert (got.authors, got.series, got.unsure) == (["Zqbor Qadam"], "Harbour Saga", {"creators"})


@pytest.mark.parametrize("folder,authors", [
    ("New Downloads", []), ("Ebooks", []), ("Programming", []), ("To Read", []), ("Unknown", []),
    ("Mara Ellwood", ["Mara Ellwood"]), ("Ellwood, Mara", ["Mara Ellwood"]), ("Zqbor Q.", ["Zqbor Q."]),
])
def test_one_folder_is_an_author_only_when_it_is_clearly_a_person(folder, authors):
    got = read_book_names(BookInfo(source="pdf"), "The Silent Harbour", folders=(folder, None))
    assert (got.title, got.authors, got.unsure) == ("The Silent Harbour", authors, set())
    known = {author_key("Zqbor")}
    assert read_book_names(BookInfo(source="pdf"), "x y", folders=("Zqbor", None), known=known).authors == ["Zqbor"]


def test_file_stem_keeps_double_endings():
    assert file_stem("Mara Ellwood - The Silent Harbour.fb2.zip") == "Mara Ellwood - The Silent Harbour"
