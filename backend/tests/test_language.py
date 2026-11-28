import pytest

from app.services.language import from_name, from_publisher, from_text, normalize
from tests.test_trash_and_dump import libs  # noqa: F401,E402 (fixture)


@pytest.mark.parametrize("name, expected", [
    ("Batman 001 (2016) (PL).cbz", "pl"),
    ("Saga [ENG] Vol. 1.cbz", "en"),
    ("ワンピース 第1巻.cbz", "ja"),
    ("Tytus, Romek i A'Tomek - Księga I.cbz", "pl"),
    ("Spawn 300 (2019) (Digital).cbz", None),
    ("One Piece v01 (Polish).cbz", "pl"),
    ("Berserk v01 (raw).zip", "ja"),
])
def test_from_name(name, expected):
    assert from_name(name) == expected


def test_publisher_and_text():
    assert from_publisher("Egmont Polska") == "pl"
    assert from_publisher("Marvel") == "en"
    assert from_publisher("Unknown Studio") is None
    assert from_text("Nie wiem, co się stało. To jest już koniec, ale może jeszcze tak będzie.") == "pl"
    assert from_text("I don't know what you are doing here, but this is the end of the road for you.") == "en"
    assert from_text("ねえ、どうしたの?大丈夫だよ。早く行こう!") == "ja"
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
