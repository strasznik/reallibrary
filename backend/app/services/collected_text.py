"""Reading "Collecting Example Hero (2011) #1-6 and Annual #1" out of a page's text: text in, issue ranges out.

The text comes from a PDF's text layer, a ComicVine description or, most often, from OCR of the copyright page or the
back cover, where the list is small print over a drawing. So the reader expects damage: words run together
("COLLECTINGEXAMPLE HERO"), ``#`` read as 4, 8, + or *, a range written with "=", titles in any case, lists that never say
"collecting".

``read`` weighs every list-like passage of a text and returns the best one with a score, so that a caller with several
pages keeps the best page, not the first one with a hit:

* a passage opened by a phrase such as "collecting" or "originally published in ... as" (``_OPENERS``);
* without one, neighbouring lines of titles followed by ranges. Those need more: the book's own title, a run year, or
  several ranges. Credits ("Colorist #1-3") and advertisements of other books look alike and count against a passage.

Nothing here knows which titles exist: matching a misread title to a known one is ``contents``' work.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class IssueRange:
    title: str
    start: str
    end: str | None = None
    year: int | None = None

    def label(self) -> str:
        year = f" ({self.year})" if self.year else ""
        rng = f"#{self.start}" + (f"–{self.end}" if self.end and self.end != self.start else "")
        return f"{self.title}{year} {rng}".strip()


@dataclass
class Reading:
    ranges: list[IssueRange] = field(default_factory=list)
    sentence: str | None = None
    score: float = 0.0


ACCEPT = 1.5  # a passage scored lower is no list
CERTAIN = 5.0  # an opened list with a range of the book's own title: no further page can say it better
SENTENCE = 600  # characters of the passage kept with the comic
LONGEST = 900  # characters a list may run on after its opening words
VERSION = 2  # of this reader; a higher one reads the kept page texts again (``contents_text``)
MAX_ISSUES = 300  # in one range; more is a misread number
PROSE = 6  # words of running text before the first number that a list still may have
COMMA = "\u201a"  # a comma that belongs to a title (``_keep_commas``)
COUNTDOWN = 40

_OPENERS = re.compile(
    r"(?:contains?\s+)?(?:materials?\s+)?(?:originally\s+)?(?:published|serialis?z?ed|presented|printed)\s+(?:in\s+)?"
    r"(?:(?:single|digital)['’]?\s+)?(?:(?:magazine|comic(?:\s*book)?|issue)\s+for(?:m(?:at)?)?\s+)?(?:as|in)\b(?:\s+issues?\s+of)?"
    r"|\bcollect(?:s|ing|ed\s+in|ed)?\b(?:\s+(?:issues?|together)\b)?(?:\s+of\b)?"
    r"|\breprint(?:s|ing)\b"
    r"|\bcontain(?:s|ing)\b"
    r"|\b(?:zawiera|obejmuje|zawieraj[aą]cy)\b"
    r"|\b(?:pierwotnie|oryginalnie)\s+(?:opublikowan|wydan)\w*"
    r"|\b(?:opublikowan|wydan)\w*\s+(?:pierwotnie|oryginalnie)\b", re.IGNORECASE)
# "COLLECTINGEXAMPLE HERO": the opening word and the title read as one word
_GLUED = re.compile(r"\b(collecting|collects|reprinting)[\s:.]*(?=[A-Z][A-Z'\- ]{3,})", re.IGNORECASE)
_ABBREVIATION = r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bSt)(?<!\bvs)(?<!\bVs)(?<!\bVol)(?<!\bvol)(?<!\bNo)(?<!\b[A-Z])"
_END = re.compile(
    r"(?i:copyright|©|\(c\)\s*\d|all\s+rights|first\s+(?:printing|edition)|printed\s+in|wszelkie\s+prawa|wydanie\s+i\b|"
    r"\bisbn|published\s+by|written\s+(?:and\s+\w+\s+)?by|ze?\s+scenariusz)"
    r"|[-–—]+\s*(?:BY|by)\b|\b(?:BY|by)\s+[A-Z][\w.]*\s+[A-Z]"
    r"|" + _ABBREVIATION + r"\.\s+(?=[A-Z][a-z])")
_PARAGRAPH = re.compile(r"\n\s*\n")
_GOES_ON = re.compile(r"(?:[,;:&]|\b(?:and|oraz|i|plus|as|in|collecting|collects)|#)\s*$", re.IGNORECASE)

_YEAR = re.compile(r"[(\[{]\s*(?:((?:19|20)\d\d)[A-D8]?|[eo0Oz]0([0-3]\d))(?:\s*[-–—]\s*(?:\d{2,4}|present)?)?(?:\s+series)?\s*[)\]}]",
                   re.IGNORECASE)
_SPLIT = re.compile(r"(,|;|\band\b|\boraz\b|\bplus\b|\s&\s|\s(?-i:i)\s)", re.IGNORECASE)
_COMMA_PAIR = re.compile(r"\b[A-Za-z]+, [A-Za-z]+\b")
_JOINS = re.compile(r"\s*(?:and|&|(?-i:i))\s*", re.IGNORECASE)  # a word that may also stand inside a title

# "issues 1-6 of Example Hero", "#7-12 of the Some Press comic book series Example Hero Volume Three"
_NUMBERS_OF = re.compile(
    r"(?:^\s*|\b(?i:issues?)\s+)#?\s*(\d{1,4}(?:\s*[-–—]\s*#?\d{1,4})?)\s+(?i:of)\s+(?i:the\s+)?"
    r"(?:(?:[\w'.]+\s+){0,4}?(?i:comic(?:\s*book)?|mini|limited)[\s-]*(?i:series)\s+)?"
    r"([A-Z][\w'!&:.\- ]{2,80}?)(?=\s*(?:[,;(\n]|\.(?:\s|$)|\b(?i:and|along|plus|written|by|with|originally)\b|$))")
# "all 16 issues of Example Hero", "the complete 7 issue run of Example Hero"
_ALL_OF = re.compile(r"\b(?i:(?:the\s+)?(?:all|complete|entire)\s+(\d{1,3})[\s-]+issues?\s+(?:(?:run|series|mini-?series)\s+)?"
                     r"of\s+(?:the\s+)?)"
                     r"([A-Z][\w'!&:.\- ]{2,80}?)(?=\s*(?:[,;(\n]|\.(?:\s|$)|\b(?i:and|along|plus|written|by|with)\b|$))")

_DASH = r"\s*[-–—~]\s*"
_MARKED = re.compile(r"(?:#|\b(?:nos?|nr|issues?|numbers?|progs?|zeszyt\w*)\b\.?)\s*#?\s*(-?\d{1,4}(?:\.\d{1,2})?)"
                     r"(?:" + _DASH + r"#?\s*(\d{1,4}))?(?![\d/])", re.IGNORECASE)
_BARE_RANGE = re.compile(r"(?<![\w.\-/])(\d{1,4})" + _DASH + r"#?\s*(\d{1,4})(?![\w-])")
_BARE_NUMBER = re.compile(r"(?<![\w.\-/])(\d{1,3})\s*[.)]?\s*$")
_LINE_RANGE = re.compile(r"#?\s*(?<![\w.\-/])(\d{1,4})" + _DASH + r"#?\s*(\d{1,4})(?![\w-])")

_LEAD = re.compile(
    r"^(?:by\s*:\s*|(?:and|also|plus|includ(?:es|ing)|featuring|as|in|of|from|(?-i:i)|oraz|w|jako|z|the\s+pages\s+of|issues?\s+of|"
    r"this\s+(?:volume|book|collection)(?:\s+(?:are|is))?|the\s+(?:double|giant|over)[\s-]?sized(?:\s+issue)?|"
    r"(?:the\s+)?(?:complete|entire)\s+(?:(?:limited|mini|maxi)[\s-]*)?series|(?:materials?|stories|selections?|portions?|"
    r"excerpts?|pages|chapters)\s+(?:originally\s+published\s+)?(?:from|of|in)|materia\w*|opublikowan\w*|wydan\w*|"
    r"pierwotnie|oryginalnie|zeszyt\w*|magazyn\w*|numer\w*|komiks\w*|collect(?:s|ing|ed)?|reprint(?:s|ing)?)\b[\s:.]*|&\s*)+",
    re.IGNORECASE)
_FORM = re.compile(r"^.*\b(?:magazine|comic(?:\s*book)?|issue)\s+for(?:m(?:at)?)?\s+(?:as|in|1n)\b\s*", re.IGNORECASE)
_TAIL = re.compile(r"[\s,.:;\-–—]*\b(?:vol(?:ume)?\.?\s*(?:\d{1,2}|[ivx]+|one|two|three|four|five)|issues?|nos?\.?|nr\.?|"
                   r"numbers?|progs?|zeszyt\w*|the\s+comic\s+book)\s*$", re.IGNORECASE)
_BESIDE = re.compile(r"^(?:(?:king[\s-]size|giant[\s-]size)\s+)?(?:annuals?|specials?)$", re.IGNORECASE)

# people and legal lines beside numbers ("Colorist #1-3"), and other books on sale
_CREDITS = re.compile(
    r"\b(?:vc'?s|letter(?:er|ers|s|ing)|colou?r(?:ist|ists|s|ing)|artists?|writers?|pencil(?:er|ers|s)|ink(?:er|ers|s)|"
    r"editors?|director|manager|vp|svp|president|covers?|variants?|relations|senior|pages?|sales|marketing|credits|layouts?|"
    r"designer|research|manufactur\w*|licens\w*)\b", re.IGNORECASE)
# a credit in place of a title ("Colorist #1-3"); inside a title the same words are its own ("Director of ...")
_PERSON = re.compile(r"^(?:vc'?s|letter(?:er|ers|s|ing)|colou?r(?:ist|ists|s|ing)|artists?|writers?|pencil(?:er|ers|s)|"
                     r"ink(?:er|ers|s)|editors?|covers?|variants?|pages?|layouts?)\b(?!\s+\w+\s*:)|"
                     r"\b(?:vp|svp|president|manager|relations|marketing|manufactur\w*|licens\w*|designer)\b", re.IGNORECASE)
_ADVERT = re.compile(r"[$£€]\s?\d|\bisbn|\bon\s+sale\b|\bcoming\s+soon\b|\balso\s+available\b|\bother\s+(?:books|titles)\b|"
                     r"\blook\s+for\b|\bavailable\s+now\b|\bmsrp\b", re.IGNORECASE)
_WORDS = re.compile(r"[a-z0-9]{2,}")
_PLAIN = {"the", "of", "and", "by", "in", "vol", "volume", "book", "collection", "complete", "omnibus", "epic", "edition",
          "tpb", "deluxe"}


def _one_title(before: str, after: str) -> bool:
    """ "Hero" + "Sidekick" are one title around an "and"; "Hero: Origins" + "Hero: Endings" are two."""
    a, b = (_LEAD.sub("", x.strip()).casefold().split() for x in (before, after))
    return bool(a and b) and (COMMA in before or ":" not in before and len(a) <= 5 and a[0] != b[0])


def words(text: str | None) -> set[str]:
    return {w for w in _WORDS.findall((text or "").casefold().replace("'", "").replace("’", "")) if w not in _PLAIN}


def _repair(text: str) -> str:
    """The usual damage of a page reader undone, where only one reading makes sense."""
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"\b1(?=\s+(?:Am|AM)\b)", "I", text)
    text = re.sub(r"(?<=\d)\s*=\s*(?=\d)", "-", text)
    text = re.sub(r"(?<=\d)\s*-\s*\"\s*(?=\d)", "-", text)
    text = re.sub(r"(?<=[\s*#+])[Il|](?=\s?[-–—]\s?\d)", "1", text)  # "HERO I-6", "*|-6"
    # "+ 1-4", "«20-33", "£11-15", "+F1-4"
    text = re.sub(r"(?:(?<=\s)|(?<=\)))(?:[+*«»°]\s?|4?£\s?|\+F)(?=\d{1,4}(?:\.\d)?\s*[-–—]\s*\d)", "#", text)
    text = re.sub(r"#\s*[:.\"]\s*(?=\d)", "#", text)
    text = re.sub(r"(?<=\s)[48](?=#\d)", "", text)  # "4#600-603"
    text = re.sub(r"#\s*(?:1/2|½)(?!\d)", "#0.5", text)
    text = re.sub(r"(?<=[A-Za-z)])#", " #", text)
    text = re.sub(r"(?<=[A-Za-z])(?=\((?:19|20)\d\d\))", " ", text)
    return _GLUED.sub(lambda m: m.group(1) + " ", text)


def _keep_commas(text: str, own: str) -> str:
    """The commas inside a title ("Hero: Black, White & Blood") made ``COMMA``, so that they do not end it: those of the
    book's own name and of the known form."""
    inside = {m.group(0).casefold() for m in _COMMA_PAIR.finditer(own)} | {"black, white"}
    return _COMMA_PAIR.sub(lambda m: m.group(0).replace(",", COMMA) if m.group(0).casefold() in inside else m.group(0), text)


def _passage(text: str, start: int) -> str:
    """The list opened before ``start``: to its end, over a paragraph break only when it plainly goes on."""
    chunk = text[start: start + LONGEST]
    at = 0
    while (gap := _PARAGRAPH.search(chunk, at)) is not None:
        if not _GOES_ON.search(chunk[: gap.start()]) and chunk[: gap.start()].strip():
            chunk = chunk[: gap.start()]
            break
        at = gap.end()
    end = _END.search(chunk)
    return chunk[: end.start()] if end else chunk


def _title(raw: str) -> str:
    raw = _FORM.sub("", raw)
    raw = re.sub(r"^(?:[^\w(]|_)+", "", re.sub(r"\s+", " ", raw))
    raw = _LEAD.sub("", raw)
    before = None
    while before != raw:
        before, raw = raw, _TAIL.sub("", re.sub(r"[#\s,.:;\-–—|_\"(]+$", "", raw))
    title = re.sub(r"^[^\w(]+", "", raw).strip().replace(COMMA, ",")
    if title.count("(") != title.count(")"):
        title = re.sub(r"\s*\([^)]*$", "", title)
    if title.isupper() and len(title) > 3:
        title = re.sub(r"[A-Z0-9']+", lambda m: m.group(0).capitalize(), title)
        title = re.sub(r"(?<=\s)(Of|The|And|In|A|An)\b", lambda m: m.group(1).lower(), title)
        title = re.sub(r"(?<=[:–—-]\s)(of|the|and|in|a|an)\b", lambda m: m.group(1).capitalize(), title)
        title = re.sub(r"\bX-men\b", "X-Men", title)
    return title


def _span(start: str, end: str | None, marked: bool) -> tuple[str, str | None] | None:
    """The range as printed: "41-33" was "#1-33", "4475-486" "#475-486", "1139-42" "#39-42", a ``marked`` "#141-45" is
    short for 141-145 and "#893-889" is a series numbered downwards. None: no range of issues."""
    if end is None:
        return start, None
    if start.lstrip("-").isdigit() and int(start) > int(end):
        whole = start[: -len(end)] + end if len(start) > len(end) else ""
        if marked and len(start) == len(end) and int(start) - int(end) <= COUNTDOWN:
            start, end = end, start
        elif marked and whole and int(whole) > int(start):
            end = whole
        elif start[0] in "48" and len(start) > 1 and int(start[1:]) <= int(end):
            start = str(int(start[1:]))
        elif not marked and start.startswith("11") and len(start) == len(end) + 2 and int(start[2:]) <= int(end):
            start = str(int(start[2:]))
        else:
            return start, None
    if float(end) - float(start) > MAX_ISSUES:
        return None
    return start, None if float(start) == float(end) else end


def ranges_in(chunk: str, *, typed: bool = False) -> list[IssueRange]:
    """The ranges of one passage, in its order. ``typed``: a list a person wrote, where a word such as "Cover" is part
    of a title and not a credit."""
    out: list[IssueRange] = []
    title, year = "", None
    chunk = _NUMBERS_OF.sub(lambda m: f" {m.group(2)} #{m.group(1).replace('#', '')} ", chunk.replace("\n", " "))
    chunk = _ALL_OF.sub(lambda m: f" {m.group(2)} #1-{m.group(1)} ", chunk)
    parts = _SPLIT.split(chunk)
    carried = ""  # "Hero and" of "Hero and Sidekick #1-5": no number yet, and the word may belong to the title
    for i, (seg, after) in enumerate(zip(parts[::2], [*parts[1::2], ""], strict=True)):
        seg, carried = carried + seg, ""
        if not re.search(r"\d", _YEAR.sub(" ", seg)) and _JOINS.fullmatch(after) and _one_title(seg, parts[2 * i + 2]):
            carried = f"{seg.strip()} {after.strip()} "
            continue
        named = _YEAR.search(seg)
        seg_year = int(named.group(1) or f"20{named.group(2)}") if named else None
        seg = _YEAR.sub(" ", seg).strip()
        hit = _MARKED.search(seg) or next(
            (m for m in _BARE_RANGE.finditer(seg) if not 1900 <= int(m.group(1)) <= 2050), None)
        if hit is None:
            # "BATMAN ANNUAL 1": a number without a mark only after a title in capitals
            hit = _BARE_NUMBER.search(seg)
            if hit is None or not re.search(r"[A-Z]{2,}", seg[: hit.start()]):
                continue
        head = _title(seg[: hit.start()])
        letters = re.sub(r"[^A-Za-zÀ-ž0-9]", "", head)
        if head and (len(letters) < 2 or len(head) > 90 or not typed and _PERSON.search(head)):
            title = ""  # a scrap or a person: the numbers after it are not the last title's
            continue
        if not head and not title:
            continue
        if head:
            title = f"{title} {head}" if _BESIDE.match(head) and title and not _BESIDE.search(title) else head
            year = seg_year
        for m in [hit, *_MARKED.finditer(seg, hit.end())]:
            span = _span(m.group(1), m.group(2) if m.re.groups > 1 else None, "#" in m.group(0))
            if span is not None:
                out.append(IssueRange(title=title, start=span[0], end=span[1], year=year or seg_year))
        if head and _BESIDE.search(title) and out and len(out) > 1:
            title = re.sub(r"\s+(?:(?:king|giant)[\s-]size\s+)?(?:annuals?|specials?)$", "", title, flags=re.IGNORECASE)
    seen, unique = set(), []
    for r in out:
        key = (r.title.casefold(), r.start, r.end)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def _unopened(text: str) -> str | None:
    """Neighbouring lines of titles followed by ranges, for a list that never says "collecting"."""
    lines = [line.strip(" \t|_/\\") for line in text.split("\n")]
    hits = []
    for i, line in enumerate(lines):
        m = _LINE_RANGE.search(_YEAR.sub(" ", line))
        if m is None or 1900 <= int(m.group(1)) <= 2050 or _ADVERT.search(line) or _CREDITS.search(line):
            continue
        head = _YEAR.sub(" ", line)[: m.start()]
        capitals = re.search(r"[A-Z]{3,}", head) and not re.search(r"[a-z]{3,}", head)
        if ("#" in m.group(0) or capitals) and re.search(r"[A-Za-z]{3}", head) \
                and not re.search(r"\b(?:ages?|years?|pages?)\s*$", head, re.IGNORECASE):
            hits.append(i)
    if not hits:
        return None
    blocks: list[list[int]] = []
    for i in hits:
        if blocks and i - blocks[-1][-1] <= 2:
            blocks[-1].append(i)
        else:
            blocks.append([i])
    block = max(blocks, key=len)
    kept = [line for line in lines[block[0]: block[-1] + 2] if not _CREDITS.search(line)]
    return " ".join(kept)


def _score(ranges: list[IssueRange], passage: str, own: set[str], opened: bool) -> float:
    score = min(4, sum(1 for r in ranges if r.end)) + 0.5 * min(4, sum(1 for r in ranges if r.year)) + 2 * opened
    if own and any(words(r.title) & own for r in ranges):
        score += 2.5
    numbers = [m.end() for m in (*_MARKED.finditer(passage), *_BARE_RANGE.finditer(passage))]
    if _CREDITS.search(passage[: max(numbers, default=0)]):  # (credits after the list are the next paragraph)
        score -= 1 if opened else 3
    if _ADVERT.search(passage):
        score -= 4
    if any(re.search(r"[^\w\s:&'!?.,\-–/()+]", r.title) for r in ranges):
        score -= 1
    before = passage[: min(numbers, default=0)]
    if len([w for w in re.findall(r"\b[a-z]{4,}\b", before) if w not in words(ranges[0].title)]) > PROSE:
        score -= 2  # two columns read as one, or a sentence of the story
    return score


def read(text: str | None, own: str = "") -> Reading:
    """The best list of collected issues in ``text``; without one an empty ``Reading``. ``own``: the book's own name, which
    a real list usually repeats."""
    if not text:
        return Reading()
    text, mine = _keep_commas(_repair(text), own), words(own)
    best = Reading()
    passages = [(m.group(0) + (chunk := _passage(text, m.end())), chunk, True) for m in _OPENERS.finditer(text)]
    if (lines := _unopened(text)) is not None:
        passages.append((lines, lines, False))
    for whole, chunk, opened in passages:
        ranges = ranges_in(chunk)
        if not ranges or not opened and not any(r.end for r in ranges):
            continue
        score = _score(ranges, chunk, mine, opened)
        if score >= ACCEPT and score > best.score:
            best = Reading(ranges, re.sub(r"\s+", " ", whole).strip()[:SENTENCE].replace(COMMA, ","), score)
    return best
