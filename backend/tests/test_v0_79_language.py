"""0.79: an EPUB's language from its body text when the OPF declares several languages (a Polish magazine
with ``de-DE, en-US, pl-PL`` must not be read as German) or when a confident text contradicts the one it declares."""

import sys
from pathlib import Path

from sqlalchemy import select

from app.db import session_scope
from app.models import Library
from app.services import books, language, scanner
from app.services.library import lock
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

# made-up prose, long enough for a verdict (from_book_text needs BOOK_MIN_WORDS words)
PL = ("Prosty system jest interesującą opcją dla użytkowników, którzy chcą mieć wszystko pod ręką. Nie jest to "
      "jednak jedyna droga, bo każdy może też sam zbudować swoje środowisko, jeśli tylko ma na to czas i ochotę. "
      "W tym numerze pokazujemy, jak się do tego zabrać, co warto sprawdzić przed instalacją i gdzie szukać pomocy, "
      "kiedy coś pójdzie nie tak. ")
EN = ("This is the story of a small town and the people who live there. They know that the river is not what it "
      "was, and they have seen the water rise every spring. You can walk along the bank for an hour and there is "
      "nobody else, just the birds and the wind in the trees. ")
DE = ("Das ist die Geschichte einer kleinen Stadt und der Menschen, die dort leben. Sie wissen, dass der Fluss nicht "
      "mehr ist, was er war, und sie haben gesehen, wie das Wasser jeden Frühling steigt. ")


def _texts(prose: str, chapters: int = 6) -> list[str]:
    return [(prose * 6).strip() for _ in range(chapters)]


def _books(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "book"))
    if lib is None:
        lib = Library(name="Books", path=str(root / "Books"), kind="book")
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


def test_from_book_text_is_confident_only_on_long_clear_text():
    assert language.from_book_text(PL * 30) == "pl"
    assert language.from_book_text(EN * 30) == "en"
    assert language.from_book_text(DE * 40) is None  # other languages: no verdict from these word lists
    assert language.from_book_text(PL) is None and language.from_book_text(EN * 2) is None  # too short
    assert language.from_book_text("") is None and language.from_book_text(None) is None
    # a Polish book quoting some English stays Polish; an even mix gives no verdict
    assert language.from_book_text(PL * 30 + EN * 3) == "pl"
    assert language.from_book_text((PL + EN) * 20) is None


def test_declared_choice():
    assert language.declared_choice(["de-DE", "en-US", "pl-PL"], "pl") == ("pl", True)
    assert language.declared_choice(["de-DE", "en-US", "pl-PL"], None) == ("de", False)  # no verdict: as before
    assert language.declared_choice(["en"], "en") == ("en", False)
    assert language.declared_choice(["en"], None) == ("en", False)
    assert language.declared_choice(["en"], "pl") == ("pl", True)
    assert language.declared_choice(["pl-PL", "pl"], "pl") == ("pl", False)
    assert language.declared_choice([], "pl") == (None, False)


def test_multi_language_opf_with_a_polish_body_is_polish(libs):
    with session_scope() as db:
        lib = _books(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / "Zz Magazyn 137 (2024).epub", "Zz Magazyn 137", ["Zz Redakcja"],
                                   language=["de-DE", "en-US", "pl-PL"], texts=_texts(PL))
        info = books.read_book(path)
        assert info.languages == ["de-DE", "en-US", "pl-PL"] and info.language == "de-DE"
        assert info.text_language == "pl"
        comic = import_file(db, path)
        assert (comic.language, comic.language_source) == ("pl", "epub_text")


def test_multi_language_opf_without_a_clear_text_keeps_the_first(libs):
    with session_scope() as db:
        lib = _books(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / "Zz Lorem.epub", "Zz Lorem", ["Zz Autor"],
                                   language=["de", "en"])  # Latin filler: no verdict
        comic = import_file(db, path)
        assert (comic.language, comic.language_source) == ("de", "epub")


def test_a_single_declared_english_with_an_english_body_stays_english(libs):
    with session_scope() as db:
        lib = _books(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / "Zz River Town.epub", "Zz River Town", ["Zz Writer"],
                                   language="en", texts=_texts(EN))
        comic = import_file(db, path)
        assert (comic.language, comic.language_source) == ("en", "epub")


def test_a_single_declared_language_the_text_clearly_contradicts(libs):
    with session_scope() as db:
        lib = _books(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / "Zz Pomyłka.epub", "Zz Pomyłka", ["Zz Autor"],
                                   language="en", texts=_texts(PL))
        comic = import_file(db, path)
        assert (comic.language, comic.language_source) == ("pl", "epub_text")
        # a short book has no verdict: its metadata stands
        short = bookfiles.make_epub(Path(lib.path) / "Zz Krótka.epub", "Zz Krótka", ["Zz Autor"],
                                    language="en", texts=[PL])
        comic = import_file(db, short)
        assert (comic.language, comic.language_source) == ("en", "epub")


def test_front_matter_in_another_language_does_not_decide(libs):
    """The first two documents of a longer book (title page, copyright) are left out of the sample."""
    with session_scope() as db:
        lib = _books(db, libs)
        texts = [(EN * 40).strip()] * 2 + [(PL * 3).strip()] * 4
        path = bookfiles.make_epub(Path(lib.path) / "Zz Wstęp.epub", "Zz Wstęp", ["Zz Autor"],
                                   language=["en", "pl"], texts=texts)
        assert books.read_book(path).text_language == "pl"


def test_a_manual_language_is_never_overwritten(libs):
    with session_scope() as db:
        lib = _books(db, libs)
        path = bookfiles.make_epub(Path(lib.path) / "Zz Ręczny.epub", "Zz Ręczny", ["Zz Autor"],
                                   language=["de-DE", "en-US", "pl-PL"], texts=_texts(PL))
        comic = import_file(db, path)
        comic.language, comic.language_source = "en", "manual"
        lock(comic, "language")
        db.flush()
        again = scanner.process_file(db, comic.library, path, path.stat(), force=True)  # the file read once more
        assert again.id == comic.id
        assert (comic.language, comic.language_source) == ("en", "manual")
