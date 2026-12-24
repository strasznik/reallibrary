import pytest

from app.services import language
from app.services.language import decide, from_folders, from_isbn, from_name, from_publisher, from_text, normalize
from tests.test_trash_and_dump import libs  # noqa: F401,E402 (fixture)


@pytest.mark.parametrize("name, expected", [
    ("Batman 001 (2016) (PL).cbz", "pl"),
    ("Saga [ENG] Vol. 1.cbz", "en"),
    ("ワンピース 第1巻.cbz", "ja"),
    ("Tytus, Romek i A'Tomek - Księga I.cbz", "pl"),
    ("Spawn 300 (2019) (Digital).cbz", None),
    ("One Piece v01 (Polish).cbz", "pl"),
    ("Berserk v01 (raw).zip", "ja"),
    # labels: in brackets, before "edition" and the like, a release's capitals, right after the issue's number
    ("Star Wardens 01 PL.POLiSH.Comic.eBook", "pl"),
    ("STAR.WARDENS.05.JAN.TRANSL.POLISH.Comics.eBook.GROUP", "pl"),
    ("Star.Wardens.04.GERMAN.Comic.eBook-GRP", "de"),
    ("Les Gardiens T03 FRENCH CBZ-GRP", "fr"),
    ("Star Wardens 012 ENG", "en"),
    ("Star Wardens 012 (2019) English (Digital)", "en"),
    ("Guardianes 05 Spanish edition", "es"),
    ("Pan Tomek - Polish folk tales (English edition)", "en"),
    ("Zolw i zajac - English version", "en"),
    ("Star Wardens (wydanie polskie)", "pl"),
    ("I Guardiani 05 (ITA)", "it"),
    # a language the title is about
    ("Learn Japanese in 30 Days", None),
    ("The Spanish Garden - A Novel", None),
    ("The English Teacher 2014", None),
    ("History of the English Language, 3rd ed", None),
    ("The French Revolution - 1789", None),
    ("Polish Your Prose - A Style Guide", None),
    ("POLISH COOKING", None),
    ("Handbook of Spanish Translation", None),
    ("Spa Weekend 02", None),
    ("Ang and the Dragon 01", None),
    ("Pol and Pip 03 (2012)", None),
    ("It Came at Night (1987)", None),
    ("Star Wardens [ENG+PL]", None),  # two languages: not told
    ("The Smiling Fox (French comics)", None),  # a kind of comic
    # Polish words for languages and Polish letters are of a Polish title
    ("gramatyka_angielska_angielski_dla_kazdego", "pl"),
    ("Kurs japonski dla poczatkujacych", "pl"),
    ("Niemiecki od zera", "pl"),
    ("Lista_zakupow_po_polsku", "pl"),
    ("Kapitan and Lobo - Ten Głupi Wał", "pl"),
    ("Śliwiński - The Art Album", None),  # an English title, a Polish person
    ("Ježek a jeho přátelé z Ćwikova", None),  # letters Polish does not have
    # scripts
    ("星の番人 第03巻", "ja"),
    ("巨星 第1巻", "ja"),
    ("星际侠盗 第03册", "zh"),  # ideographs only Chinese has
    ("星際戰士 03", "zh"),
    ("星人 03", None),  # both languages write it so
    ("별의 수호자 03", "ko"),
    ("Izakaya Nights = 居酒屋 - the pub cookbook", None),  # a word quoted in an English title
    ("東京夜話集 -- Jan Example -- 2021 -- インプレス -- 97", "ja"),
])
def test_from_name(name, expected):
    assert from_name(name) == expected


@pytest.mark.parametrize("folders, library, expected", [
    (["Star Wardens"], "Comics", None),
    (["Polish", "Star Wardens"], "Comics", "pl"),
    (["EN", "Star Wardens"], "Komiksy", "en"),
    (["Komiksy po polsku"], "Comics", "pl"),
    (["English Comics", "Star Wardens (PL)"], "Comics", "pl"),  # the nearest folder first
    (["IT", "Python"], "Books", None),  # computing
    (["Japanese Manga"], "Manga", None),  # in any language
    (["Japonskie"], "Manga", "ja"),
    (["Angielskie"], "Książki", "en"),  # sorted by the user: the files' language, not the word's
    (["Książki", "Magazyny"], "Książki", None),  # the user's words for what is in it
    (["Learn Japanese"], "Books", None),
    (["Star Wardens"], "Polish comics", "pl"),
    (["Star Wardens"], "Półka", None),
])
def test_from_folders(folders, library, expected):
    assert from_folders(folders, library) == expected


@pytest.mark.parametrize("folders, expected", [
    (["Books", "Jan Żółciński", "Star Wardens"], "pl"),
    (["Żółte noce", "Książki"], "pl"),  # the user's word for what is in it
    (["Learn Japanese", "Raw"], None),
    (["星の番人", "Vol 1"], "ja"),
])
def test_from_folder_titles(folders, expected):
    assert language.from_folder_titles(folders) == expected


def test_a_long_name_is_read_in_linear_time():
    import time

    start = time.monotonic()
    for piece in ("(", "12 ENG ", "polish edition ", " -- ", "_.", "ą", "語"):
        from_name(piece * 50_000)
        from_folders([piece * 50_000], piece * 50_000)
        language.from_folder_titles([piece * 50_000])
    assert time.monotonic() - start < 2


def test_publisher_and_text():
    assert from_publisher("Egmont Polska") == "pl"
    assert from_publisher("Marvel") is None  # often the original's publisher of a translation: only a last guess
    assert from_publisher("Unknown Studio") is None and from_publisher("") is None and from_publisher(" - ") is None
    assert from_publisher("Zqexample Polska Sp. z o.o.") == "pl"
    assert from_publisher("Wydawnictwo Helion S.A.") == "pl"  # the publisher list's country
    assert from_text("Nie wiem, co się stało. To jest już koniec, ale może jeszcze tak będzie.") == "pl"
    assert from_text("I don't know what you are doing here, but this is the end of the road for you.") == "en"
    assert from_text("ねえ、どうしたの?大丈夫だよ。早く行こう!") == "ja"
    assert from_isbn("9788300000000") == "pl" and from_isbn("978-83-00-00000-0") == "pl"
    assert from_isbn("9780000000000") is None and from_isbn("9780000000000", sure=False) == "en"
    assert from_isbn("9791200000000") is None and from_isbn("8300000000") is None and from_isbn(None) is None
    assert normalize("pol") == "pl" and normalize("en-US") == "en" and normalize("") is None


def test_unsure_ocr_falls_back_to_the_default_language(monkeypatch, libs):  # noqa: F811
    from app import jobs, settings_store
    from app.db import session_scope
    from app.models import Comic
    from app.services import language, pages
    from tests.test_trash_and_dump import import_file, make_cbz

    path = make_cbz(libs / "Comics" / "Lang" / "Quiet Pages 001.cbz")
    monkeypatch.setattr(language, "from_page_images", lambda _pages: None)  # OCR found too little text
    monkeypatch.setattr(pages, "read_pages_direct", lambda comic, picks, width: [(b"x", ".jpg") for _ in picks])

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *_a): raise AssertionError(_a)

    with session_scope() as db:
        comic = import_file(db, path)
        comic.language = None
        comic_id = comic.id
    out = jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [comic_id]})
    assert "assumed the default language for 1" in out
    with session_scope() as db:
        c = db.get(Comic, comic_id)
        assert (c.language, c.language_source) == ("en", "default")
        settings_store.set_setting(db, "default_language", "")
        c.language = None
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [comic_id]})
    with session_scope() as db:
        assert db.get(Comic, comic_id).language is None  # "leave unknown"
        settings_store.set_setting(db, "default_language", "en")


def test_noisy_ocr_of_english_lettering_is_not_polish():
    # noisy OCR output of English lettering (eng+pol model): a stray "co" and noisy "Ą"/"ł"
    text = ("PERHAPS HE WAS T--\nTECHNICALLY, THAT'S WHY\nI SAID DE FACTO, MARA\nDEAR, STILL, ITS HARDLY\n"
            "A COINCIDENCE THAT Ą Ą ł CO THE MAYOR IS GOING ON THE RADIO OF HIS OWN WILL")
    assert from_text(text) == "en"


def test_polish_needs_real_polish_words():
    assert from_text("Nie wiem, co się dzieje, ale to jest bardzo dziwne. Gdzie jesteś? Już idę, poczekaj tylko chwilę.") == "pl"


NO_DIACRITICS = str.maketrans("ąćęłńóśźż", "acelnoszz")
OTHER = {  # made-up sentences in languages the word lists do not know
    "cs": "Kniha vypráví příběh mladého muže, který se vrací domů po válce. Na začátku nevíme, kdo je jeho otec, ale "
          "tím se vše mění. Od té doby je na cestách a po letech se vrací za svou rodinou.",
    "sk": "Kniha rozpráva príbeh mladého muža, ktorý sa vracia domov po vojne. Na začiatku nevieme, kto je jeho otec, "
          "ale tým sa všetko mení. Od tej doby je na cestách a po rokoch sa vracia za svojou rodinou.",
    "hr": "Knjiga govori o mladiću koji se vraća kući nakon rata. Na početku ne znamo tko je njegov otac, ali od tada "
          "je na putu i po gradu traži svoju obitelj za koju misli da je nema.",
    "nl": "Het boek vertelt het verhaal van een jonge man die na de oorlog naar huis komt. Het was een roman over "
          "vriendschap, en we weten niet wie zijn vader is. Hij was op weg naar de stad en we gaan mee.",
    "de": "Das Buch erzählt die Geschichte eines jungen Mannes, der nach dem Krieg nach Hause kommt. Am Anfang wissen "
          "wir nicht, wer sein Vater ist. Na ja, so ist es.",
}


def test_polish_without_its_letters_is_not_english():
    text = ("Ksiazka opowiada o mlodym czlowieku, ktory wraca do domu po wojnie. Nie wiemy, kim jest jego ojciec, ale "
            "wszystko sie zmienia, kiedy do miasta przychodzi list. To jest opowiesc o przyjazni, ktora przetrwa.")
    assert from_text(text) == "pl"
    assert from_text(f"{text} Rozdziaf II, Ogélny plan") == "pl"  # a letter OCR read wrong
    assert from_text("To ja. We dwoje na to tam czas był, do was to wraca.".translate(NO_DIACRITICS)) != "en"


@pytest.mark.parametrize("code", list(OTHER))
def test_a_neighbouring_language_is_not_polish_nor_english(code):
    assert from_text(OTHER[code]) is None
    assert language.from_book_text(OTHER[code] * 20) is None


def test_chinese_text_is_not_japanese():
    assert from_text("他们说这个城市的夜晚很长,没有人知道为什么。我们从东边的门进去,看见一条龙在飞。") == "zh"
    assert from_text("彼らはこの街の夜がとても長いと言う。だれも理由を知らない。東の門から入ると竜が飛んでいた。") == "ja"
    reading = {"sure": 30, "total": 34, "mean": 88.0, "latin": 0}
    assert not language.is_japanese_reading(reading | {"kana": 1, "any_kana": 2})
    assert language.is_japanese_reading(reading | {"kana": 14, "any_kana": 16})
    osd = "Script: {}\nScript confidence: 4.1\n"
    assert language._osd_script(osd.format("Han"), reading | {"kana": 1, "any_kana": 2}) == "zh"
    empty = {"sure": 0, "total": 0, "mean": 0.0, "latin": 0, "kana": 0, "any_kana": 0}
    assert language._osd_script(osd.format("Han"), empty) == "ja"  # vertical text the model cannot read
    assert language._osd_script(osd.format("Japanese"), reading | {"kana": 0, "any_kana": 0}) == "ja"


PL_ISBN, EN_ISBN = "9788300000000", "9780000000000"


@pytest.mark.parametrize("evidence, expected", [
    ({}, None),
    # the user's choice before everything
    ({"declared": ["en"], "kind": "epub", "text": "pl", "earlier": [("de", "manual")]}, ("de", "manual")),
    # what an e-book declares, checked against its text
    ({"declared": ["en"], "kind": "epub", "text": "pl", "earlier": [("en", "default")]}, ("pl", "epub_text")),
    ({"declared": ["pl-PL"], "kind": "epub", "text": "pl"}, ("pl", "epub")),
    ({"declared": [None], "kind": "mobi", "text": "pl", "name": "Example 01 ENG"}, ("pl", "mobi_text")),
    ({"declared": ["en"], "kind": "mobi", "isbn": PL_ISBN}, ("pl", "isbn_group")),  # nobody chose that "en"
    ({"declared": ["en"], "kind": "mobi", "title": "Żółte noce"}, ("pl", "title")),
    ({"declared": ["en"], "kind": "mobi", "title": "Example", "publisher": "Egmont Polska"}, ("pl", "publisher")),
    ({"declared": ["en"], "kind": "mobi", "title": "The Art of Jan Żółciński"}, ("en", "mobi")),
    ({"declared": ["en"], "kind": "mobi", "earlier": [("pl", "format")]}, ("pl", "format")),
    ({"declared": ["en"], "kind": "mobi", "earlier": [("pl", "filename")]}, ("en", "mobi")),
    ({"declared": ["en"], "kind": "epub", "text": "en", "isbn": PL_ISBN, "title": "Żółte noce"}, ("en", "epub")),
    ({"declared": ["de"], "kind": "mobi", "isbn": PL_ISBN}, ("de", "mobi")),
    # what the file says before what was stored
    ({"comicinfo": "pl", "name": "Example 01 ENG"}, ("pl", "comicinfo")),
    ({"name": "Example 01 ENG", "folders": ["Polish"], "earlier": [("pl", "ocr")]}, ("en", "filename")),
    ({"name": "Example 01", "folders": ["Polish"], "earlier": [("en", "default")]}, ("pl", "folder")),
    ({"name": "Ja", "folders": ["Ja"]}, None),  # a folder with the file's own name is its title
    # what cannot be read again is kept, also over the name of an author's folder or a publisher
    ({"name": "Example 01", "folders": ["Jan Żółciński"], "earlier": [("en", "ocr")]}, ("en", "ocr")),
    ({"name": "Example 01", "folders": ["Jan Żółciński"], "earlier": [("en", "default")]}, ("pl", "folder")),
    ({"name": "Example 01", "earlier": [("en", "ocr")], "publisher": "Egmont Polska"}, ("en", "ocr")),
    ({"name": "Example 01", "earlier": [("en", "sidecar"), ("pl", "ocr")]}, ("en", "sidecar")),
    ({"name": "Example 01", "earlier": [(None, "sidecar"), ("pl", "ai")]}, ("pl", "ai")),
    ({"name": "Example 01", "earlier": [("pl", "filename")]}, ("pl", "filename")),  # the file was renamed since
    # ... but not a word of the title an older version took for a label
    ({"name": "Learn Japanese in 30 Days", "earlier": [("ja", "filename")]}, None),
    ({"name": "Learn Japanese in 30 Days", "earlier": [("ja", "filename"), ("en", "isbn")]}, ("en", "isbn")),
    # an assumed or guessed language gives way to a Polish ISBN or publisher, and is kept when there is nothing better
    ({"earlier": [("en", "default")], "isbn": PL_ISBN}, ("pl", "isbn_group")),
    ({"earlier": [("en", "default")], "publisher": "Egmont Polska"}, ("pl", "publisher")),
    ({"earlier": [("en", "ocr")], "title": "Żółte noce"}, ("en", "ocr")),
    ({"earlier": [("en", "default")], "publisher": "Marvel", "isbn": EN_ISBN}, ("en", "default")),
    ({"publisher": "Marvel", "isbn": EN_ISBN}, None),  # OCR reads it first
])
def test_the_order_of_the_evidence(evidence, expected):
    assert decide(**evidence) == expected


@pytest.mark.parametrize("n, fields, sibling, expected", [
    (1, {}, None, ("en", "default")),
    (2, {"publisher_name": "Marvel"}, None, ("en", "publisher")),
    (3, {"isbn": EN_ISBN}, None, ("en", "isbn_group")),
    (4, {"publisher_name": "Marvel"}, ("pl", "epub"), ("pl", "epub")),
    (5, {}, ("en", "default"), ("en", "default")),
])
def test_when_ocr_reads_nothing(monkeypatch, libs, n, fields, sibling, expected):  # noqa: F811
    from app import jobs
    from app.db import session_scope
    from app.models import Comic
    from app.services import pages
    from tests.test_trash_and_dump import import_file, make_cbz

    monkeypatch.setattr(language, "from_page_images", lambda _pages: None)
    monkeypatch.setattr(pages, "read_pages_direct", lambda comic, picks, width: [(b"x", ".jpg") for _ in picks])

    class Ctx:
        def update(self, **_kw): ...
        def fail_item(self, *_a): raise AssertionError(_a)

    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Lang" / f"Zqsilent{n} 001.cbz"))
        comic.language = comic.language_source = None
        for key, value in fields.items():
            setattr(comic, key, value)
        if sibling:
            other = import_file(db, make_cbz(libs / "Comics" / "Lang" / f"Zqsilent{n} 002.cbz"))
            other.book_id, other.file_role = comic.id, "format"
            other.language, other.language_source = sibling
        cid = comic.id
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.language, comic.language_source) == expected
        for other in db.query(Comic).filter(Comic.book_id == cid):
            other.book_id, other.file_role = None, ""


def test_a_sidecar_keeps_what_the_file_does_not_say(libs):  # noqa: F811
    """A sidecar's assumed language never hides what the file says; its OCR answer stays (no second OCR)."""
    import json

    from app.db import session_scope
    from app.services import sidecar
    from tests.test_trash_and_dump import import_file, make_cbz

    def side(path, language_, source, **more):
        sidecar.sidecar_path(path).write_text(json.dumps({"schema": sidecar.SCHEMA, "file": path.name,
                                                      "language": language_, "language_source": source, **more}))
        return path

    folder = libs / "Comics" / "Lang"
    with session_scope() as db:
        cases = (("Zqside 001 (PL).cbz", ("en", "default"), ("pl", "filename")),
                 ("Zqside 002.cbz", ("pl", "ocr"), ("pl", "ocr")),
                 ("Zqside 003 (ENG).cbz", ("pl", "manual"), ("pl", "manual")),
                 ("Zqside 004.cbz", ("en", "default"), ("en", "default")),
                 ("Zqside 005 - Learn Japanese Now.cbz", ("ja", "filename"), (None, None)))
        for name, stored, expected in cases:
            comic = import_file(db, side(make_cbz(folder / name), *stored))
            assert (comic.language, comic.language_source) == expected, name
        locked = import_file(db, side(make_cbz(folder / "Zqside 006 (ENG).cbz"), "de", "epub", locked_fields=["language"]))
        assert (locked.language, locked.language_source) == ("de", "manual")


def test_a_pdf_book_is_read_by_its_text(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import bookfiles

    from app.services.books import read_book

    line = "this is the story of a small town and the people\nwho live there, and you know that it is not the end\n"
    pdf = bookfiles.make_text_pdf(tmp_path / "Zqtext.pdf", ["title page"] + [line * 20] * 6)
    assert read_book(pdf).text_language == "en"
    assert read_book(bookfiles.make_text_pdf(tmp_path / "Zqshort.pdf", ["one", "two"])).text_language is None


def _book(db, libs, name: str, **fields):  # noqa: F811
    from sqlalchemy import select

    from app.models import Library
    from tests.test_trash_and_dump import import_file, make_cbz

    lib = db.scalar(select(Library).where(Library.kind == "book"))
    if lib is None:
        lib = Library(name="Books", path=str(libs / "Books"), kind="book")
        db.add(lib)
        db.flush()
    comic = import_file(db, make_cbz(libs / "Books" / name / f"{name}.cbz"))
    comic.language = comic.language_source = None
    for key, value in fields.items():
        setattr(comic, key, value)
    db.flush()
    return comic


@pytest.mark.parametrize("n, stored, after_ai, after_catalogue", [
    (1, (None, None), ("pl", "ai"), ("pl", "isbn")),
    (2, ("en", "default"), ("pl", "ai"), ("pl", "isbn")),
    (3, ("en", "publisher"), ("en", "publisher"), ("pl", "isbn")),
    (4, ("en", "epub"), ("en", "epub"), ("en", "epub")),
    (5, ("en", "manual"), ("en", "manual"), ("en", "manual")),
])
def test_an_assumed_language_is_open_to_better_sources(libs, n, stored, after_ai, after_catalogue):  # noqa: F811
    from app.db import session_scope
    from app.services import ai_fill, isbn_lookup
    from tests.test_ai_fill import _answer

    with session_scope() as db:
        book = _book(db, libs, f"Zqopen {n}", language=stored[0], language_source=stored[1])
        ai_fill.apply_book(book, _answer(language="pl"), "local")
        assert (book.language, book.language_source) == after_ai
        book.language, book.language_source = stored
        record = {"source": "openlibrary", "language": "pl"}
        isbn_lookup.apply(db, book, {"isbn": "", "records": {"openlibrary": record},
                                     "outcomes": {"openlibrary": "found"}})
        assert (book.language, book.language_source) == after_catalogue


def test_a_catalogue_corrects_a_word_of_the_title_taken_for_the_language(libs):  # noqa: F811
    from app.db import session_scope

    with session_scope() as db:
        book = _book(db, libs, "Learn Japanese Zqfast", language="ja", language_source="filename")
        assert language.replaceable(book)
        book.file_name = "Zqfast [JPN].cbz"
        assert not language.replaceable(book)


def test_formats_of_a_book_share_a_known_language_with_its_source(libs):  # noqa: F811
    from app.db import session_scope
    from app.services import ai_fill

    with session_scope() as db:
        book = _book(db, libs, "Zqformats One", language="pl", language_source="epub")
        other = _book(db, libs, "Zqformats Two", language="en", language_source="default", book_id=book.id,
                      file_role="format")
        ai_fill.share_with_formats(db, book)
        assert (other.language, other.language_source) == ("pl", "epub")
        book.language, book.language_source = "en", "default"  # an assumed one is not passed on
        ai_fill.share_with_formats(db, book)
        assert (other.language, other.language_source) == ("pl", "epub")
        other.book_id, other.file_role = None, ""
