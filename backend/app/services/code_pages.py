"""Texts of audio tags written in one code page and read as another ("Rozdzia³" for "Rozdział").

An ID3 tag marked "Latin-1" often holds the bytes of the code page of the computer it was written on (Windows-1250,
ISO 8859-2, Windows-1251) or plain UTF-8. ``repair`` looks at all texts of one audiobook together, because one tagger
wrote them: a sign that never stands inside a word ("³" in "Jaros³aw") in one title is the evidence for the others, whose
own letters alone would prove nothing ("Legêdy" could be a French word).

A text is only changed on evidence, and only when every character above ASCII becomes a letter of that region or
ordinary punctuation; "Woody®", "word¹", "m³", "10 £", "¿Qué tal?" and every proper Unicode text stay as they are. The
function compares and decodes, it reads no file and no database.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_POLISH = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
_CENTRAL = _POLISH | set("áčďéěíňřšťúůýžÁČĎÉĚÍŇŘŠŤÚŮÝŽäöüÄÖÜßőűŐŰâăîșțşţĂÂÎŞŢľĺŕĽĹŔôÔ")
_PUNCTUATION = set("„”“’‘–—…•«»§°·\xa0 \n")
# signs of Latin-1 (and its control characters) that are letters in the code pages of Central Europe
_ODD = re.compile("[¡-¿×÷\x80-\x9f]+")
# common Polish words and endings read as Latin-1: "siê", "jêzyk", "-iñski", "-owiæ", "Rozdzia³"
_POLISH_SHAPE = re.compile(r"\bsiê\b|\bjêzyk|êdzy|iñsk[ia]|yñsk[ia]|owiæ|awiæ|owaæ|\brozdzia³|\btytu³", re.I)
_CYRILLIC_RUN = re.compile("[À-ÿ¨¸]{3,}")
_CYRILLIC_WORD = re.compile("[А-Яа-яЁё]+")


def _bytes(text: str) -> bytes | None:
    """The bytes the text was read from, None when it holds a character no single-byte Western page has."""
    for page in ("latin-1", "cp1252"):
        try:
            return text.encode(page)
        except UnicodeEncodeError:
            continue
    return None


def _is_evidence(text: str, m: re.Match) -> bool:
    """Signs where they never stand: between two letters, or (£ ¿ ¯ ¶ ¦: the letters Ł ż Ż ś Ś) at the start of a word
    in lower case. "¿" opening a question that is closed later is Spanish."""
    signs, before, after = m.group(), text[m.start() - 1:m.start()], text[m.end():m.end() + 1]
    if any("\x80" <= c <= "\x9f" for c in signs):
        return before.isalpha() or after.isalpha()
    if before.isalpha() and after.isalpha():
        return not set(signs) <= set("·°")
    if signs[0] not in "£¿¯¶¦" or not after.islower() or before.isalnum():
        return False
    return not (signs[0] == "¿" and "?" in text[m.end():])


def _code_page(texts: list[str]) -> str | None:
    """The code page the texts were written in; None when nothing proves one."""
    pairs = [(t, raw) for t in texts if (raw := _bytes(t)) is not None]
    if not pairs:
        return None
    try:  # bytes above ASCII that are valid UTF-8 in every text are no accident
        for _t, raw in pairs:
            raw.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    text, raw = "\n".join(t for t, _ in pairs), b"\n".join(raw for _, raw in pairs)
    high = sum(ord(c) > 0x7f for c in text)
    runs = [len(run) for run in _CYRILLIC_RUN.findall(text)]
    if runs and max(runs) >= 4 and sum(runs) >= 0.7 * high:  # whole words of nothing but high letters
        try:
            words = [w for w in _CYRILLIC_WORD.findall(raw.decode("cp1251")) if len(w) > 1]
        except UnicodeDecodeError:
            words = []
        if words and all(w[1:].islower() or w.isupper() for w in words):
            return "cp1251"
    if not (any(_is_evidence(text, m) for m in _ODD.finditer(text)) or _POLISH_SHAPE.search(text)):
        return None
    fits = []
    for page in ("cp1250", "iso8859-2"):
        try:
            letters = [c for c in raw.decode(page) if ord(c) > 0x7f]
        except UnicodeDecodeError:
            continue
        if letters and all(c in _CENTRAL or c in _PUNCTUATION for c in letters):
            fits.append((sum(c not in _POLISH and c not in _PUNCTUATION for c in letters), page))
    return min(fits, key=lambda f: f[0])[1] if fits else None


def repair(texts: Sequence[str | None]) -> list[str]:
    """The texts of ONE audiobook (or podcast episode) in the same order, a wrong code page put right."""
    out = [t or "" for t in texts]
    foreign = [t for t in out if not t.isascii()]
    page = _code_page(foreign) if foreign else None
    if page is None:
        return out
    for i, text in enumerate(out):
        if text.isascii() or (raw := _bytes(text)) is None:
            continue
        try:
            out[i] = raw.decode(page)
        except UnicodeDecodeError:
            continue
    return out
