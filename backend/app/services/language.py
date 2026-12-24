"""Language detection (en / pl / ja; other ISO 639-1 codes when a file or its name says them). The words it goes by are
``app/data/languages.json``.

``decide`` is the one order of the evidence, for the scan and for the review of stored values: the user's own choice,
the language an e-book declares (checked against its text), the verdict of the text, ComicInfo <LanguageISO>, a label
in the file's name or on its folders, a PDF's text layer, what an earlier reading found that cannot be read again (OCR,
the AI, a catalogue: from the sidecar or the row), and only then the folders' own names, the title, a Polish ISBN or
publisher. What is still unknown is read by OCR of two inner pages (``detect_language`` job); when that gives nothing
``guess`` looks at the book's other formats, an English publisher and the ISBN, and last comes the default language,
which counts as unknown everywhere (``known``): anything better replaces it.
"""

import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ROLE_ATTACHMENT, Comic
from . import data_lists, ocr
from .images import open_image
from .publisher_list import publisher_key, resolve
from .publisher_places import fold

DEFAULT = "default"  # ``language_source`` of the language assumed when nothing told it: not known
PUBLISHER, ISBN_GROUP = "publisher", "isbn_group"
WEAK = frozenset({DEFAULT, PUBLISHER, ISBN_GROUP})  # drawn from something else than the file's own words
FORMAT = "format"  # taken from another format of the book (services/language_corrections.py)
MANUAL = "manual"
# answers that looked at the book itself, or at a record of it
_CHECKED = frozenset({"epub_text", "mobi_text", "fb2_text", "pdf_text", "opf_text", "ocr", "ai", "isbn", FORMAT})

_MAX_NAME = 512  # characters of a file or folder name that are looked at
_PL_CHARS = re.compile(r"[ąćęłńśźżĄĆĘŁŃŚŹŻ]")
_KANA = re.compile(r"[぀-ヿ]")  # hiragana + katakana
_CJK = re.compile(r"[一-鿿]")
_HANGUL = re.compile(r"[가-힣]")
_LATIN = re.compile(r"[A-Za-zÀ-ž]")
_WORD = re.compile(r"[^\W\d_]+")
# letters neither Polish nor English has
_OTHER_LETTERS = frozenset("áàâäãåéèêëěíìîïňñöôõòúùûüůýčďřšťžçßœæøőűğşđ")


def _words() -> data_lists.LanguageWords:
    return data_lists.shipped("languages")


def normalize(code: str | None) -> str | None:
    if not code:
        return None
    c = code.strip().lower().replace("_", "-").split("-")[0]
    return _words().names.get(c, c if re.fullmatch(r"[a-z]{2}", c) else None)


def known(comic) -> bool:
    """A language read from the file, its name, a catalogue or the user; not the default the language job assumes for a
    file it could not tell."""
    return bool(getattr(comic, "language", None)) and getattr(comic, "language_source", None) != DEFAULT


# --- names --------------------------------------------------------------------------------------------------------

def _script(text: str) -> str | None:
    """"ja" / "zh" / "ko" for a text in that script. Kana are only Japanese; ideographs without them are Chinese or
    Japanese by the characters only one of the two uses, else not told."""
    kana, han = len(_KANA.findall(text)), len(_CJK.findall(text))
    if len(_HANGUL.findall(text)) > kana + han:
        return "ko"
    if kana and kana * 10 >= kana + han:
        return "ja"
    own = _words().characters
    found = [own[ch] for ch in text if ch in own]
    ja, zh = found.count("ja"), found.count("zh")
    return "ja" if ja > zh else "zh" if zh > ja else None


def _name_script(name: str) -> str | None:
    """The script of a name that is mostly in it: a few characters in a Latin title are a quoted word. Behind " -- "
    come the author and the publisher, often in Latin letters: those do not count."""
    signs = len(_KANA.findall(name)) + len(_CJK.findall(name)) + len(_HANGUL.findall(name))
    latin = len(_LATIN.findall(name.split(" -- ")[0]))
    return _script(name) if signs and (not latin or signs >= 2 and signs >= latin / 2) else None


_BRACKETS = re.compile(r"[\(\[\{]([^()\[\]{}]{2,60})[)\]}]")
_AFTER_NUMBER = re.compile(r"\d[)\]]?[\s._,-]{1,5}$")  # "012 ENG", "012 (2019) English"
_PHRASE_END = re.compile(r"[\s._]*(?:$|[\d()\[\]{},;#+–—-]|by\b)", re.I)
_SCENE = re.compile(r"(?=[A-Zi]*i)(?=(?:i*[A-Z]){3})[A-Zi]+")  # "POLiSH", the way release groups write
_COMICS = frozenset({"comic", "comics", "manga"})  # "Japanese manga" is a kind of comic, not a language


def _label(name: str) -> str | None:
    """The language a name is labelled with: in brackets ("(PL)", "[ENG]", "(Polish edition)"), after "transl.", before
    "edition", "ebook" or "scan" at the end of the name or in front of a number or a bracket, in the capitals of a
    release ("POLiSH"), or right after the issue's number ("Example 012 ENG"). A language in the middle of a title
    ("Learn Japanese in 30 Days", "The Spanish Garden") is what the book is about."""
    data = _words()
    for m in _BRACKETS.finditer(name):
        inside = [fold(w) for w in _WORD.findall(m.group(1))]
        langs = {data.names[w] for w in inside if w in data.names}
        if len(langs) == 1 and not re.search(r"\d", m.group(1)) \
                and all(w in data.names or _about_files(w) and w not in _COMICS for w in inside):
            return langs.pop()
    tokens = [(m, fold(m.group(0))) for m in _WORD.finditer(name)]
    for i, (m, word) in enumerate(tokens):
        lang = data.names.get(word)
        if lang is None or len(word) < 3 or word in data.in_brackets:
            continue
        if _SCENE.fullmatch(m.group(0)) or i and tokens[i - 1][1] in data.before:
            return lang
        following = [w for _m, w in tokens[i + 1:i + 5]]
        chain = next((n for n, w in enumerate(following) if w not in data.after and w not in _COMICS), len(following))
        said = [w for w in following[:chain] if w in data.after]
        end = tokens[i + chain][0].end() if said else m.end()
        if not _PHRASE_END.match(name, end):
            continue
        if said and not (lang == "ja" and _COMICS & set(following[:chain])):
            return lang
        if word not in data.own_words and (len(word) > 3 or m.group(0).isupper()) \
                and _AFTER_NUMBER.search(name, max(0, m.start() - 8), m.start()):
            return lang
    return None


def _letters(name: str) -> str | None:
    """The language of the title itself: Polish words for languages ("Kurs angielski") and Polish letters, unless the
    title is English and only a person's name in it is Polish. Behind " -- " come the author and the publisher."""
    words = _WORD.findall(name.split(" -- ")[0])
    data = _words()
    english = any(data.in_titles.get(w.lower()) == "en" for w in words)
    if not english and (own := next((data.own_words[f] for w in words if (f := fold(w)) in data.own_words), None)):
        return own
    polish = [w for w in words if _PL_CHARS.search(w)]
    if not polish or _foreign(words) or english and all(w[0].isupper() for w in polish):
        return None
    return "pl"


def _foreign(words: list[str]) -> bool:
    """More words with letters Polish does not have than words with Polish ones: another language. Below one word in
    twenty they are OCR noise or a borrowed word."""
    others = sum(not _OTHER_LETTERS.isdisjoint(w.lower()) for w in words)
    return others * 20 >= len(words) and others > sum(bool(_PL_CHARS.search(w)) for w in words)


def from_name(*names: str) -> str | None:
    """File names: a label ("(PL)", "[ENG]", "Example 012 GERMAN"), Japanese, Chinese or Korean script, Polish words
    and letters. A language the title is about says nothing."""
    for name in names:
        name = (name or "")[:_MAX_NAME]
        if name and (lang := _name_script(name) or _label(name) or _letters(name)):
            return lang
    return None


def _folder_label(name: str) -> str | None:
    """A folder named after a language, alone or with words for what is in it ("Polish", "EN", "Komiksy po polsku",
    "English Comics"). "IT" is computing, "Japanese Manga" is manga in any language."""
    data = _words()
    words = [fold(w) for w in _WORD.findall(name)]
    langs = {data.names[w] for w in words if w in data.names and w != "it"
             and (w not in data.in_brackets or len(w) > 3 or len(words) == 1 and len(w) == 2)}
    if len(langs) != 1 or "ja" in langs and _COMICS & set(words):
        return None
    return langs.pop() if all(w in data.names or _about_files(w) for w in words) else None


def _about_files(word: str) -> bool:
    data = _words()
    return word in data.media or word in data.before or word in data.after


def from_folders(folders: Iterable[str], library: str = "") -> str | None:
    """The language a file is sorted under: its folders, the nearest first, then the library's name, by a label like a
    file name's or a folder named after a language."""
    names = [name[:_MAX_NAME] for name in (*reversed(list(folders)), library)]
    return next((lang for name in names if (lang := _folder_label(name) or _label(name))), None)


def from_folder_titles(folders: Iterable[str]) -> str | None:
    """The language the folders are named in (a series, an author), the nearest first. A folder that only says what it
    holds ("Książki") is in the user's language, not the files'."""
    for folder in reversed(list(folders)):
        folder = folder[:_MAX_NAME]
        words = [fold(w) for w in _WORD.findall(folder)]
        if words and not all(_about_files(w) for w in words) and (lang := _name_script(folder) or _letters(folder)):
            return lang
    return None


def stale_label(name: str, language: str | None) -> bool:
    """A language once read from a name that still holds the word (or script, or letters) and is not read from it any
    more: a word of the title. A name without it was changed since (an accepted file gets a new one): not stale."""
    name = name[:_MAX_NAME]
    if not language or from_name(name) == language:
        return False
    return (any(_words().names.get(fold(w)) == language for w in _WORD.findall(name))
            or language == "ja" and bool(_KANA.search(name) or _CJK.search(name))
            or language == "pl" and bool(_PL_CHARS.search(name)))


# --- publisher and ISBN -------------------------------------------------------------------------------------------

def from_publisher(publisher: str | None) -> str | None:
    """The language of a publisher who prints in one: a Polish house (by the publisher list's country, the names and
    the words of languages.json). An English-language publisher is no evidence: a translation's metadata often names
    the original's (``guess``)."""
    if not publisher or not publisher.strip():
        return None
    data = _words()
    entry = resolve(publisher)
    if entry is not None and (lang := data.countries.get((entry.country or "").lower())):
        return lang
    if lang := next((data.publisher_words[f] for w in _WORD.findall(publisher[:255])
                     if (f := fold(w)) in data.publisher_words), None):
        return lang
    return _listed_publisher(publisher, "pl")


@lru_cache(maxsize=1)
def _publisher_languages() -> dict[str, str]:
    return {publisher_key(name): lang for name, lang in _words().publishers.items()}


def _listed_publisher(publisher: str | None, language: str) -> str | None:
    return language if _publisher_languages().get(publisher_key(publisher)) == language else None


def from_isbn(isbn: str | None, *, sure: bool = True) -> str | None:
    """The language of an ISBN's group when nearly all books of the group are in it (978-83); ``sure=False``: the
    English groups too, only a guess (translations carry the ISBN of the original)."""
    isbn = re.sub(r"[\s-]", "", isbn or "")
    if len(isbn) != 13 or not isbn.startswith("978"):
        return None
    data = _words()
    groups = data.isbn_groups if sure else data.isbn_groups | data.isbn_guess
    return next((lang for group, lang in groups.items() if isbn.startswith(group, 3)), None)


# --- text ---------------------------------------------------------------------------------------------------------

def from_text(text: str) -> str | None:
    """Language of a text sample (PDF text layer, OCR output). Leans to English: most comics in a
    collection are English, and OCR of comic lettering is noisy, so Polish needs real Polish words
    and a clear lead (stray diacritics from the Polish OCR model are not enough)."""
    if not text:
        return None
    kana, cjk = len(_KANA.findall(text)), len(_CJK.findall(text))
    latin = len(_LATIN.findall(text))
    if kana >= 10 or (kana + cjk >= 20 and kana + cjk > latin / 4):
        return _script(text)
    words = re.findall(r"[a-ząćęłńóśźż']+", text.lower())
    if len(words) < 8:
        return None
    common = _words().common
    pl_words = sum(1 for w in words if w in common["pl"])
    # whole words with Polish letters (">= 3 letters"), not single noisy characters
    pl_letter_words = sum(1 for w in words if len(w) >= 3 and _PL_CHARS.search(w))
    pl = pl_words + pl_letter_words
    en = sum(1 for w in words if w in common["en"])
    if pl_words >= 2 and pl >= 4 and pl > 2 * en:
        return "pl" if not _foreign(_WORD.findall(text)) else None  # Czech, Slovak, Croatian share small words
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
    latin = len(_LATIN.findall(text))
    if kana >= 200 and kana > latin:
        return "ja"
    words = book_words(text)
    if len(words) < BOOK_MIN_WORDS:
        return None
    common = _words().common
    pl = sum(1 for w in words if w in common["pl"] or (len(w) >= 3 and _PL_CHARS.search(w)))
    en = sum(1 for w in words if w in common["en"])
    if pl >= _BOOK_PL_SHARE * len(words) and pl > _BOOK_LEAD * en:
        return "pl" if not _foreign(_WORD.findall(text)) else None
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


# --- the order ----------------------------------------------------------------------------------------------------

Found = tuple[str, str | None]  # language, ``language_source`` (None: a row that does not say)


def decide(*, declared: Iterable[str | None] = (), kind: str = "file", text: str | None = None,
           comicinfo: str | None = None, name: str = "", folders: Iterable[str] = (), library: str = "",
           pdf_text: str = "", title: str | None = None, isbn: str | None = None, publisher: str | None = None,
           earlier: Iterable[tuple[str | None, str | None]] = ()) -> Found | None:
    """The language of a file by everything known about it (the order: see the module's text), None when nothing says.

    ``declared`` and ``text``: an e-book's metadata and the verdict of its body, ``kind`` what they were read from
    ("epub"), ``title`` the title found in it; ``earlier``: (language, source) of the sidecar and of the row, the
    better one first. An earlier value is never lost for want of better evidence, but a guess ("default", "publisher")
    is no evidence, and one read from the name is dropped when the name is read differently today."""
    before = [(lang, source) for code, source in earlier if (lang := normalize(code))]
    folders = [f for f in folders if fold(f) != fold(name)]  # named after the file: a title, no label
    if by_hand := next((e for e in before if e[1] == MANUAL), None):
        return by_hand
    chosen, by_text = declared_choice([d for d in declared if d], text)
    drawn = _drawn(title, isbn, publisher)
    if chosen == "en" and not text:  # what tools write when nobody chose a language, and no text to check it
        if better := next((e for e in before if e[1] in _CHECKED), drawn):
            return better
    if chosen or text:
        return (chosen, kind) if chosen and not by_text else (text, f"{kind}_text")
    for value, source in ((normalize(comicinfo), "comicinfo"), (from_name(name), "filename"),
                          (from_folders(folders, library), "folder"), (from_text(pdf_text), "pdf_text")):
        if value:
            return value, source
    fresh = [(lang, source) for lang, source in before
             if source not in WEAK and not (source == "filename" and stale_label(name, lang))]
    if fresh:
        return fresh[0]
    if lang := from_folder_titles(folders):
        return lang, "folder"
    return drawn or next((e for e in before if e[1] in WEAK), None)


def _drawn(title: str | None, isbn: str | None, publisher: str | None) -> Found | None:
    """Evidence for a language other than English: a title in Polish letters, a Polish ISBN, a Polish publisher."""
    for lang, source in ((_letters((title or "")[:_MAX_NAME]), "title"), (from_isbn(isbn), ISBN_GROUP),
                         (from_publisher(publisher), PUBLISHER)):
        if lang:
            return lang, source
    return None


def guess(db: Session, comic: Comic) -> Found | None:
    """What is left when the pages were read by OCR and told nothing: the language of the book's other formats, else an
    English-language publisher or an English ISBN. Better than the default language, never over anything else."""
    if found := _other_format(db, comic):
        return found
    if lang := _listed_publisher(comic.publisher_name, "en"):
        return lang, PUBLISHER
    if lang := from_isbn(comic.isbn, sure=False):
        return lang, ISBN_GROUP
    return None


def _other_format(db: Session, comic: Comic) -> Found | None:
    """The language another format of the same book has (one book is in one language), the best known one."""
    book = comic.book_id or comic.id
    others = [c for c in db.scalars(select(Comic).where((Comic.id == book) | (Comic.book_id == book),
                                                        Comic.id != comic.id, Comic.trashed.is_(False),
                                                        Comic.file_role != ROLE_ATTACHMENT).order_by(Comic.id))
              if known(c)]
    best = min(others, key=lambda c: c.language_source in WEAK, default=None)
    return (best.language, best.language_source) if best is not None else None


def replaceable(comic: Comic) -> bool:
    """A catalogue's language may be written: none known yet, only drawn from the publisher or the ISBN, or read from a
    word of the title (``stale_label``)."""
    return not known(comic) or comic.language_source in WEAK or comic.language_source == "filename" \
        and stale_label(Path(comic.file_name or "").stem, comic.language)


# --- OCR -----------------------------------------------------------------------------------

def _tesseract(image_path: Path, args: list[str], timeout: int = 90) -> str:
    return ocr.text(str(image_path), args, timeout)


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
    confidently read words, their mean confidence, the kana among them (``kana``) and among all it read
    (``any_kana``), and the Latin letters the same pass read."""
    sure = total = latin = kana = any_kana = 0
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
            any_kana += len(_KANA.findall(word))
            conf_sum += conf * n
            if conf >= _JA_WORD_CONF:
                sure += n
                kana += len(_KANA.findall(word))
    return {"sure": sure, "total": total, "mean": conf_sum / total if total else 0.0, "latin": latin,
            "kana": kana, "any_kana": any_kana}


def _sure_reading(r: dict) -> bool:
    return r["sure"] >= _JA_MIN_CHARS and r["mean"] >= _JA_MEAN_CONF and r["latin"] < r["total"]


def is_japanese_reading(r: dict) -> bool:
    """Ideographs without kana are Chinese: Japanese prose is about half kana."""
    return _sure_reading(r) and r["kana"] * 10 >= r["sure"]


def _latin_page(text: str) -> bool:
    return len(re.findall(r"[A-Za-z]", text)) >= _LATIN_PAGE or from_text(text) in ("en", "pl")


def _osd_script(osd: str, reading: dict | None) -> str | None:
    """"ja" for a confident Japanese script. "Han" (ideographs) is Japanese too, often vertical text the Japanese model
    cannot read, unless that model did read ideographs and no kana: "zh"."""
    script = re.search(r"Script:\s*(\w+)", osd)
    conf = re.search(r"Script confidence:\s*([\d.]+)", osd)
    if not (script and script.group(1) in _JA_SCRIPTS and conf and float(conf.group(1)) >= 2.0):
        return None
    chinese = script.group(1) == "Han" and reading is not None and reading["total"] >= _JA_MIN_CHARS \
        and reading["any_kana"] * 10 < reading["total"]
    return "zh" if chinese else "ja"


def from_page_images(pages: list[bytes]) -> str | None:
    """OCR a couple of inner pages and vote. A page is a Latin page when the Latin OCR finds enough letters or
    English/Polish words. Otherwise it is Japanese only on real evidence: confidently read Japanese words from the
    Japanese model (``is_japanese_reading``), or a confident Japanese script from the script detector that the
    Japanese model does not contradict by reading Latin letters (0.41: sparse English lettering and sound effects
    gave stray low-confidence kana and made English comics Japanese). Ideographs without kana are no Japanese page
    (``_osd_script``). Japanese wins only with more votes than the Latin pages. Polish vs English then comes from
    letters and common words (``from_text``). None = not sure (the caller may assume a default)."""
    langs = installed_langs()
    if not langs:
        return None
    latin_langs = "+".join(code for code in ("eng", "pol") if code in langs) or "eng"
    collected: list[str] = []
    votes = {"ja": 0, "zh": 0}
    latin_pages = 0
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
            script, reading = None, None
            if "jpn" in langs:
                reading = japanese_reading(_tesseract(path, ["-l", "jpn", "--psm", "3", "tsv"]))
                script = "ja" if is_japanese_reading(reading) else None
            if script is None and "osd" in langs and (reading is None or reading["latin"] <= reading["total"]):
                script = _osd_script(_tesseract(path, ["--psm", "0"]), reading)
            if script:
                votes[script] += 1
            else:
                collected.append(text)
    best = max(votes, key=votes.get)
    if votes[best] > latin_pages:
        return best
    lang = from_text("\n".join(collected))
    return lang if lang in ("en", "pl") else None  # Latin-model text never decides Japanese
