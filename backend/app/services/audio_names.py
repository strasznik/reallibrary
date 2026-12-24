"""What the names of audiobook files, folders and tags say (used by services/audiobooks.py and its podcast twin).

Pure functions over texts and listings: no database, no file read. The words of all languages are data
(``app/data/audio_words.json``); this module holds the shapes around them:

* folders: ``disc_number`` ("CD1", "Disc 2 of 3", "cz. II", "Winter Ferry - CD1" inside "Winter Ferry");
* files: ``pieces_of_one`` ("X - Part 1", "X (2 of 3)", "01 - Chapter 1": one book cut into M4B files), ``one_format``
  (the same track as MP3 and OGG), ``whole_books`` (an author's folder of books, one file each), ``numbered``,
  ``place`` (prologue first, credits last, "IX" as a number), ``missing_numbers`` (what a run of tracks leaves out);
* names: ``narrator`` (the reader and the name without the note), ``clean`` (a name as a title), ``narrator_in_comment``,
  ``is_shelf`` ("Audiobooki PL" is no author);
* tag values: ``is_title`` and ``is_person`` (not "Unknown Artist", "Track 1", a web address, a speech synthesiser),
  ``is_company``;
* pictures: ``cover_rank`` (which picture of a folder is the front cover).

Names are cut to ``MAX_NAME`` characters first, so a damaged tag cannot make a pattern run for minutes.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Iterable, Sequence
from functools import lru_cache
from pathlib import Path

from .data_lists import shipped
from .dump_search import fold
from .filename_parser import natural_key

Stat = tuple[Path, os.stat_result]

MAX_NAME = 500
# letters a name often writes in another way: "Hörbuch" / "Hoerbuch", "Część" / "Czesc"
_TWO_LETTERS = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "æ": "ae", "ø": "oe"}
_PLAIN = {"ł": "l", "ø": "o", "ß": "s", "æ": "a"}


def _letter(c: str) -> str:
    if c == " ":
        return r"[\s._-]+"
    plain = _PLAIN.get(c) or unicodedata.normalize("NFKD", c)[0]
    forms = [re.escape(x) for x in dict.fromkeys((c, plain, _TWO_LETTERS.get(c, c)))]
    return forms[0] if len(forms) == 1 else f"(?:{'|'.join(forms)})"


def words(*groups: str) -> str:
    """The words of ``groups`` of the data file as one alternation, longest first, accents optional."""
    found = {w for group in groups for w in shipped("audio_words")[group]}
    return "|".join("".join(map(_letter, w)) for w in sorted(found, key=lambda w: (-len(w), w)))


@lru_cache(maxsize=None)
def _folded(*groups: str) -> frozenset[str]:
    return frozenset(fold(w) for group in groups for w in shipped("audio_words")[group])


def text_of(name: str | None) -> str:
    """A name as the patterns read it: composed letters, underscores and line ends as single spaces, cut."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", (name or "")[:MAX_NAME]).replace("_", " ")).strip()


# --- discs and parts ---------------------------------------------------------------------------------------------

ROMAN = {r: i for i, r in enumerate("i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split(), 1)}
_BEFORE, _AFTER = r"(?<![^\W_])", r"(?![^\W_])"
_NUMBER = r"(?:[\s._-]*(?:nr\.?\s*)?0*(?P<d>\d{1,3})|[\s._-]+(?P<r>[ivx]{1,5}))"
_OF = rf"(?:\s*(?:{words('of')}|/)\s*\d{{1,3}})?"
_DISC_NAME = re.compile(rf"[\s\-–_.,(\[]*(?:{words('disc', 'part')}){_NUMBER}{_OF}[\s)\].]*", re.I)
_DISC_TITLED = re.compile(rf"(?:{words('disc')}){_NUMBER}{_OF}\s*[-–:.]\s*\S.*", re.I)
_DISC_TAIL = re.compile(rf"[\s\-–_,(\[]+(?:{words('disc')}){_NUMBER}{_OF}[\s)\].]*$", re.I)


def _value(m: re.Match) -> int | None:
    return int(m["d"]) if m["d"] else ROMAN.get((m["r"] or "").lower())


def _after_lead(name: str, lead: str) -> str | None:
    """The rest of a name that begins with the words of ``lead``."""
    parts = [w for w in re.split(r"[\W_]+", lead) if w]
    if not parts:
        return None
    m = re.match(r"[\W_]*" + r"[\W_]+".join(map(re.escape, parts)) + _AFTER, name, re.I)
    return name[m.end():] if m and m.end() < len(name) else None


def disc_number(name: str, titles: Iterable[str] = ()) -> int | None:
    """The number of a disc or part folder of the book whose name is one of ``titles``: "CD1", "Disc 2 of 3",
    "cz. II", "CD 3 - The Harbour", "Winter Ferry (Disc 1)" inside "Winter Ferry". None: a folder of its own."""
    text = text_of(name)
    if m := _DISC_NAME.fullmatch(text) or _DISC_TITLED.fullmatch(text):
        return _value(m)
    for lead in titles:
        rest = _after_lead(text, text_of(lead))
        if rest is not None and (m := _DISC_NAME.fullmatch(rest)):
            return _value(m)
    return None


def without_disc(name: str) -> str:
    """"Winter Ferry CD1", "Winter Ferry (Disc 1 of 2)" -> "Winter Ferry"."""
    return _DISC_TAIL.sub("", name).strip() or name


def tail_disc(name: str) -> int | None:
    m = _DISC_TAIL.search(text_of(name))
    return _value(m) if m else None


# --- the files of one folder -------------------------------------------------------------------------------------

_PIECE = re.compile(rf"(?:\d{{1,4}}[\s\-–._)]*)?(?:{words('chapter', 'part', 'disc', 'front_track', 'back_track')})"
                    rf"{_AFTER}[\s\d.\-–:_]*", re.I)
_PIECE_ENDS = re.compile(rf"(?:\d{{1,4}}[\s\-–._)]*)?(?:{words('front_track', 'back_track')}){_AFTER}", re.I)
_LEAD_NUMBER = re.compile(r"\d{1,4}[\s\-–._)]+(?=\S)")
_N_OF_M = re.compile(rf"[\s(\[]*\d{{1,3}}\s*(?:{words('of')}|/|-)\s*\d{{1,3}}[\s)\]]*", re.I)
_LEAD_MARK = re.compile(rf"(?:[\s\-–(.]*{_BEFORE}(?:{words('chapter', 'part', 'disc')}|\d+))+[\s\-–(.]*$", re.I)
_BITRATE = re.compile(r"[\s_.-]*(?:\d{2,3}\s*kbp?s?|vbr|hq|lq)$", re.I)
# one file each for a track kept in several formats: the one most tracks have, then in this order
_FORMATS = (".m4b", ".mp3", ".m4a", ".opus", ".ogg", ".oga", ".flac", ".aac", ".wav", ".wma")
WHOLE_BOOK_BYTES = 60_000_000


def _common_lead(names: Sequence[str]) -> str:
    """The words every name starts with, without a number or a mark at their end."""
    n = 0
    for chars in zip(*(name.casefold() for name in names)):
        if len(set(chars)) > 1:
            break
        n += 1
    lead = names[0][:n]
    cut = max(lead.rfind(c) for c in " -(")
    return _LEAD_MARK.sub("", lead[:cut + 1])


def is_piece(stem: str) -> bool:
    """A file name that begins with a part, chapter or credits mark: "Chapter 1", "03 - Part 2", "Epilogue"."""
    return bool(_PIECE.match(text_of(stem)))


def pieces_of_one(stems: Sequence[str]) -> bool:
    """File names that say they are the pieces of ONE book: the same words, then a part or chapter mark each ("X -
    Part 1", "X (2 of 3)", "X - 01 - Chapter 1", "01 X - Epilogue", "Opening Credits"). "Series 1 - Title" is not."""
    names = [text_of(re.sub(r"\[[^\]]*\]", " ", s[:MAX_NAME])) for s in stems]
    if len(names) < 2:
        return False
    if all(map(_LEAD_NUMBER.match, names)):
        names = [_LEAD_NUMBER.sub("", name) for name in names]
    lead = len(_common_lead(names))
    rests = [name[lead:].strip() for name in names]
    if all(_N_OF_M.fullmatch(r) for r in rests):
        return True
    marked = [r.strip(" -–.:,") for r in rests]
    return all(_PIECE.match(r) and (_PIECE_ENDS.match(r) or re.search(r"\d|[ivx]+$", r, re.I)) for r in marked)


def one_format(audio: list[Stat]) -> list[Stat]:
    """The files to play when a folder holds the same tracks in several formats or bit rates ("01.mp3" + "01.ogg",
    "x.mp3" + "x_64kb.mp3"): one of each name. A folder where only a few names repeat is left as it is."""
    groups: dict[str, list[Stat]] = {}
    for f in audio:
        groups.setdefault(_BITRATE.sub("", f[0].stem).casefold(), []).append(f)
    repeated = [g for g in groups.values() if len(g) > 1]
    if not repeated or len(repeated) * 2 < len(groups):
        return audio
    if any(len({p.suffix.lower() for p, _ in g}) == 1 and not any(_BITRATE.search(p.stem) for p, _ in g)
           for g in repeated):
        return audio
    count: dict[str, int] = {}
    for g in groups.values():
        for ext in {p.suffix.lower() for p, _ in g}:
            count[ext] = count.get(ext, 0) + 1
    rank = {ext: i for i, ext in enumerate(_FORMATS)}
    best = min(count, key=lambda ext: (-count[ext], rank.get(ext, len(rank))))
    keep = {max(g, key=lambda f: (f[0].suffix.lower() == best, f[1].st_size))[0] for g in groups.values()}
    return [f for f in audio if f[0] in keep]


def whole_books(audio: list[Stat]) -> bool:
    """An author's folder of whole books, one file each: big files (an hour of speech is about 28 MB) whose names carry
    no number and no part mark and begin differently."""
    if len(audio) < 2 or any(st.st_size < WHOLE_BOOK_BYTES for _p, st in audio):
        return False
    stems = [text_of(re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", p.stem)) for p, _ in audio]
    if any(re.search(r"\d", s) or _PIECE.match(s) for s in stems):
        return False
    return not _common_lead([s + " " for s in stems]).strip(" -–")


# --- the order of tracks whose names carry no number --------------------------------------------------------------

_FRONT_TRACK = re.compile(rf"(?:{words('front_track')}){_AFTER}", re.I)
_BACK_TRACK = re.compile(rf"(?:{words('back_track')}){_AFTER}", re.I)
_LEAD_ROMAN = re.compile(r"([ivx]{1,5})(?=[\s._-])", re.I)


def numbered(stems: Sequence[str]) -> bool:
    """The names order the tracks themselves: at least four of five carry a digit."""
    return sum(bool(re.search(r"\d", s)) for s in stems) >= 0.8 * len(stems)


def place(stem: str) -> int:
    """-1 for a prologue, an introduction, opening credits; 1 for an epilogue, an afterword, end credits; else 0. A
    name with a digit is placed by the digit."""
    if re.search(r"\d", stem):
        return 0
    name = text_of(stem)
    return -1 if _FRONT_TRACK.match(name) else 1 if _BACK_TRACK.match(name) else 0


def roman_numbers(stems: Sequence[str]) -> list[int] | None:
    """The numbers of names that all begin with a roman one ("IX - The Harbour"); None when one does not."""
    found = [ROMAN.get(m[1].lower()) if (m := _LEAD_ROMAN.match(s)) else None for s in stems]
    return found if len(found) > 1 and all(found) else None


_LEFT_OUT_OF = 5  # one number of five may be gone, else the names count something else


def missing_numbers(paths: Iterable[str]) -> dict[str, list[int]]:
    """The numbers the track files of each folder leave out: {"CD1": [7]} for 01 ... 06, 08 ... 12. Only when the names
    count: every file of the folder has a number of its own in the same place and few of the run are gone. A file of
    several numbers ("Chapter 12-13") counts as all of them."""
    folders: dict[str, list[str]] = {}
    for path in paths:
        folder, _, name = path.rpartition("/")
        folders.setdefault(folder, []).append(text_of(Path(name).stem))
    out: dict[str, list[int]] = {}
    for folder, stems in folders.items():
        found = [list(re.finditer(r"[0-9]+", s)) for s in stems]
        if len(stems) < _LEFT_OUT_OF:
            continue
        for place in range(min(map(len, found))):
            first = [int(m[place][0]) for m in found]
            if len(set(first)) < len(first):
                continue
            here = set(first)
            for name, m in zip(stems, found):
                if len(m) > place + 1 and re.fullmatch(r"\s*[-–+&]\s*", name[m[place].end():m[place + 1].start()]):
                    start, end = int(m[place][0]), int(m[place + 1][0])
                    here |= set(range(start, end + 1)) if end - start <= 10 else set()
            if max(first) - min(first) < len(first) * (1 + 1 / _LEFT_OUT_OF):
                gone = sorted(set(range(min(first), max(first))) - here)
                if gone:
                    out[folder] = gone
            break
    return out


# --- readers and notes in a name ----------------------------------------------------------------------------------

_READS = rf"(?:{words('reader')})(?:\s*:\s*|\s+)"
_READER = r"(?P<n>[^\W\d_][^()\[\]{}]*?)"
_READER_NOTE = (re.compile(rf"[(\[]\s*{_READS}{_READER}\s*[)\]]", re.I),
                re.compile(rf"\s[-–]\s+{_READS}{_READER}\s*(?=$|\s[-–]\s|[(\[])", re.I))
# a bare "czyta" ends a name only before a capitalised person (one word only after a bracket: "(mp3) czyta Jan"):
# "Dziewczyna, która czyta w metrze" and "Kto czyta Prousta" are titles
_READER_TAIL = re.compile(r"(?:^|\s|(?<=[)\]]))czyta:?\s+(?P<n>[^\W\d_][\w.'’-]*(?:\s+[^\W\d_][\w.'’-]*){0,3})$")
_READER_LINE = re.compile(rf"\s*{_READS}(?P<n>[^\W\d_].{{2,80}}?)\s*\.?\s*", re.I)
_CAST = re.compile(rf"(?:{words('reader_cast')}){_AFTER}", re.I)
_NOBODY_READS = re.compile(rf"(?:{words('reader_nobody')}){_AFTER}", re.I)

_AUDIOBOOK = words("audiobook")
_SHELF = re.compile(rf"{_BEFORE}(?:{_AUDIOBOOK}){_AFTER}", re.I)
_LANGUAGE = r"(?:pl|po\s+polsku|polski)"
_NOTE = re.compile(rf"[(\[][^()\[\]]*?{_BEFORE}(?:{words('audiobook', 'edition_note', 'reader')}|\d{{2,3}}\s*kbp?s)"
                   rf"{_AFTER}[^()\[\]]*[)\]]", re.I)
_BRACKETS = re.compile(r"\[[^\[\]]*\]")
_LEAD_NOTE = re.compile(rf"(?:{_AUDIOBOOK})(?:\s+{_LANGUAGE})?\s*[-–:]\s+", re.I)
_TAIL_NOTE = re.compile(rf"(?:\s*[-–,]\s*|\s+)(?:{_LANGUAGE}\s+)?(?:{_AUDIOBOOK}|mp3|m4b|\d{{2,3}}\s*kbps)"
                        rf"(?:\s+{_LANGUAGE})?$", re.I)


def _reader_name(text: str) -> str | None:
    """A reader as noted, without a year after it; "" for "the author" and other words that name nobody; None when
    the words after "read by" are no name."""
    name = re.split(r"\s*[,;]\s*(?=\d)|\s*\d{4}", text)[0].strip(" -–.,;:")
    if _CAST.match(name):
        return name
    if _NOBODY_READS.match(name):
        return ""
    return name if name and name[0].isupper() else None


def narrator(name: str) -> tuple[str, str]:
    """(the reader, the name without the note): "(czyta Jan Kowal)", "- read by Ann Vale", "[Sprecher: Tom Reh]",
    "Winter Ferry czyta Jan Kowal"."""
    text = text_of(name)
    for rx in (*_READER_NOTE, _READER_TAIL):
        for m in rx.finditer(text):
            reader, named = _reader_name(m["n"]), m["n"].split()
            if reader is None or rx is _READER_TAIL and not (
                    all(w[0].isupper() for w in named)
                    and (len(named) > 1 or text[:m.start()].rstrip().endswith((")", "]")))):
                continue
            return reader, f"{text[:m.start()]} {text[m.end():]}"
    return "", text


def narrator_in_comment(comment: str | None) -> str:
    """The reader of a comment tag with a line that says only that ("Czyta: Jan Kowal", "full cast")."""
    for line in (comment or "")[:2000].splitlines()[:5]:
        if _CAST.fullmatch(line.strip()):
            return line.strip()
        m = _READER_LINE.fullmatch(line)
        if m and not re.search(r"\d|[.!?]\s", m["n"]) and len(m["n"].split()) <= 8:
            if reader := _reader_name(m["n"]):
                return reader
    return ""


def is_shelf(folder: str) -> bool:
    """A folder that only holds audiobooks and names no author: "Audiobooks", "Audiobooki PL", "Moje audiobooki"."""
    rest, found = _SHELF.subn(" ", text_of(folder))
    return bool(found) and len(re.findall(r"\w+", rest)) <= 1


def clean(name: str) -> str:
    """A folder, file or album name as a title: no "(audiobook)", "[MP3 128]", "(czyta X)", "Audiobook - ",
    "(Unabridged)", no underscores. Never empty when the name was not."""
    raw = text_of(name)
    out = _BRACKETS.sub(" ", _NOTE.sub(" ", narrator(raw)[1]))
    out = re.sub(r"\s+", " ", out).strip()
    for rx in (_LEAD_NOTE, _TAIL_NOTE, _TAIL_NOTE):
        m = rx.match(out) if rx is _LEAD_NOTE else rx.search(out)
        rest = (out[m.end():] if rx is _LEAD_NOTE else out[:m.start()]).strip() if m else ""
        if re.search(r"\w", rest):
            out = rest
    out = re.sub(r"\s+[-–](?:\s+[-–])+\s+", " - ", out).strip(" -–.")
    return out or raw.strip(" -–.") or raw


# --- tag values that name nobody and nothing ----------------------------------------------------------------------

_ADDRESS = re.compile(r"https?://|www\.|@|[\w-]{2}\.(?:com|org|net|info|io|pl|de|ru|eu|to|me)(?![\w.])", re.I)
_BRACKETED = re.compile(r"[\[({<].*[\])}>]")
_SYNTHESIS = re.compile(rf"{_BEFORE}(?:{words('speech_synthesis')}){_AFTER}", re.I)
_COMPANY = re.compile(rf"{_BEFORE}(?:{words('company')}){_AFTER}", re.I)
_ONLY_A_MARK = re.compile(rf"(?:(?:{words('disc', 'part', 'chapter')})[\s.]*\d*|\d{{1,3}})", re.I)


def is_person(name: str | None) -> bool:
    """A tag that can name a person: not empty or a bracketed token ("[PZG]", a release group), not a placeholder
    ("Unknown Artist", "Różni wykonawcy"), an address or a speech synthesiser."""
    name = text_of(name)
    if not re.search(r"[^\W\d_]", name) or _BRACKETED.fullmatch(name):
        return False
    return not (fold(name) in _folded("nobody", "audiobook") or _ADDRESS.search(name) or _SYNTHESIS.search(name))


def is_company(name: str) -> bool:
    """A tag with a word of publishers and studios ("Northwind Audio Publishing")."""
    return bool(_COMPANY.search(text_of(name)))


def is_title(title: str | None) -> bool:
    """A tag that can be a book's title: not a placeholder ("Unknown Album (1)", "Audiobook"), not only a mark or a
    short number ("CD1", "Track 01", "07"), not an address. "1984" is a title."""
    title = re.sub(r"\s*\([^)]*\)$", "", text_of(title))
    if not re.search(r"\w", title) or fold(title) in _folded("no_title", "audiobook") or _ONLY_A_MARK.fullmatch(title):
        return False
    return not (_ADDRESS.search(title) and " " not in title)


# --- the picture that is the cover --------------------------------------------------------------------------------

_BACK_COVER = re.compile(rf"{_BEFORE}(?:{words('back_cover')}|(?:{words('disc')})\s*\d*){_AFTER}", re.I)
_FRONT_COVER = re.compile(rf"{_BEFORE}(?:{words('front_cover')}){_AFTER}", re.I)


def cover_rank(picture: Stat, stems: Sequence[str], name: str) -> tuple:
    """The sort key of a folder's pictures, the front cover first: a name of ``stems`` ("cover", "folder") exactly;
    never a back, an inlay, a disc or a thumbnail while there is another; a name that says front or cover; one with
    the words of the book's ``name``; then in name order ("cover 1", "scan0001"), the bigger file last of all."""
    path, st = picture
    stem = re.sub(r"[\W_]+", " ", text_of(path.stem)).strip().lower()
    exact = next((i for i, s in enumerate(stems) if stem == s), len(stems))
    title = {w for w in fold(name).split() if len(w) > 2}
    own = fold(stem)
    titled = bool(title) and (2 * len(title & set(own.split())) >= len(title)
                              or own.replace(" ", "").startswith(fold(name).replace(" ", "")))
    return (exact, bool(_BACK_COVER.search(stem)), not _FRONT_COVER.search(stem), not titled, natural_key(path.stem),
            -st.st_size)
