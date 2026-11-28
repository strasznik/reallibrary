"""Language detection (en / pl / ja, other ISO 639-1 codes when given explicitly).

Cheapest evidence first: ComicInfo <LanguageISO>, the sidecar, words and
scripts in the file and folder names, the publisher, a PDF text layer — and
only for what is still unknown, OCR of two inner pages (``detect_language`` job).
"""

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .filename_parser import series_key
from .images import open_image

NAMES = {"en": "English", "pl": "Polish", "ja": "Japanese", "de": "German", "fr": "French", "es": "Spanish",
         "it": "Italian"}
ALIASES = {
    "en": "en", "eng": "en", "english": "en", "ang": "en", "angielski": "en",
    "pl": "pl", "pol": "pl", "polish": "pl", "polski": "pl", "polska": "pl", "polskie": "pl", "plk": "pl",
    "ja": "ja", "jp": "ja", "jpn": "ja", "japanese": "ja", "raw": "ja", "jap": "ja", "japonski": "ja",
    "de": "de", "ger": "de", "german": "de", "fr": "fr", "fre": "fr", "french": "fr",
    "es": "es", "spa": "es", "spanish": "es", "it": "it", "ita": "it", "italian": "it",
}
# tokens that are too ambiguous on their own (e.g. "it", "es") are only accepted in brackets
BRACKET_ONLY = {"it", "es", "de", "fr", "ja", "en", "jap", "raw"}

POLISH_PUBLISHERS = {
    "egmont", "egmont polska", "story house egmont", "mucha comics", "non stop comics", "kultura gniewu",
    "taurus media", "scream comics", "planeta komiksow", "timof", "timof comics", "waneko", "jpf",
    "japonica polonica fantastica", "studio jg", "hanami", "kotori", "dango", "egmont manga", "lost in time",
    "ongrys", "kboom", "elemental", "hachette polska", "wydawnictwo komiksowe",
}
JAPANESE_PUBLISHERS = {"shueisha", "shogakukan", "hakusensha", "akita shoten", "futabasha", "shonen gahosha",
                       "kodansha ltd", "kadokawa shoten", "square enix co"}
ENGLISH_PUBLISHERS = {
    "marvel", "dc", "dc comics", "image", "image comics", "dark horse", "dark horse comics", "idw", "idw publishing",
    "boom studios", "boom", "dynamite", "dynamite entertainment", "valiant", "oni press", "titan", "titan comics",
    "viz", "viz media", "yen press", "seven seas", "seven seas entertainment", "kodansha usa", "kodansha comics",
    "vertical", "tokyopop", "archie", "aftershock", "vault comics", "mad cave", "ahoy comics", "awa", "humanoids",
    "fantagraphics", "drawn and quarterly", "top shelf", "first second", "abrams comicarts",
}

_PL_CHARS = re.compile(r"[ąćęłńśźżĄĆĘŁŃŚŹŻ]")
_KANA = re.compile(r"[぀-ヿ]")  # hiragana + katakana
_CJK = re.compile(r"[一-鿿]")
_PL_WORDS = {"się", "nie", "jest", "że", "jak", "ale", "już", "mnie", "tak", "czy", "dla", "jestem", "tego", "może",
             "tylko", "teraz", "gdzie", "kiedy", "przez", "bardzo", "wszystko", "jeszcze", "ciebie", "mam", "co"}
_EN_WORDS = {"the", "you", "and", "is", "that", "what", "it's", "i'm", "don't", "this", "are", "we", "your", "with",
             "for", "have", "not", "was", "can", "they", "just", "there", "know", "here", "of", "to"}


def normalize(code: str | None) -> str | None:
    if not code:
        return None
    c = code.strip().lower().replace("_", "-").split("-")[0]
    return ALIASES.get(c, c if re.fullmatch(r"[a-z]{2}", c) else None)


def from_name(*names: str) -> str | None:
    """File/folder names: '(PL)', '[ENG]', 'Polish', japanese script, polish letters."""
    for name in names:
        if not name:
            continue
        if _KANA.search(name) or len(_CJK.findall(name)) >= 2:
            return "ja"
        for m in re.finditer(r"[\(\[\{]\s*([A-Za-z]{2,10})\s*[\)\]\}]", name):
            lang = ALIASES.get(m.group(1).lower())
            if lang:
                return lang
        for word in re.findall(r"[A-Za-z]+", name):
            w = word.lower()
            if w in ALIASES and w not in BRACKET_ONLY and len(w) >= 3:
                return ALIASES[w]
        if len(_PL_CHARS.findall(name)) >= 1:
            return "pl"
    return None


def from_publisher(publisher: str | None) -> str | None:
    if not publisher:
        return None
    key = re.sub(r"[^a-z0-9 ]", "", publisher.lower()).strip()
    key = re.sub(r"\s+", " ", key)
    if key in POLISH_PUBLISHERS or series_key(publisher) in {series_key(p) for p in POLISH_PUBLISHERS}:
        return "pl"
    if key in JAPANESE_PUBLISHERS:
        return "ja"
    if key in ENGLISH_PUBLISHERS or series_key(publisher) in {series_key(p) for p in ENGLISH_PUBLISHERS}:
        return "en"
    return None


def from_text(text: str) -> str | None:
    """Language of a text sample (PDF text layer, OCR output). Leans to English: most comics in a
    collection are English, and OCR of comic lettering is noisy, so Polish needs real Polish words
    and a clear lead (stray diacritics from the Polish OCR model are not enough)."""
    if not text:
        return None
    kana, cjk = len(_KANA.findall(text)), len(_CJK.findall(text))
    latin = len(re.findall(r"[A-Za-zÀ-ž]", text))
    if kana >= 10 or (kana + cjk >= 20 and kana + cjk > latin / 4):
        return "ja"
    words = re.findall(r"[a-ząćęłńóśźż']+", text.lower())
    if len(words) < 8:
        return None
    pl_words = sum(1 for w in words if w in _PL_WORDS)
    # whole words with Polish letters (">= 3 letters"), not single noisy characters
    pl_letter_words = sum(1 for w in words if len(w) >= 3 and _PL_CHARS.search(w))
    pl = pl_words + pl_letter_words
    en = sum(1 for w in words if w in _EN_WORDS)
    if pl_words >= 2 and pl >= 4 and pl > 2 * en:
        return "pl"
    if en >= 2 and en >= pl:
        return "en"
    return None


# 0.79: an e-book's body text (several chapters) against its declared language. Stricter than ``from_text``, which
# leans to English for noisy OCR: a book's verdict overrides metadata, so it needs a long sample and a clear share.
BOOK_MIN_WORDS = 300  # fewer words: no verdict (a short text says too little)
_BOOK_EN_SHARE = 0.08  # English function words in English prose: ~20-30 % of the words; in Polish or German ~1-2 %
_BOOK_PL_SHARE = 0.10  # Polish words (common ones + words with Polish letters): ~20-30 % in Polish prose
_BOOK_LEAD = 3  # the winner needs this many times the other's count


def book_words(text: str) -> list[str]:
    """The words ``from_book_text`` counts (lower case, Latin and Polish letters)."""
    return re.findall(r"[a-ząćęłńóśźż']+", (text or "").lower())


def from_book_text(text: str | None) -> str | None:
    """Language of an e-book's body sample, only when the text is clear about it (en / pl / ja); None otherwise,
    also for other languages (German, French, ...), which these word lists cannot tell apart."""
    if not text:
        return None
    kana = len(_KANA.findall(text))
    latin = len(re.findall(r"[A-Za-zÀ-ž]", text))
    if kana >= 200 and kana > latin:
        return "ja"
    words = book_words(text)
    if len(words) < BOOK_MIN_WORDS:
        return None
    pl = sum(1 for w in words if w in _PL_WORDS or (len(w) >= 3 and _PL_CHARS.search(w)))
    en = sum(1 for w in words if w in _EN_WORDS)
    if pl >= _BOOK_PL_SHARE * len(words) and pl > _BOOK_LEAD * en:
        return "pl"
    if en >= _BOOK_EN_SHARE * len(words) and en > _BOOK_LEAD * pl:
        return "en"
    return None


def declared_choice(declared: list[str] | None, text_lang: str | None) -> tuple[str | None, bool]:
    """0.79 (e.g. OPF ``de-DE, en-US, pl-PL`` on a Polish magazine must not be read as German): the language
    of an e-book from the languages its metadata declares and the verdict of its body text (``from_book_text``).
    Returns (language, from_text). Several declared: the text decides, else the first as before. One declared: the
    text only when it is confident and disagrees. None declared: (None, False), cheap evidence goes first."""
    langs = list(dict.fromkeys(x for x in (normalize(d) for d in declared or []) if x))
    if not langs:
        return None, False
    if text_lang and text_lang != langs[0]:
        return text_lang, True
    return langs[0], False


# --- OCR -----------------------------------------------------------------------------------

def _tesseract(image_path: Path, args: list[str], timeout: int = 90) -> str:
    try:
        res = subprocess.run(["tesseract", str(image_path), "stdout", *args], capture_output=True, timeout=timeout,
                             check=False)
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return res.stdout.decode("utf-8", "ignore")


def installed_langs() -> set[str]:
    if not shutil.which("tesseract"):
        return set()
    try:
        out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, timeout=20, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return set()
    return {line.strip() for line in out.stdout.decode().splitlines()[1:] if line.strip()}


# a page with this much Latin text, or Latin text that reads as English or Polish words, is a Latin-script page,
# whatever the script detector says
_LATIN_PAGE = 60
_JA_SCRIPTS = ("Japanese", "Han", "Hiragana", "Katakana")
# 0.41: the Japanese model reads Latin lettering, sound effects, balloon outlines and hatching as stray kana (mostly
# a lone "の" at 40-60 % confidence); counting those would make English comics Japanese. Real Japanese
# text comes as words read with high confidence, so the Japanese pass counts only characters of confidently read
# words, needs a high mean confidence over every word with a Japanese character, and fewer Latin letters than
# Japanese characters in its own reading.
_JA_CHAR = re.compile(r"[぀-ヿ一-鿿]")  # hiragana, katakana, CJK ideographs
_JA_WORD_CONF = 75  # a word read at least this sure is real text
_JA_MIN_CHARS = 8  # confidently read Japanese characters a page needs
_JA_MEAN_CONF = 70  # mean confidence (per character) over every word with a Japanese character


def japanese_reading(tsv: str) -> dict:
    """Japanese evidence in the Japanese model's word list (tesseract ``tsv`` output): Japanese characters in
    confidently read words, their mean confidence, and the Latin letters the same pass read."""
    sure = total = latin = 0
    conf_sum = 0.0
    for line in tsv.splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) < 12 or not cols[11].strip():
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        word = cols[11]
        latin += len(re.findall(r"[A-Za-z]", word))
        n = len(_JA_CHAR.findall(word))
        if n and conf >= 0:
            total += n
            conf_sum += conf * n
            if conf >= _JA_WORD_CONF:
                sure += n
    return {"sure": sure, "total": total, "mean": conf_sum / total if total else 0.0, "latin": latin}


def is_japanese_reading(r: dict) -> bool:
    return r["sure"] >= _JA_MIN_CHARS and r["mean"] >= _JA_MEAN_CONF and r["latin"] < r["total"]


def _latin_page(text: str) -> bool:
    return len(re.findall(r"[A-Za-z]", text)) >= _LATIN_PAGE or from_text(text) in ("en", "pl")


def _osd_japanese(osd: str) -> bool:
    script = re.search(r"Script:\s*(\w+)", osd)
    conf = re.search(r"Script confidence:\s*([\d.]+)", osd)
    return bool(script and script.group(1) in _JA_SCRIPTS and conf and float(conf.group(1)) >= 2.0)


def from_page_images(pages: list[bytes]) -> str | None:
    """OCR a couple of inner pages and vote. A page is a Latin page when the Latin OCR finds enough letters or
    English/Polish words. Otherwise it is Japanese only on real evidence: confidently read Japanese words from the
    Japanese model (``is_japanese_reading``), or a confident Japanese script from the script detector that the
    Japanese model does not contradict by reading Latin letters (0.41: sparse English lettering and sound effects
    gave stray low-confidence kana and made English comics Japanese). Japanese wins only with more votes than the
    Latin pages. Polish vs English then comes from letters and common words (``from_text``). None = not sure (the
    caller may assume a default)."""
    langs = installed_langs()
    if not langs:
        return None
    latin_langs = "+".join(code for code in ("eng", "pol") if code in langs) or "eng"
    collected: list[str] = []
    ja_votes = latin_pages = 0
    with tempfile.TemporaryDirectory() as tmp:
        for i, data in enumerate(pages):
            img = open_image(data).convert("L")
            if img.width < 1600:
                img = img.resize((1600, int(img.height * 1600 / img.width)))
            path = Path(tmp) / f"p{i}.png"
            img.save(path)
            text = _tesseract(path, ["-l", latin_langs, "--psm", "3"])
            if _latin_page(text):
                latin_pages += 1
                collected.append(text)
                continue
            japanese = False
            if "jpn" in langs:
                reading = japanese_reading(_tesseract(path, ["-l", "jpn", "--psm", "3", "tsv"]))
                japanese = is_japanese_reading(reading)
                if not japanese and "osd" in langs and reading["latin"] <= reading["total"]:
                    japanese = _osd_japanese(_tesseract(path, ["--psm", "0"]))
            elif "osd" in langs:
                japanese = _osd_japanese(_tesseract(path, ["--psm", "0"]))
            if japanese:
                ja_votes += 1
            else:
                collected.append(text)
    if ja_votes > latin_pages:
        return "ja"
    lang = from_text("\n".join(collected))
    return lang if lang != "ja" else None  # Latin-model text never decides Japanese
