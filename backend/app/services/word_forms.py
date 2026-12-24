"""Search by word forms: "Wyprawy różane" finds the book "Wyprawa różana" and the series "Kroniki wypraw różanych".

Inflected languages (Polish above all) change the ending of a word with its case and number, so the substring search
misses a title typed in another form. Here a word of the query matches a word of a name when both are the same after
folding (case, diacritics) or when they share a beginning of at least ``MIN_STEM`` letters and each differs from it
by at most ``MAX_ENDING`` letters (an ending: "wyprawy"/"wyprawa"). The beginning is most of the word (two thirds of
the longer one), or what follows it is a grammatical ending (``app/data/word_endings.json``: "różane"/"różanych"), so
"Deathlok" is no form of "death". Every word of the query must match. A word typed in full that only begins a longer word ("Batm" of "Batman") is the substring search's job, which
stays as it is (``api.library`` ORs both).

The test runs in SQLite as the function ``rl_forms(query_words, text)`` (registered on every connection by
``db._set_sqlite_pragmas``): a whole-table filter without moving rows into Python. Database only."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

MIN_STEM = 4
MAX_ENDING = 3
_WORD = re.compile(r"\w+", re.UNICODE)
_EXTRA = str.maketrans({"ł": "l", "Ł": "l", "ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "đ": "d"})


def fold(text: str) -> str:
    """Lower case without diacritics ("Różana Łąka" -> "rozana laka")."""
    text = (text or "").translate(_EXTRA)
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold()


def words(text: str | None) -> list[str]:
    return _WORD.findall(fold(text or ""))


def query_words(q: str | None) -> str:
    """The query as the SQL function takes it: its folded words of 2+ letters, space-separated ("" = no word test)."""
    return " ".join(w for w in words(q) if len(w) >= 2)


@lru_cache(maxsize=1)
def _endings() -> frozenset[str]:
    from .data_lists import merged

    return frozenset(merged("word_endings"))


def word_match(a: str, b: str) -> bool:
    """Two folded words are forms of one word: equal, or a common beginning of MIN_STEM+ letters and short endings."""
    if a == b:
        return True
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    if n < MIN_STEM or len(a) - n > MAX_ENDING or len(b) - n > MAX_ENDING:
        return False
    return 3 * n >= 2 * max(len(a), len(b)) or all(len(end) < MAX_ENDING or end in _endings() for end in (a[n:], b[n:]))


@lru_cache(maxsize=65536)
def _text_words(text: str) -> tuple[str, ...]:
    return tuple(words(text))


def matches(qwords: str, text: str | None) -> bool:
    """Every word of ``qwords`` (``query_words``) has a form among the words of ``text``."""
    if not qwords or not text:
        return False
    have = _text_words(text)
    return all(any(word_match(q, w) for w in have) for q in qwords.split())


def sql_forms(qwords: str | None, text: str | None) -> int:
    """``rl_forms`` in SQLite: 1 when ``text`` holds a form of every query word."""
    return 1 if matches(qwords or "", text) else 0
