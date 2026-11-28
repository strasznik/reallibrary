"""0.79 fixes. Made-up names only."""

import json
import sys
from collections import Counter
from pathlib import Path

import pytest
from PIL import Image

from app.db import session_scope
from app.models import Comic, Publisher
from app.services import book_authors, books, dump_books, language, organizer, publisher_names
from app.services.book_authors import book_names
from app.services.library import lock
from app.services.publishers import canonical, clean_name
from app.services.safe_move import file_name_limit
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

# another for each group (one ISBN joins a library book), and none another test uses: the accepted books stay in the
# shared test database, and a library book of a common test ISBN made test_v0_66's books its quality versions
ISBN = "9780000000903"
ISBNS = {"thing": ISBN, "story": "9780000000910"}
MD5_A, MD5_B = "a" * 32, "b" * 32
PDF_NAME = (f"Zq final thing _ the tale -- Zqcarv, Qjulie; Zqshima, Qrei; Zqnuma, -- 1997 -- Zq Press -- {ISBN} -- "
            f"{MD5_B} -- Anna’s Archive.pdf")
EPUB_NAME = (f"Zq final thing _ the tale -- Qrei Zqshima (auth_); Qjulie Zqcarv (tran_) -- New York, 2022 -- Zq Press "
             f"USA -- {ISBN} -- {MD5_A} -- Anna’s Archive.epub")


def _group(db, libs, word="thing"):  # noqa: F811
    _books_lib(db, libs)
    def name(template: str) -> str:
        return template.replace("thing", word).replace(ISBN, ISBNS[word])

    e = bookfiles.make_epub(libs / "Dump" / "Books" / name(EPUB_NAME), f"Zq Final {word.title()}", ["Qrei Zqshima"],
                            publisher="Zq Press USA", year=2022)
    p = libs / "Dump" / "Books" / name(PDF_NAME)
    Image.new("RGB", (300, 420), (210, 210, 210)).save(p, "PDF", title=f"Zq final {word}")
    cp, ce = import_file(db, p), import_file(db, e)
    ip, ie = organizer.propose(db, cp), organizer.propose(db, ce)
    organizer.propose(db, cp)
    db.flush()
    return cp, ce, ip, ie


@pytest.mark.parametrize("pdf_first", [True, False])
def test_a_dump_book_group_accept_gives_every_format_one_author_list_and_one_stem(libs, pdf_first):  # noqa: F811
    with session_scope() as db:
        word = "thing" if pdf_first else "story"
        cp, ce, ip, ie = _group(db, libs, word)
        # the card and the proposal: one author (the EPUB's; its translator is none), one name for both files
        assert Path(ip.dest_path).name == f"Zq Final {word.title()}.pdf"
        assert Path(ie.dest_path).name == f"Zq Final {word.title()}.epub"
        assert ip.author == "Qrei Zqshima"
        db.commit()
        for it in ((ip, ie) if pdf_first else (ie, ip)):
            db.refresh(it)
            organizer.apply_item(db, it)
            db.commit()
        db.refresh(cp)
        db.refresh(ce)
        assert book_names(cp) == ["Qrei Zqshima"]
        assert book_names(ce) == ["Qrei Zqshima"]
        assert Path(cp.file_name).stem == Path(ce.file_name).stem == f"Zq Final {word.title()}"
        assert ce.book_id == cp.id or cp.book_id == ce.id


# --- the book's authors on accept -------------------------------------------------------------------------------

def test_role_words_are_names_in_family_given_pairs():
    """Regression: "Translator, Zq; Author, Zq" lost the words "Translator" and "Author" (``_ROLE``)."""
    assert books._annas_authors("Translator, Zq; Author, Zq") == ["Zq Translator", "Zq Author"]
    assert books.people(["Translator, Zq; Author, Zq"]) == ["Zq Translator", "Zq Author"]
    name = f"Zq Title -- Translator, Zq; Author, Zq -- 2020 -- Zq Press -- {ISBN} -- {MD5_A} -- Anna’s Archive"
    assert books.parse_book_filename(name)["authors"] == ["Zq Translator", "Zq Author"]
    # the real role markers still work, and a bare role word next to a full name is still a role
    assert books._annas_authors("Qrei Zqshima (auth_); Qjulie Zqcarv (tran_)") == ["Qrei Zqshima"]
    assert books.people(["Translated by Qjulie Zqcarv; Qrei Zqshima"]) == ["Qrei Zqshima"]
    assert books.people(["Zq Smith, author"]) == books._annas_authors("Zq Smith, author") == ["Zq Smith"]
    assert books.people(["Zqshima, Qrei, translator"]) == ["Qrei Zqshima"]
    assert books.people(["Author"]) == []


def test_formats_get_the_proposed_authors_but_a_lock_wins(libs):  # noqa: F811
    with session_scope() as db:
        lib = _books_lib(db, libs)
        main = Comic(path=str(Path(lib.path) / "Zqlock" / "Zqlock.epub"), library_id=lib.id, file_name="Zqlock.epub",
                     file_ext=".epub", format="book", title="Zqlock",
                     creators_json=json.dumps({"author": ["Qown Zqlocked"]}))
        db.add(main)
        db.flush()
        pdf = Comic(path=str(Path(lib.path) / "Zqlock" / "Zqlock.pdf"), library_id=lib.id, file_name="Zqlock.pdf",
                    file_ext=".pdf", format="book", title="Zqlock", book_id=main.id, file_role="format",
                    creators_json=json.dumps({"author": ["Qjulie Zqcarv", "Qown Zqlocked"]}))
        db.add(pdf)
        db.flush()
        lock(main, "creators")
        assert book_authors.set_formats_authors(db, main, ["Qrei Zqshima"]) == [pdf.id]
        assert book_names(main) == ["Qown Zqlocked"]  # the locked names
        assert book_names(pdf) == ["Qown Zqlocked"]  # the format follows the locked names, not the proposal
        main.locked_fields_json = "[]"
        lock(pdf, "creators")
        assert book_authors.set_formats_authors(db, main, ["Qrei Zqshima"]) == [main.id]
        assert book_names(main) == ["Qrei Zqshima"] and book_names(pdf) == ["Qown Zqlocked"]
        db.rollback()


# --- one stem for every format ----------------------------------------------------------------------------------

def test_a_long_stem_is_cut_once_for_every_format():
    stem = "Zq " + "long name " * 40
    pdf, epub = dump_books.shared_name(stem, ".pdf", [".epub"]), dump_books.shared_name(stem, ".epub", [".pdf"])
    assert Path(pdf).stem == Path(epub).stem and len(epub.encode()) <= file_name_limit()
    assert dump_books.shared_name("Zq Short", ".pdf", [".epub"]) == "Zq Short.pdf"
    assert dump_books.shared_name("Zq: Short/Name", ".pdf", []) == "Zq - ShortName.pdf"


def test_a_plain_named_pair_keeps_the_leads_name_for_both(libs):  # noqa: F811
    """A lead whose name is no Anna's Archive or shop name: its stem for both formats (as before)."""
    with session_scope() as db:
        _books_lib(db, libs)
        folder = libs / "Dump" / "Books"
        e = bookfiles.make_epub(folder / "Qzed Zqauthor - Zq Plain Story.epub", "Zq Plain Story", ["Qzed Zqauthor"])
        p = folder / "Zq Plain Story (scan).pdf"
        Image.new("RGB", (300, 420), (200, 200, 200)).save(p, "PDF", title="Zq Plain Story", author="Qzed Zqauthor")
        cp, ce = import_file(db, p), import_file(db, e)
        assert dump_books.same_book_formats(ce, cp)
        ip, ie = organizer.propose(db, cp), organizer.propose(db, ce)
        db.flush()
        assert Path(ip.dest_path).stem == Path(ie.dest_path).stem == "Qzed Zqauthor - Zq Plain Story"
        db.rollback()


# --- a shouted publisher cleaned at input -----------------------------------------------------------------------

def test_a_shouted_publisher_that_lost_its_legal_form_is_calmed(libs):  # noqa: F811
    raw = "ZQPRESS S.A., ul. Zqowa 1c, 00-100 ZQMIASTO, tel.: 00 765 43 21"
    assert clean_name(raw) == "Zqpress"
    assert clean_name("ZQPUBCO SA") == "Zqpubco"
    assert clean_name("ZQAJALT") == "ZQAJALT"  # came clean: as written
    with session_scope() as db:
        assert canonical(db, raw, book=True) == "Zqpress"
        db.rollback()


def test_the_pass_takes_a_calm_spelling_of_a_shouted_name(libs):  # noqa: F811
    assert publisher_names.display_name(Counter({"ZQPRESS": 3, "Zqpress": 1})) == "Zqpress"
    assert publisher_names.display_name(Counter({"ZQPRESS S.A., ul. Zqowa 1": 1})) == "Zqpress"
    assert publisher_names.display_name(Counter({"ZQAJALT": 2})) == "ZQAJALT"
    with session_scope() as db:
        books_lib = _books_lib(db, libs)
        ids = []
        for i, name in enumerate(["ZQCALMPRESS", "ZQCALMPRESS", "ZQLONEACRO"]):
            c = Comic(path=str(Path(books_lib.path) / f"zqcalm-{i}.epub"), library_id=books_lib.id,
                      file_name=f"zqcalm-{i}.epub", file_ext=".epub", format="book", title=f"Zqcalm {i}",
                      publisher_name=name)
            db.add(c)
            db.flush()
            ids.append(c.id)
        db.add(Publisher(name="Zqcalmpress"))  # the library's calm spelling (a comic's or an earlier merge)
        db.flush()
        groups = publisher_names.groups(db)
        assert groups[publisher_names.key_of("ZQCALMPRESS")].display == "Zqcalmpress"
        assert groups[publisher_names.key_of("ZQLONEACRO")].display == "ZQLONEACRO"  # nothing calm known: as is
        db.rollback()


# --- a multi-language EPUB with a Polish body -------------------------------------------------------------------

PL_BODY = [  # made-up magazine prose, 417 words (from_book_text needs BOOK_MIN_WORDS = 300)
    ('Kiedy pierwszy raz uruchomiłem domowy serwer, wydawało mi się, że wystarczy podłączyć dysk, '
     'zainstalować system i zapomnieć o całej sprawie. Rzeczywistość okazała się znacznie ciekawsza. '
     'Już po tygodniu zauważyłem, że wentylator pracuje głośniej niż zwykle, a dioda dysku miga nawet '
     'w środku nocy, gdy nikt w domu nie korzysta z sieci. Zacząłem więc szukać przyczyny i tak '
     'trafiłem na temat, który opisujemy w tym numerze.'),
    ('Najczęstszym winowajcą okazują się zadania uruchamiane w tle. Program do kopii zapasowych '
     'sprawdza pliki co godzinę, indeksator zdjęć przegląda katalogi, a aplikacja do filmów pobiera '
     'okładki i opisy. Każde z tych narzędzi z osobna jest niewinne, ale razem potrafią nie dać dyskom'
     ' ani chwili odpoczynku. Warto więc zajrzeć do ustawień i sprawdzić, które z nich naprawdę muszą '
     'działać tak często.'),
    ('Drugim krokiem jest przyjrzenie się temu, gdzie trzymamy dane. Szybki dysk półprzewodnikowy '
     'świetnie nadaje się na pamięć podręczną i bazy danych, natomiast duże archiwum filmów czy zdjęć '
     'może spokojnie leżeć na zwykłych talerzowych dyskach, które przez większość dnia będą uśpione. '
     'Taki podział wymaga odrobiny planowania, ale zwraca się w postaci niższych rachunków za prąd i '
     'cichszej pracy całego urządzenia.'),
    ('Nie można też zapominać o kopiach zapasowych. Wielu czytelników pisze do nas, że ich serwer ma '
     'przecież dwa dyski połączone w lustro, więc kopia nie jest potrzebna. To niestety częsty błąd. '
     'Lustro chroni przed awarią jednego dysku, ale nie przed przypadkowym usunięciem plików, '
     'złośliwym oprogramowaniem czy pożarem. Prawdziwa kopia powinna znajdować się na osobnym nośniku,'
     ' najlepiej w innym miejscu niż sam serwer.'),
    ('W dalszej części artykułu pokazujemy krok po kroku, jak przygotować prosty harmonogram zadań. '
     'Zaczynamy od spisania wszystkich usług, które działają na serwerze, oraz godzin, w których są '
     'najbardziej potrzebne. Następnie przesuwamy cięższe prace, takie jak sprawdzanie sum kontrolnych'
     ' czy porządkowanie katalogów, na wczesne godziny poranne. Dzięki temu w ciągu dnia dyski mogą '
     'odpoczywać, a wieczorem, gdy oglądamy filmy, nic nie spowalnia odtwarzania.'),
    ('Na koniec kilka słów o monitorowaniu. Nie trzeba od razu instalować rozbudowanych paneli z '
     'wykresami. Często wystarczy krótki skrypt, który raz dziennie wyśle nam wiadomość z informacją o'
     ' temperaturze dysków, zajętym miejscu i ostatniej udanej kopii. Jeśli coś pójdzie nie tak, '
     'dowiemy się o tym od razu, a nie dopiero wtedy, gdy będzie za późno. Mamy nadzieję, że te '
     'wskazówki pomogą wam zbudować serwer, który będzie cichy, oszczędny i przede wszystkim '
     'bezpieczny dla waszych danych.'),
    ('W następnym numerze zajmiemy się sieciami bezprzewodowymi w domu. Opowiemy, jak dobrać router do'
     ' wielkości mieszkania, gdzie go ustawić i dlaczego czasem warto rozważyć kilka mniejszych '
     'punktów dostępowych zamiast jednego mocnego urządzenia w przedpokoju.'),
]


def test_a_polish_body_of_400_words_decides_a_multi_language_epub(libs):  # noqa: F811
    """Regression: an EPUB declaring de, en, pl with a Polish body was shown as German. Its body was below
    ``language.BOOK_MIN_WORDS`` (no verdict: the first declared language stays, as for any short book); a realistic
    body of 400+ words is read as Polish, in the Dump too."""
    import re

    words = re.findall(r"[a-ząćęłńóśźż']+", " ".join(PL_BODY).lower())
    assert len(words) >= 400 and language.from_book_text(" ".join(PL_BODY)) == "pl"
    short = " ".join(PL_BODY[:3])
    assert len(re.findall(r"[a-ząćęłńóśźż']+", short.lower())) < language.BOOK_MIN_WORDS
    assert language.from_book_text(short) is None  # the case above: too short for a verdict
    with session_scope() as db:
        folder = libs / "Dump" / "Books"
        path = bookfiles.make_epub(folder / "Zq Magazyn Domowy 12 (2024).epub", "Zq Magazyn Domowy 12", ["Zq Redakcja"],
                                   language=["de", "en", "pl"], texts=PL_BODY)
        info = books.read_book(path)
        assert info.text_language == "pl"
        comic = import_file(db, path)
        assert (comic.language, comic.language_source) == ("pl", "epub_text")
        few = bookfiles.make_epub(folder / "Zq Magazyn Domowy 13 (2024).epub", "Zq Magazyn Domowy 13", ["Zq Redakcja"],
                                  language=["de", "en", "pl"], texts=PL_BODY[:3])
        assert import_file(db, few).language == "de"
        db.rollback()
