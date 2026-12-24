"""A Dump
book in a folder of its own takes the folder's name as its cycle proposal when nothing better names one
(services/dump_book_folders.py). Made-up names only."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select, update

from app.api.manage import _book_fields
from app.db import session_scope
from app.models import Comic, DuplicateGroup, OrganizeItem
from app.services import dump_books, dump_cache, organizer, scanner
from app.services.dump_book_folders import (
    clean_folder_name,
    counts_its_books,
    distinct_titles,
    mixed_authors,
    volume_in_name,
)
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
from tests.test_v0_34_dump_cache import _fresh

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

AUTHOR = "Ewa Zq2orn"
OTHER = "Jan Zq2kowski"


@pytest.fixture(autouse=True)
def _clean(libs):  # noqa: F811
    dump_books.forget()
    dump_cache.invalidate("test")
    yield
    with session_scope() as db:
        db.execute(update(DuplicateGroup).where(DuplicateGroup.status == "pending").values(status="resolved"))
        for c in db.scalars(select(Comic).where(Comic.path.ilike("%zq2%"))):
            c.missing = True  # out of the shared libraries' lists and other modules' passes
    dump_cache.invalidate("test")


def _epub(path: Path, title: str, authors=(AUTHOR,), **kw) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return bookfiles.make_epub(path, title, list(authors), description=str(path), **kw)


def _dump(db, *paths: Path) -> list[tuple[Comic, OrganizeItem]]:
    comics = [import_file(db, p) for p in paths]
    for _ in range(2):  # a second round: the files proposed before their siblings existed
        for c in comics:
            organizer.propose(db, c)
        db.flush()
    return [(c, db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == c.id))) for c in comics]


def _cycle(item: OrganizeItem, comic: Comic) -> str | None:
    return _book_fields(item, comic)["book_cycle"]


# --- the name rules --------------------------------------------------------------------------------------------------

def test_volume_numbers_from_names():
    assert volume_in_name("02 - Druga podróż") == ("2", "Druga podróż")
    assert volume_in_name("01 Pierwsza") == ("1", "Pierwsza")
    assert volume_in_name("(3) Trzecia") == ("3", "Trzecia")
    assert volume_in_name("Saga tom 4 - Czwarta") == ("4", None)
    assert volume_in_name("Saga cz. II") == ("2", None)
    assert volume_in_name("Saga. Book 5") == ("5", None)
    assert volume_in_name("Zq2 Saga 06 - Szósta", "Zq2 Saga") == ("6", "Szósta")
    assert volume_in_name("Zq2 Saga - 07 - Siódma", "Zq2 Saga") == ("7", "Siódma")
    # titles, never volumes: a year, a number word of the title, "Book N" without a separator, a decimal
    for name in ("1984", "2001 Odyseja", "7 Seeds", "100 Bullets", "451 stopni", "The Jungle Book 2", "3.14 Pi"):
        assert volume_in_name(name) == (None, None), name


@pytest.mark.parametrize("name", ["101-ideas-for-dinner-ewa-zorn", "4-week plan", "30_days_of_gardens", "12-angry-lamps"])
def test_a_number_joined_to_the_next_word_is_the_title(name):
    assert volume_in_name(name) == (None, None)
    # a zero in front, a space, or a folder that counts its files make it a volume
    assert volume_in_name("0" + name)[0] is not None and volume_in_name(name, counted=True)[0] is not None
    assert volume_in_name("Zq2 Saga-2-Druga", "Zq2 Saga") == ("2", "Druga")


def test_a_folder_that_counts_its_books():
    assert counts_its_books(["1-Lampa", "2-Okno"]) and counts_its_books(["3_Most", "4_Dom", "Dodatek"])
    assert not counts_its_books(["101-ideas"]) and not counts_its_books(["30-days", "10-minute-meals"])
    assert not counts_its_books(["01-Lampa", "02-Okno"])  # read without its help
    assert not counts_its_books([])


@pytest.mark.parametrize("folder, cycle", [
    ("Zq2 Saga (1-3)", "Zq2 Saga"), ("Zq2 Saga tom 1-3", "Zq2 Saga"), ("Zq2 Saga, tomy 1-12", "Zq2 Saga"),
    ("Zq2 Saga (tom 4-6)", "Zq2 Saga"), ("Zq2 Saga 1-3", "Zq2 Saga"), ("Zq2 Saga - vol. 01-10", "Zq2 Saga"),
    # no volumes: years, a title, one volume, a name that is nothing else
    ("Zq2 Saga (1914-1918)", "Zq2 Saga (1914-1918)"), ("Zq2 Area 51-52", "Zq2 Area 51-52"),
    ("Zq2 Saga tom 2", "Zq2 Saga tom 2"), ("Zq2 Catch-22", "Zq2 Catch-22"), ("1-3", "1-3"),
])
def test_the_volumes_a_folder_holds_are_no_part_of_its_name(folder, cycle):
    assert clean_folder_name(folder) == cycle


def test_title_counting_author_mix_and_folder_names():
    assert distinct_titles(["saga", "saga podtytul", "inna"]) == 2  # "X Subtitle" and "X" are one book
    assert distinct_titles(["jedna", "jedna"]) == 1
    assert mixed_authors([["Ewa Zorn"], ["Jan Kos"]])
    assert not mixed_authors([["Ewa Zorn"], ["Zorn, Ewa"], []])  # one person, one book without an author
    assert not mixed_authors([["Ewa Zorn", "Jan Kos"], ["Jan Kos"]])
    assert clean_folder_name("Zq2_Saga [retail]") == "Zq2 Saga"


# --- proposals -------------------------------------------------------------------------------------------------------

def test_a_folder_of_several_titles_is_one_cycle_with_volumes_and_one_frame(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq2 Saga Gwiazd"
        rows = _dump(db,
                     _epub(base / "01 - Zq2 Pierwsza.epub", "01 - Zq2 Pierwsza"),
                     _epub(base / "02 - Zq2 Druga.epub", "02 - Zq2 Druga"),
                     _epub(base / "02 - Zq2 Druga.pdf.epub", "Zq2 Druga"))  # (no volume of its own)
        (c1, i1), (c2, i2), (c3, i3) = rows
        assert (i1.series, i1.number, i1.title) == ("Zq2 Saga Gwiazd", "1", "Zq2 Pierwsza")
        assert (i2.series, i2.number, i2.title) == ("Zq2 Saga Gwiazd", "2", "Zq2 Druga")
        assert i3.series == "Zq2 Saga Gwiazd"
        assert i1.library_id == books.id and _cycle(i1, c1) == "Zq2 Saga Gwiazd"
        assert "/Zq2 Saga Gwiazd/" in (i1.dest_path or "")  # filed as "{author}/{series}"
        db.commit()
        ids = [c1.id, c2.id, c3.id]
    groups = _fresh().groups
    assert len({groups.get(i) for i in ids}) == 1  # one cycle frame


def test_a_title_folder_only_confirms_the_title(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        one = libs / "Dump" / "Books" / f"{AUTHOR} - Zq2 Samotna Wyspa"
        (c, i), (p, ip) = _dump(db,
                                _epub(one / f"{AUTHOR} - Zq2 Samotna Wyspa.epub", "Zq2 Samotna Wyspa"),
                                _epub(one / "zq2 samotna wyspa (1).epub", "Zq2 Samotna Wyspa"))
        assert _cycle(i, c) is None and _cycle(ip, p) is None
        # a folder below an author folder: the scan read it as the series ("Author/Title/file"), the folder rule
        # puts the title back
        deep = libs / "Dump" / "Books" / AUTHOR / "Zq2 Cicha Rzeka"
        ((d, idd),) = _dump(db, _epub(deep / "zq2-cicha-rzeka.epub", "Zq2 Cicha Rzeka", authors=()))
        assert d.series_name == "Zq2 Cicha Rzeka" and _cycle(idd, d) is None


def test_what_the_file_says_and_what_a_user_typed_win(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq2 Folder Pobrane"
        (m, im), (o, io) = _dump(db,
                                 _epub(base / "zq2 wlasny cykl 3.epub", "Zq2 Kamień", series="Zq2 Własny Cykl",
                                       index="3"),
                                 _epub(base / "zq2 inna.epub", "Zq2 Inna"))
        assert (im.series, im.number) == ("Zq2 Własny Cykl", "3")  # the metadata's cycle
        assert io.series == "Zq2 Folder Pobrane"  # the other title takes the folder
        organizer.update_item(db, io, {"series": "Zq2 Moja Nazwa"}, propagate=False)
        organizer.propose(db, o)
        assert io.series == "Zq2 Moja Nazwa"  # the manual edit stays
        # a typed (locked) series name of the comic itself
        o.locked_fields_json = json.dumps(["series_name"])
        o.series_name = "Zq2 Wpisana"
        io.edited_json = "[]"
        organizer.propose(db, o)
        assert io.series == "Zq2 Wpisana"


def test_author_folders_download_folders_and_lone_books_get_no_cycle(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        root = libs / "Dump" / "Books"
        # an author folder (the folder is the books' author)
        (a1, ia1), (a2, ia2) = _dump(db, _epub(root / AUTHOR / "Zq2 Alfa.epub", "Zq2 Alfa"),
                                     _epub(root / AUTHOR / "Zq2 Beta.epub", "Zq2 Beta"))
        assert _cycle(ia1, a1) is None and _cycle(ia2, a2) is None
        # books of different authors: a download folder
        (m1, im1), (m2, im2) = _dump(db, _epub(root / "Zq2 Nowe" / "Zq2 Gamma.epub", "Zq2 Gamma"),
                                     _epub(root / "Zq2 Nowe" / "Zq2 Delta.epub", "Zq2 Delta", authors=(OTHER,)))
        assert _cycle(im1, m1) is None and _cycle(im2, m2) is None
        # a lone book in a folder of an unrelated name
        ((s, is_),) = _dump(db, _epub(root / "Zq2 Kindle" / "Zq2 Epsilon.epub", "Zq2 Epsilon"))
        assert _cycle(is_, s) is None
        # a lone book whose name has the folder's name, or a volume number: a cycle
        ((n, in_),) = _dump(db, _epub(root / "Zq2 Kroniki" / "Zq2 Kroniki - Zq2 Zeta.epub", "Zq2 Kroniki - Zq2 Zeta"))
        assert in_.series == "Zq2 Kroniki"
        ((v, iv),) = _dump(db, _epub(root / "Zq2 Opowieści" / "Zq2 Eta tom 3.epub", "Zq2 Eta tom 3"))
        assert (iv.series, iv.number) == ("Zq2 Opowieści", "3")
        # "Author - Cycle": the cycle alone
        ((w, iw),) = _dump(db, _epub(root / f"{AUTHOR} - Zq2 Saga Lodu" / "02 - Zq2 Theta.epub", "Zq2 Theta"))
        assert (iw.series, iw.number) == ("Zq2 Saga Lodu", "2")


def test_numbered_files_without_an_author_in_a_cycle_folder(libs):  # noqa: F811
    """The scan takes the only folder as the author when nothing else names one; numbered files say it is a cycle."""
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq2 Wiedzma"
        (c1, i1), (c2, i2) = _dump(db, _epub(base / "01 - Zq2 Iota.epub", "01 - Zq2 Iota", authors=()),
                                   _epub(base / "02 - Zq2 Kappa.epub", "02 - Zq2 Kappa", authors=()))
        assert (i1.series, i1.number, i2.series, i2.number) == ("Zq2 Wiedzma", "1", "Zq2 Wiedzma", "2")


def test_kind_folder_attachments_and_deeper_folders(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        root = libs / "Dump" / "Books"
        # Dump/Books itself is no cycle
        (r1, ir1), (r2, ir2) = _dump(db, _epub(root / "Zq2 Lambda.epub", "Zq2 Lambda"),
                                     _epub(root / "Zq2 Mi.epub", "Zq2 Mi"))
        assert _cycle(ir1, r1) is None and _cycle(ir2, r2) is None
        # an attachments folder is no cycle
        att = root / "Zq2 Ni" / "Attachments"
        (t1, it1), (t2, it2) = _dump(db, _epub(att / "Zq2 Xi.epub", "Zq2 Xi"), _epub(att / "Zq2 Omikron.epub", "Zq2 Omikron"))
        assert it1.series != "Attachments" and _cycle(it1, t1) is None and _cycle(it2, t2) is None
        # deeper: the file's own folder
        deep = root / "Zq2 Kolekcja" / "Zq2 Seria Pi"
        (d1, id1), (d2, id2) = _dump(db, _epub(deep / "1. Zq2 Rho.epub", "Zq2 Rho"), _epub(deep / "2. Zq2 Sigma.epub", "Zq2 Sigma"))
        assert (id1.series, id1.number, id2.series, id2.number) == ("Zq2 Seria Pi", "1", "Zq2 Seria Pi", "2")


def test_a_library_book_still_wins(libs):  # noqa: F811
    """``dump_books.adopt``: another format of a book the Books library has is proposed as the library shows it."""
    with session_scope() as db:
        lib = organizer.books_library(db) or _books_lib(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / AUTHOR / "Zq2 Tau" / f"{AUTHOR} - Zq2 Tau.epub", "Zq2 Tau",
                                   [AUTHOR], isbn="9780000000026", language="pl")
        book = scanner.process_file(db, lib, path, path.stat())
        db.flush()
        base = libs / "Dump" / "Books" / "Zq2 Zbiór"
        (c, i), _ = _dump(db, _epub(base / f"{AUTHOR} - Zq2 Tau.epub", "Zq2 Tau", isbn="9780000000026", language="pl",
                                    chapters=5),
                          _epub(base / "Zq2 Upsilon.epub", "Zq2 Upsilon"))
        assert i.series == book.series_name and i.series != "Zq2 Zbiór"


def test_a_file_coming_into_the_folder_proposes_its_mates_again(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        base = libs / "Dump" / "Books" / "Zq2 Późna Saga"
        ((a, ia),) = _dump(db, _epub(base / "Zq2 Phi.epub", "Zq2 Phi"))
        assert _cycle(ia, a) is None  # alone, an unrelated folder name
        b = import_file(db, _epub(base / "Zq2 Chi.epub", "Zq2 Chi"))
        db.flush()
        ids = organizer.reproposal_ids(db, [b.id], changed=True)
        assert a.id in ids and b.id in ids
        for comic in (a, b):  # only this test's files (other modules may leave unproposed Dump files behind)
            organizer.propose(db, comic)
        db.flush()
        assert ia.series == "Zq2 Późna Saga"
        # Dump/Books itself has no mates of that kind
        c = import_file(db, _epub(libs / "Dump" / "Books" / "Zq2 Psi.epub", "Zq2 Psi"))
        db.flush()
        from app.services.dump_book_folders import folder_mates

        assert folder_mates(db, organizer.dump_library(db), [c.path]) == set()
