"""Which of the ISBNs printed in a file are the book's own, judged page by page.

A file prints other books' numbers too: a publisher's adverts, a checklist, a bibliography. The words around them tell
(``app/data/isbn_words.json``, in several languages):

* an **imprint page** (copyright page, indicia) shows at least ``MIN_SIGNS`` kinds of its words (edition, printer, rights,
  library data ...), at most ``MAX_NUMBERS`` ISBNs and no advert words (or ``SURE_SIGNS`` kinds: "also available from us"
  below a real imprint). The page with the most kinds is the book's, then the first one: its ISBNs are the book's own;
* without an imprint page, the one ISBN of the pages that name a single number and no advert words (a back cover), if no
  advert page lists it too; not in a file with a long list of other books, where such a page is an advert as well;
* otherwise none: an unknown ISBN is better than another book's.

An ISBN of a boxed set, or of another volume when the page lists them all, is not the book's when its own is there, and
neither is the original's beside a translation's. The words beside a number tell a print ISBN from an e-book's
(``Own.editions``): the catalogues know the print ones far better.

``pages_of`` cuts a text without pages (a whole e-book in one document, the text of a MOBI) into the passages around its
ISBNs. Nothing here reads a file."""

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from . import data_lists
from .books import roman_or_int
from .isbn import area, occurrences

MIN_SIGNS = 3  # kinds of imprint words that make an imprint page
SURE_SIGNS = 4  # ... although it names other books as well
MAX_NUMBERS = 8  # more ISBNs than this: a list of books
PAGE = 6000  # characters of a page judged whole; a longer text is judged by its passages
BEFORE, AFTER = 2500, 1500  # characters of a passage before and after an ISBN: imprint pages often end with it
EBOOK, PRINT, SET = "ebook", "print", "set"
_RANK = {PRINT: 0, None: 1, EBOOK: 2}
_BESIDE = 32  # characters before an ISBN that may say which edition it is of


@dataclass(frozen=True)
class Own:
    """``isbns``: the book's own, its primary first, then print editions, then e-books. ``others``: seen on a page that
    sells other books. ``sure``: read from an imprint page. ``editions``: "print" or "ebook" where a word beside the
    number says so."""

    isbns: tuple[str, ...] = ()
    others: frozenset[str] = frozenset()
    sure: bool = False
    editions: dict[str, str] = field(default_factory=dict)

    def ranked(self) -> tuple[str, ...]:
        """``isbns`` by their use for a catalogue: print editions, unnamed ones, e-books."""
        return tuple(sorted(self.isbns, key=lambda isbn: _RANK[self.editions.get(isbn)]))


# --- the words ------------------------------------------------------------------------------------------------------

def _cjk(ch: str) -> bool:
    return ord(ch) >= 0x2E80  # no spaces between words there: a phrase is found inside a longer run


def _phrase(phrase: str) -> str:
    """One entry of the data file as a regular expression (its small notation: see the file's ``_about``)."""
    out = ""
    tokens = phrase.split()
    for i, token in enumerate(tokens):
        if token == "...":
            out += r"\s+(?:[\w'’-]+\s+){0,4}"
            continue
        parts = []
        for part in token.split("|"):
            word = part.strip("*")
            body = re.escape(word).replace(r"\#", r"[0-9]+(?:st|nd|rd|th|e|ème|\.|º|ª)?")
            first, last = word[0], word[-1]
            start = "" if part.startswith("*") or not (first.isalnum() or first == "#") or _cjk(first) else r"(?<!\w)"
            end = "" if part.endswith("*") or not last.isalnum() or _cjk(last) else r"(?!\w)"
            parts.append(start + body + (r"\w*" if part.endswith("*") and i + 1 < len(tokens) else "") + end)
        if i and tokens[i - 1] != "...":
            out += r"\s+" if token[0].isalnum() and tokens[i - 1][-1].isalnum() else r"\s*"
        out += f"(?:{'|'.join(parts)})"
    return out


def compiled(phrases) -> re.Pattern:
    return re.compile("|".join(_phrase(p) for p in phrases), re.IGNORECASE)


@lru_cache(maxsize=1)
def _words() -> tuple[tuple[re.Pattern, ...], re.Pattern, re.Pattern, tuple[tuple[str, re.Pattern], ...]]:
    lists = data_lists.shipped("isbn_words")
    return (tuple(compiled(p) for p in lists["signs"].values()), compiled(lists["adverts"]),
            compiled(lists["not_adverts"]),
            tuple((name, compiled(lists[key])) for name, key in ((SET, "sets"), (EBOOK, "ebook"), (PRINT, "print"))))


# --- volumes --------------------------------------------------------------------------------------------------------

_NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def volume_marks() -> str:
    """The words before a volume's number ("vol", "tom", "Bd") as an alternation; a dot may follow."""
    return "|".join(re.escape(w) for w in sorted(data_lists.shipped("isbn_words")["volume_marks"], key=len, reverse=True))


@lru_cache(maxsize=1)
def _volume() -> re.Pattern:
    number = rf"([0-9]{{1,3}}|[ivxl]{{1,6}}|{'|'.join(_NUMBER_WORDS[1:])})"
    return re.compile(rf"(?:(?<!\w)(?:{volume_marks()})\b\.?|#)\s{{0,3}}{number}(?:\s?[-–&,]\s?([0-9]{{1,3}}))?(?!\w)",
                      re.IGNORECASE)


def _value(text: str) -> int | None:
    text = text.lower()
    return _NUMBER_WORDS.index(text) if text in _NUMBER_WORDS else roman_or_int(text)


def volume_numbers(text: str | None) -> set[int]:
    """The volumes a title names: "Vol. 2", "Book Two", "t. II", "#3", "vol. 3-5"."""
    out: set[int] = set()
    for first, last in _volume().findall(unicodedata.normalize("NFC", (text or "")[:600])):
        low = _value(first)
        if low is not None:
            out |= set(range(low, int(last) + 1)) if last and low <= int(last) <= low + 50 else {low}
    return out


# --- one page -------------------------------------------------------------------------------------------------------

_BRACKET = re.compile(r"[\s.]{0,3}[(\[]([^)\]\n]{2,40})[)\]]")
_LAST_NUMBER = re.compile(r"[0-9]{3,}[0-9Xx\-\s]*|[|;\n]")


def _beside(text: str, start: int, end: int, floor: int) -> tuple[str | None, int | None, int]:
    """(the edition, the volume number, where they end) the words beside an ISBN name: the bracket after it ("978...
    (ebook)"), then the words before it since the last number ("Ebook ISBN 978...", "Vol. 2 ISBN 978..."), not before
    ``floor``, the end of the words that belong to the ISBN before."""
    bracket = _BRACKET.match(text, end, end + 60)
    after = bracket.group(1) if bracket else ""
    before = _LAST_NUMBER.split(text[max(floor, start - _BESIDE):start])[-1]
    edition = None
    for place in (after, before + text[start:end]):
        edition = edition or next((name for name, words in _words()[3] if words.search(place)), None)
    volumes = _volume().findall(f"{after} {before}")
    return edition, _value(volumes[-1][0]) if volumes else None, bracket.end() if bracket else end


@dataclass
class _Page:
    signs: int  # kinds of imprint words
    strong: bool  # an imprint page
    weak: bool  # no imprint, but nothing says that its one ISBN is another book's
    numbers: dict[str, tuple[str | None, int | None]]  # ISBN -> (edition, volume), in order of appearance


def _judge(text: str) -> _Page | None:
    found = occurrences(text)
    if not found:
        return None
    numbers: dict[str, tuple[str | None, int | None]] = {}
    floor = 0
    for start, end, isbn in found:
        edition, volume, floor = _beside(text, start, end, floor)
        known = numbers.get(isbn, (None, None))
        numbers[isbn] = (known[0] or edition, known[1] or volume)
    signs, adverts, not_adverts, _ = _words()
    count = sum(1 for words in signs if words.search(text)) + any(e == EBOOK for e, _ in numbers.values())
    advert = adverts.search(not_adverts.sub(" ", text)) is not None
    strong = count >= MIN_SIGNS and len(numbers) <= MAX_NUMBERS and not (advert and count < SURE_SIGNS)
    return _Page(count, strong, not strong and not advert and len(numbers) == 1, numbers)


def _of_this_book(numbers: dict[str, tuple[str | None, int | None]], volume: float | None) -> list[str]:
    """The ISBNs of an imprint page less a boxed set's, the other volumes' and the original's."""
    kept = [i for i, (edition, _) in numbers.items() if edition != SET] or list(numbers)
    listed = {n for i in kept if (n := numbers[i][1]) is not None}
    if len(listed) > 1:  # the page lists the volumes of the set: this one, else what names no volume, else the first
        mine = [i for i in kept if volume is not None and numbers[i][1] == volume]
        kept = mine or [i for i in kept if numbers[i][1] is None] or [i for i in kept if numbers[i][1] == min(listed)]
    # a translation names the original's ISBN too; not so for Japan, whose publishers print English books
    return [i for i in kept if area(i) not in ("en", "9784")] or kept


def own(texts, volume: float | None = None) -> Own:
    """The book's own ISBNs in the texts of its pages (in page order). ``volume``: the book's number in its series, for a
    page that lists the ISBNs of all volumes."""
    pages = [p for text in texts for passage in pages_of(text) if (p := _judge(passage)) is not None]
    if not pages:
        return Own()
    editions = {isbn: edition for p in pages for isbn, (edition, _) in p.numbers.items() if edition in (EBOOK, PRINT)}
    strong = [p for p in pages if p.strong]
    listed = {isbn for p in pages if not p.strong and not p.weak for isbn in p.numbers}
    if strong:
        best = max(strong, key=lambda p: p.signs)  # the first of the best
        mine = _of_this_book(best.numbers, volume)
    else:
        mine = list(dict.fromkeys(isbn for p in pages if p.weak for isbn in p.numbers if isbn not in listed))
        mine = mine if len(mine) == 1 and len(listed) <= MAX_NUMBERS else []
    rest = sorted(mine[1:], key=lambda isbn: _RANK[editions.get(isbn)])
    return Own(tuple(mine[:1] + rest), frozenset(listed.difference(mine)), bool(strong),
               {isbn: editions[isbn] for isbn in mine if isbn in editions})


def pages_of(text: str | None) -> list[str]:
    """The text itself when it is no longer than a page, else the passages around its ISBNs."""
    if not text:
        return []
    text = unicodedata.normalize("NFC", text)
    if len(text) <= PAGE:
        return [text]
    out: list[str] = []
    end = 0
    begin = None
    for start, stop, _ in occurrences(text):
        if begin is not None and start - BEFORE > end:
            out.append(text[begin:end])
            begin = None
        begin = max(end, start - BEFORE) if begin is None else begin
        end = min(len(text), stop + AFTER)
    if begin is not None:
        out.append(text[begin:end])
    return out
