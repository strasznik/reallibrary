"""0.41: language detection said "ja" for English comics with sparse lettering. The Japanese model reads Latin
lettering, sound effects, balloon outlines and hatching as stray kana at low confidence, and the old vote counted
any 10 kana as a Japanese page.

``fixtures/ocr_english_comics_ja_noise.json`` is a synthetic recording shaped like tesseract 5.5 output (Latin pass,
script detection, Japanese pass as text and as word list) of two inner pages of four English comics that the old
code called Japanese: invented lettering, with the stray-kana noise and the word boxes kept. It is replayed through
a fake tesseract, so these tests need no OCR. The page tests below run the real tesseract on two synthetic pages
(``fixtures/make_ocr_pages.py``) and are skipped without it."""

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.services import language
from app.services.language import from_page_images, from_text, is_japanese_reading, japanese_reading

FIXTURES = Path(__file__).parent / "fixtures"
ENGLISH = json.loads((FIXTURES / "ocr_english_comics_ja_noise.json").read_text(encoding="utf-8"))


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("L", (80, 120), 255).save(buf, "PNG")
    return buf.getvalue()


def _replay(monkeypatch, pages: list[dict]) -> str | None:
    """from_page_images with tesseract answering from the recorded outputs, page by page."""
    answers = iter(pages)
    current: dict = {}

    def fake(path, args, timeout=90):
        nonlocal current
        if "eng+pol" in args or "eng" in args:  # the first call for every page
            current = next(answers)
            return current["latin"]
        if args[:2] == ["--psm", "0"]:
            return current["osd"]
        if "jpn" in args:
            return current["jpn_tsv"] if "tsv" in args else current["jpn"]
        raise AssertionError(args)

    monkeypatch.setattr(language, "installed_langs", lambda: {"eng", "pol", "jpn", "osd"})
    monkeypatch.setattr(language, "_tesseract", fake)
    return from_page_images([_png() for _ in pages])


@pytest.mark.parametrize("comic", ENGLISH, ids=[c["comic"] for c in ENGLISH])
def test_recorded_english_pages_are_not_japanese(monkeypatch, comic):
    # the recording does reproduce the old misdetection: the Japanese pass gave 10+ kana on a page with little
    # Latin text, which the old vote counted as a Japanese page
    assert any(from_text(p["jpn"]) == "ja" and len([c for c in p["latin"] if c.isascii() and c.isalpha()]) < 60
               for p in comic["pages"])
    assert not any(is_japanese_reading(japanese_reading(p["jpn_tsv"])) for p in comic["pages"])
    assert _replay(monkeypatch, comic["pages"]) in ("en", None)


def test_sparse_english_reading_as_words_is_a_latin_page(monkeypatch):
    # fewer than 60 letters, but plain English words: English, not "unsure"
    comic = next(c for c in ENGLISH if "THE" in c["pages"][0]["latin"])
    assert _replay(monkeypatch, comic["pages"]) == "en"


def _tsv(words: list[tuple[str, float]]) -> str:
    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    rows = [f"5\t1\t1\t1\t1\t{i}\t0\t0\t10\t10\t{conf}\t{word}" for i, (word, conf) in enumerate(words, 1)]
    return "\n".join([head, "4\t1\t1\t1\t1\t0\t0\t0\t10\t10\t-1\t", *rows])


def test_japanese_reading_needs_confident_words():
    real = _tsv([("早く", 96), ("行こう", 93), ("まだ", 97), ("時間", 90), ("がある", 93)])
    assert is_japanese_reading(japanese_reading(real))
    stray = _tsv([("の", 91), ("の", 59), ("る", 31), ("ハ", 0), ("ルビ!", 0), ("ビワ", 36), ("と", 89), ("レビ!", 57),
                  ("し", 53), ("の", 87), ("の", 38), ("ゅ", 49), ("っ", 66)])
    assert not is_japanese_reading(japanese_reading(stray))
    # confident kana amid Latin words the same pass read: Latin lettering
    mixed = _tsv([("THE", 90), ("WHITE", 92), ("FOX!", 88), ("BEING", 91), ("CHASED", 90), ("の", 95), ("と", 95),
                  ("早く", 95), ("行こう", 95), ("まだ", 95)])
    assert not is_japanese_reading(japanese_reading(mixed))


def _osd(script: str, conf: float) -> str:
    return f"Page number: 0\nOrientation in degrees: 0\nScript: {script}\nScript confidence: {conf}\n"


def test_confident_japanese_script_still_counts_for_vertical_text(monkeypatch):
    # vertical raw manga: the Japanese model (horizontal) reads nothing, the script detector is sure
    page = {"latin": "", "osd": _osd("Japanese", 3.2), "jpn": "", "jpn_tsv": _tsv([])}
    assert _replay(monkeypatch, [page, page]) == "ja"
    # ...but not when the Japanese pass read Latin letters on the same page
    latin = {"latin": "4 Po\n", "osd": _osd("Japanese", 3.2), "jpn": "", "jpn_tsv": _tsv([("TOTRL", 60), ("RBSENCE", 50)])}
    assert _replay(monkeypatch, [latin, latin]) is None
    # a confident non-Japanese script ("Bengali" at 3.89 on an English page) is no evidence
    other = {"latin": "", "osd": _osd("Bengali", 3.9), "jpn": "", "jpn_tsv": _tsv([("の", 87), ("ど", 67)])}
    assert _replay(monkeypatch, [other]) is None


def test_one_latin_page_outvotes_one_unsure_page(monkeypatch):
    jp = {"latin": "", "osd": _osd("Japanese", 3.2), "jpn": "", "jpn_tsv": _tsv([])}
    en = {"latin": "I don't know what you are doing here, but this is the end of the road for you.", "osd": "",
          "jpn": "", "jpn_tsv": ""}
    assert _replay(monkeypatch, [jp, en]) == "en"


def _ocr_ready() -> bool:
    if not shutil.which("tesseract"):
        return False
    out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, check=False).stdout.split()
    return {"eng", "jpn"} <= set(out)


needs_ocr = pytest.mark.skipif(not _ocr_ready(), reason="tesseract with eng and jpn is not installed")


@needs_ocr
def test_page_with_kana_and_kanji_is_japanese():
    ja = (FIXTURES / "ocr_page_ja.png").read_bytes()
    assert from_page_images([ja]) == "ja"
    assert from_page_images([ja, (FIXTURES / "ocr_page_en_sfx.png").read_bytes()]) == "ja"


@needs_ocr
def test_latin_sound_effects_on_drawn_art_are_not_japanese():
    en = (FIXTURES / "ocr_page_en_sfx.png").read_bytes()
    assert from_page_images([en]) != "ja"
    assert from_page_images([en, en]) != "ja"
