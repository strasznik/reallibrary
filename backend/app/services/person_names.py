"""People's names as file names and metadata write them: is a text a person at all, which word is the given name, are
two people written as one. Text only (no database, no file); the words are data (``app/data/given_names.json``,
``app/data/author_words.json``). ``books.people`` cleans every author list with these rules, ``book_readings`` uses
them to tell the author's side of "A - B" from the title's.

What is no person (``no_person``): a placeholder ("Unknown author"), a computer account ("user"), an e-mail address, a
link, a converter's name, a piece of a sentence, fewer than two letters. A site's bare name ("Example.com") may sign a book.

Which word comes first (``given_first``), only where it is clear:

* a family name with initials behind it: "Ellwood M." and "Ellwood Mara V." -> "M. Ellwood", "Mara V. Ellwood"; "Adam
  Z." stays (a given name with a shortened family name);
* two words, the second a listed given name that is no common family name, the first none: "Verrill Adam" -> "Adam
  Verrill"; "Piers Anthony", "Mother Teresa" and two unlisted words stay as written.
"""

from __future__ import annotations

import re
from collections.abc import Container
from functools import lru_cache

# words inside a name, written small ("Vincent van Gogh", "José Ortega y Gasset")
PARTICLES = frozenset({"de", "da", "di", "del", "della", "van", "von", "der", "den", "la", "le", "du", "y", "bin", "ibn", "al",
                       "el", "ten", "ter", "dos", "das", "zu", "af", "av", "st", "o"})
_INITIALS = re.compile(r"(?:[^\W\d_]\.){1,4}[^\W\d_]?\.?")  # "J.", "J.K.", "J.R.R"
_ADDRESS = re.compile(r"\S@\S|https?:|\bwww\.", re.I)
# "who?! he asked": a piece of text a damaged file has in the author's place; "Mara E! Ellwood" is a name
_SENTENCE = re.compile(r"\w\w[?!]+\s")
_PROGRAM = re.compile(r"\bconvert(?:er)?\b|\bto pdf\b|\bpdf\s*(?:creator|writer|printer)\b", re.I)
# several people in one text: "A & B", "A; B", "A i B"
_SEVERAL = re.compile(r"\s*(?:;|&|\s\+\s|\s(?:and|i|und|et|y|e)\s)\s*", re.I)
_ROLE_TAIL = re.compile(r",?\s*(?:translated by|tłum\.?|tlum\.?|przeł\.?|trans\.|übersetzt von|traduit par)(?=\s|$).*$", re.I)
_MORE_TAIL = re.compile(r"\s+(?:et\s+al|i\s+inni|and\s+others)\.?$", re.I)
_MARKS = re.compile(r"[\d,;:!?&/#\[\]()_|]")
_SMALL_WORDS = frozenset("AIOUWZ")  # one-letter words ("i", "w", "z", "a"), never with a dot
MAX_NAME = 60
TEXT_MAX = 512  # what is read of a part of a file name (the title column)


@lru_cache(maxsize=1)
def _given() -> dict[str, frozenset[str]]:
    """The given-name lists, folded (the shipped data does not change while the app runs)."""
    from .data_lists import shipped

    return {key: frozenset(_fold(w) for w in words) for key, words in shipped("given_names").items()}


@lru_cache(maxsize=1)
def _words() -> dict[str, frozenset[str]]:
    from .data_lists import shipped

    return {key: frozenset(w.casefold() for w in words) for key, words in shipped("author_words").items()}


def _fold(word: str) -> str:
    from .books import fold_chars

    return fold_chars(word).strip(".")


def is_given(word: str, *, strict: bool = False) -> bool:
    """A listed given name; ``strict``: not one that is an ordinary word too ("Hope", "April")."""
    folded = _fold(word)
    return folded in _given()["names"] and not (strict and folded in _given()["words"])


def is_family_too(word: str) -> bool:
    """A listed given name that is a common family name too ("Thomas"): its place in a name says nothing."""
    return _fold(word) in _given()["surnames"]


def _plain_text(name: str | None) -> str:
    return " ".join((name or "").split()).strip(" .,;<>\"'").casefold()


def placeholder(name: str | None) -> bool:
    """"Unknown author" in one of the listed languages."""
    return _plain_text(name) in _words()["placeholders"] or " ".join((name or "").split()).casefold() in _words()["placeholders"]


def collective(name: str | None) -> bool:
    """"Various authors", "Praca zbiorowa": the author is many people."""
    return _plain_text(name) in _words()["collectives"]


def no_person(name: str | None) -> bool:
    """An author entry that names nobody (see the module text)."""
    text = _plain_text(name)
    return sum(ch.isalpha() for ch in text) < (1 if any("぀" <= ch for ch in text) else 2) or placeholder(name) \
        or text in _words()["logins"] or any(p.search(text) for p in (_ADDRESS, _PROGRAM, _SENTENCE))


def is_degree(text: str) -> bool:
    """"M.D.", "MBA", "Ph. D.": a degree or title written after a name; "Ma" and "Md" are names."""
    word = re.sub(r"[.\s]", "", text)
    return word.casefold() in _words()["degrees"] and not (len(text.strip()) == 2 and word.istitle())


def drop_degrees(name: str) -> str:
    """"Daniel Verrill, M.D." / "Daniel Verrill PhD" -> "Daniel Verrill"; a family name that reads like one stays
    ("Jack Ma", "VERRILL ANN MA")."""
    while True:
        head, comma, tail = name.rpartition(",")
        if comma and is_degree(tail) and len(head.split()) >= 2:
            name = head.strip(" ,")
            continue
        words = name.split()
        if len(words) >= 3 and is_degree(words[-1]) and not name.isupper() \
                and ("." in words[-1] or sum(ch.isupper() for ch in words[-1]) >= 2):
            name = " ".join(words[:-1]).strip(" ,")
            continue
        return name


def _name_word(word: str, capitals: bool) -> bool:
    """One word of a person's name; ``capitals``: the whole name is written in capitals."""
    if _INITIALS.fullmatch(word):
        return True
    if len(word) == 1:
        return word.isupper()
    core = re.sub(r"[.'’\-‑]", "", word)
    if not core.isalpha():
        return False
    if not capitals and any(len(part) > 3 and part.isupper() for part in re.split(r"[-‑]", word)):
        return False  # "HTML", "PZWL": no name unless the whole name is in capitals
    if len(core) > 4 and re.search(r"[A-Z]{3,}[a-z]", core):
        return False
    return word[0].isupper() or re.match(r"(?:d['’]|o['’]|al-|de)[^\W\d_a-z]", word) is not None


def one_person(text: str) -> bool:
    """Reads like one person's name: 2 to 4 words (particles do not count), each with a capital or all in capitals, no
    digit, no word that only a title has ("The Quiet Rooms", "Deep Work for Teams"). It says how the text looks:
    "Quiet Rooms" looks like a person too."""
    name = " ".join(text.split()).strip(" ,;")
    if not name or len(name) > MAX_NAME or _MARKS.search(name):
        return False
    words = name.split()
    real = [w for w in words if not (w.casefold() in PARTICLES and w.islower())]
    if not 2 <= len(words) <= 6 or not 2 <= len(real) <= 4:
        return False
    listed = _words()
    if words[0].casefold() in listed["articles"]:
        return False
    if any(len(w) > 1 and w.casefold() in listed["function_words"] and w.casefold() not in PARTICLES for w in words):
        return False
    if name.isupper() and any(w in _SMALL_WORDS for w in words[1:-1]):
        return False  # "THE ROAD I TOOK": with every word in capitals a small word is no initial
    if any(len(w) > 3 and w.endswith(".") and "." not in w[:-1] and w.casefold() not in ("prof.",) for w in words):
        return False  # "Zeszyt ćwicz.": a shortened word
    return all(_name_word(w, name.isupper()) for w in real)


def people_in(text: str) -> list[str] | None:
    """The people one part of a file name names ("Mara Ellwood", "Ellwood, Mara", "A & B", "A, B i C", "Mara Ellwood et
    al"), each given name first where a comma says so; None when the part does not read as people."""
    text = re.sub(r"(?<=\b[^\W\d_])_(?=\s|$)", ".", text)  # "Verrill V_": a file name's dot
    text = _ROLE_TAIL.sub("", text[:TEXT_MAX]).strip(" ,;")
    first = _MORE_TAIL.sub("", text).strip(" ,;")
    if first != text and " " not in first and _name_word(first, False):
        return [first]  # "Ellwood et al.": a family name alone, as papers cite
    text = drop_degrees(re.sub(r"\s*\(\d{1,2}\)$", "", first))
    if not text:
        return None
    if "," in text and not re.search(r"[;&]", text):
        return _comma_people([part.strip() for part in text.split(",") if part.strip()])
    parts = [part for part in _SEVERAL.split(text) if part]
    if len(parts) >= 2:
        out: list[str] = []
        for part in parts:
            found = [part] if one_person(part) else people_in(part) if part.count(",") == 1 else None
            if not found:
                out = []
                break
            out += found
        if out:
            return out
    return [text] if one_person(text) else None


def _comma_people(parts: list[str]) -> list[str] | None:
    if len(parts) == 2 and all(1 <= len(p.split()) <= 3 for p in parts) \
            and (any(len(p.split()) == 1 for p in parts) or parts[0].split()[0].casefold() in PARTICLES) \
            and all(_name_word(w, w.isupper()) or w.casefold() in PARTICLES for p in parts for w in p.split()) \
            and not any(len(w) > 1 and w.casefold() in _words()["function_words"] and w.casefold() not in PARTICLES
                        for p in parts for w in p.split()):
        return [f"{parts[1]} {parts[0]}"]  # "Ellwood, Mara"
    out: list[str] = []
    for part in parts:
        found = [part] if one_person(part) else people_in(part)
        if not found:
            return None
        out += found
    return out if len(parts) >= 2 else None


# --- the order of a name's words ------------------------------------------------------------------------------------

def is_initial(word: str) -> bool:
    """"J.", "J.K." or "J": the first letters of given names."""
    return bool(_INITIALS.fullmatch(word)) or (len(word) == 1 and word.isupper())


def initials_first(name: str) -> str:
    """A family name with initials behind it, given name first ("Ellwood M." -> "M. Ellwood", "Ellwood Mara V" -> "Mara
    V. Ellwood"). Two words only with a dot, and not after a given name ("Adam Z.", "Malcolm X")."""
    words = name.split()
    if len(words) < 2 or not is_initial(words[-1]) or len(words[0].strip(".")) < 2:
        return name
    size = 2 if words[0].casefold() in PARTICLES and len(words) > 2 else 1  # "Le Guin U."
    family, rest = words[:size], words[size:]
    if len(rest) == 1 and size == 1 and ("." not in rest[0] or is_given(words[0])):
        return name
    if len(words) == 3 and is_given(words[0]) and not is_given(words[1]) and not is_initial(words[1]):
        return name  # "Mara Ellwood J."
    rest = [w + "." if len(w) == 1 else w for w in rest]
    return " ".join([w for w in rest if not is_initial(w)] + [w for w in rest if is_initial(w)] + family)


def given_first(name: str) -> str:
    """The name with the given name first, where the words say which one it is; else as written (see the module)."""
    turned = initials_first(name)
    if turned != name:
        return turned
    words = name.split()
    if not 2 <= len(words) <= 3 or any(len(w.strip(".")) < 2 or "." in w for w in words):
        return name
    if is_given(words[0]) or words[0].casefold() in PARTICLES or words[0].casefold() in _words()["honorifics"]:
        return name
    if not all(is_given(w) and not is_family_too(w) for w in words[1:]):
        return name
    return " ".join([*words[1:], words[0]])  # "Verrill Adam", "Kowalski Jan Maria"


# --- two people written as one ----------------------------------------------------------------------------------------

def _full_name(words: list[str]) -> bool:
    """Starts with a given name and ends with a word that is none: a whole name ("Mara Ellwood", not "Juan Carlos")."""
    return len(words) == 2 and is_given(words[0], strict=True) and not is_given(words[1]) \
        and len(words[1]) > 1 and _name_word(words[1], words[1].isupper())  # not "Mara i" of "Mara i Tom Verrill"


def two_people(name: str, known: Container[str] = frozenset()) -> list[str]:
    """"Mara Ellwood Tom Verrill" -> the two people, when both halves are people: known to the library (``known``:
    ``authors.author_key`` of its authors), or a listed given name with a family name behind it. One place to split,
    else the name stays ("Juan Carlos Maria Lopez": "Juan Carlos" is no whole name)."""
    from .authors import author_key

    words = name.split()
    if not 4 <= len(words) <= 8 or _MARKS.search(name):
        return [name]
    found = []
    for at in range(2, len(words) - 1):
        halves = [words[:at], words[at:]]
        if all(_full_name(half) or author_key(" ".join(half)) in known for half in halves):
            found.append([" ".join(half) for half in halves])
    return found[0] if len(found) == 1 else [name]


def two_people_in_name(name: str, file_name: str) -> list[str]:
    """The two people of a joined name that the file name writes the other way round ("Mara Ellwood Tom Verrill" in
    "Tom Verrill, Mara Ellwood - ...") or with something between them; else the name alone. Good evidence, but the
    app only proposes such a split (``book_corrections``)."""
    from .authors import name_words

    words = name.split()
    if not 4 <= len(words) <= 8 or _MARKS.search(name):
        return [name]
    hint = f" {' '.join(name_words(re.sub(r'[-–—,;&]', ' ', file_name)))} "
    for at in range(2, len(words) - 1):
        first, second = " ".join(words[:at]), " ".join(words[at:])
        if one_person(first) and one_person(second) \
                and f" {' '.join(name_words(second))} {' '.join(name_words(first))} " in hint:
            return [first, second]
    return [name]
