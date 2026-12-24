"""Printed pages back into a flowing text: the lines of a PDF (services/pdf_text.py) as headings, paragraphs, scene
breaks, figures and notes, the structure an EPUB needs (services/epub_writer.py). Pure: no database, no PDFium.

The steps, in order (each is a function with its own tests in tests/test_pdf_epub.py):

1. ``body_metrics``: the body text's font size and line spacing (the size most characters are set in).
2. ``drop_running``: running headers and footers, page numbers and the dotted lines of a printed table of contents
   go. A header is a line at the top or bottom of the page (``ZONE``) whose text, digits aside, comes back on several
   pages, the book's title there, a small line set apart from the text at the top of a page, or a bare page number.
   Headings are never taken for headers unless the very same line repeats (a running chapter title).
3. ``take_notes``: footnotes. Small lines at the bottom of a page, the first starting with a marker ("1", "*"), are
   notes; a raised marker of the same text in the page's lines is the reference. They become end notes with links
   both ways. A note that runs on to the next page joins its note.
4. ``classify``: headings (a larger size than the body, a "Chapter"/"Rozdział" line, a short bold line standing alone),
   scene breaks ("* * *"), body lines. Heading levels follow the sizes (the largest is level 1); a heading set on two
   lines ("Rozdział 1" over its title) is one heading.
5. ``paragraphs``: lines join into paragraphs; a paragraph ends at a first-line indent, a blank line, a short line
   ending a sentence, a change of size. A paragraph runs on over a page break unless the next page starts a new one.
6. ``join_lines``: a word broken at a line end is joined (the hyphen goes), unless the book itself writes the word
   with that hyphen elsewhere ("biało-czerwony"), the part after it starts with a capital or a digit ("Bielsko-Biała",
   "COVID-19"), or both halves are words of their own that the book uses ("polsko-niemiecki" when the book has
   both). The book's own vocabulary decides: no dictionary is shipped. Dashes at a line end keep their spaces.
7. Pictures go into the flow where they stand on the page; a small or italic centred line under one is its caption.

The text itself is never rewritten: quotes, dashes, spelling and punctuation stay as printed (ligatures such as "fi"
become their letters, PDFium's line-end hyphens are decided above).
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field

from .pdf_text import Line, PageText, Picture, Span

ZONE = 0.12  # share of the page height at the top and at the bottom where running headers and footers sit
HEADING_SIZE = 1.18  # a line this much larger than the body text is a heading
NOTE_SIZE = 0.93  # footnotes are set smaller than the body
MAX_HEADING = 160  # characters: a longer line is no heading
TERMINAL = tuple(".!?…:;\"”»)]’'*")
_PAGE_NUMBER = re.compile(r"^[\s\-–—.·•|\[\]()]*(?:(?:strona|str\.|page|p\.)\s*)?(?:\d{1,4}|[ivxlcdm]{1,7})"
                          r"[\s\-–—.·•|\[\]()]*$", re.I)
_LEADERS = re.compile(r"(?:\.\s?){4,}\s*\d{1,4}\s*$|(?:…\s?){2,}\s*\d{1,4}\s*$")
_CHAPTER = re.compile(
    r"^(rozdział|chapter|część|czesc|part|księga|ksiega|book|tom|prolog|prologue|epilog|epilogue|wstęp|wstep|"
    r"przedmowa|preface|foreword|introduction|wprowadzenie|zakończenie|zakonczenie|posłowie|poslowie|afterword|"
    r"dodatek|appendix|interludium|interlude|od autora|od autorki|podziękowania|acknowledgements|acknowledgments)"
    r"\b[\s\dIVXLCDMivxlcdm.:,–—\-]*", re.I)
_ROMAN_OR_NUMBER = re.compile(r"^(?:[IVXLCDM]{1,7}|\d{1,3})\.?$")
_SCENE = re.compile(r"^[\s*•·⁂§#~◆◇❖✦✧❧—–-]{1,12}$")
_NOTE_START = re.compile(r"^\s*(\d{1,3}|[*†‡§]{1,3})(?:[.)]\s*|\s+)(?=\S)")
_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*", re.U)


@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    sup: bool = False
    note: int | None = None  # the end note this reference points at


@dataclass
class Block:
    kind: str  # "p" | "h" | "break" | "image"
    runs: list[Run] = field(default_factory=list)
    level: int = 0  # headings: 1..3
    image: str | None = None  # picture file name
    caption: list[Run] | None = None
    page: int = 0
    id: int = 0
    parts: list[str] | None = None  # a heading set on several lines: its lines
    html: str | None = None  # kind "xhtml": one element already made safe as XHTML (a saved article's text)

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)


@dataclass
class Note:
    id: int
    marker: str
    runs: list[Run]
    page: int
    referenced: bool = False


@dataclass
class Document:
    blocks: list[Block]
    notes: list[Note]
    stats: dict


# --- 1. the body text ------------------------------------------------------------------------------------------------

def body_metrics(lines: list[Line]) -> tuple[float, float]:
    """(body size, line spacing): the size most characters are set in, and the median distance between two lines of
    it on one page."""
    sizes: Counter[float] = Counter()
    for ln in lines:
        sizes[round(ln.size * 2) / 2] += len(ln.text.strip())
    body = sizes.most_common(1)[0][0] if sizes else 10.0
    gaps = []
    prev: Line | None = None
    for ln in lines:
        if prev is not None and prev.page == ln.page and abs(ln.size - body) < 0.6 and abs(prev.size - body) < 0.6:
            d = ln.top - prev.top
            if 0.8 * body < d < 2.5 * body:
                gaps.append(d)
        prev = ln
    leading = statistics.median(gaps) if gaps else body * 1.25
    return body, leading


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", text.casefold())).strip(" .·|-–—")


# --- 0. the order of the lines, page pictures ------------------------------------------------------------------------

def single_column(page: PageText) -> bool:
    """Most longer lines span most of the text width: one column (two columns: half-width lines side by side)."""
    lines = [ln for ln in page.lines if len(ln.text.strip()) > 20]
    if len(lines) < 4:
        return True
    left, right = min(ln.x0 for ln in lines), max(ln.x1 for ln in lines)
    wide = sum(1 for ln in lines if ln.x1 - ln.x0 > 0.6 * (right - left))
    return wide >= 0.5 * len(lines)


def order_lines(page: PageText) -> None:
    """Top to bottom on a page of one column (a running header the PDF draws last comes first); a page of columns
    keeps the order PDFium reads it in (a column after the other)."""
    if single_column(page):
        page.lines.sort(key=lambda ln: (round(ln.top, 0), ln.x0))
    sizes = sorted(ln.size for ln in page.lines)
    usual = sizes[len(sizes) // 2] if sizes else 0
    for cap in [ln for ln in page.lines if len(ln.text.strip()) == 1 and ln.text.strip().isalpha()
                and usual and ln.size >= 1.8 * usual]:
        # a drop cap: before the first line beside it (its box starts below that line's top)
        rest = [ln for ln in page.lines if ln is not cap]
        at = next((i for i, ln in enumerate(rest) if ln.bottom > cap.top - 0.4 * cap.size and ln.x0 > cap.x0), None)
        if at is not None:
            rest.insert(at, cap)
            page.lines = rest


def drop_backgrounds(page: PageText, share: float = 0.8) -> None:
    """A picture covering the page under its text is a scanned page (an OCR text layer over it) or a background, not
    a figure: it stays out of the EPUB."""
    if page.chars < 200:
        return
    area = (page.width * page.height) or 1
    page.pictures = [p for p in page.pictures if (p.x1 - p.x0) * (p.bottom - p.top) < share * area]


# --- 2. running headers, footers, page numbers -----------------------------------------------------------------------

_CONTENTS_TITLE = re.compile(r"^(spis treści|spis tresci|treść|contents|table of contents|inhalt|sommaire)$", re.I)
_ENDS_WITH_PAGE = re.compile(r"\S.{1,120}?\s+\d{1,4}\s*$")


def drop_printed_contents(pages: list[PageText]) -> int:
    """A printed table of contents (lines that end with page numbers, most of a page's lines): its page numbers mean
    nothing in an EPUB, which has its own contents. Its lines and its title go. Returns how many lines went."""
    removed = 0
    for page in pages:
        lines = [ln for ln in page.lines if ln.text.strip()]
        numbered = [ln for ln in lines if _ENDS_WITH_PAGE.match(ln.text.strip()) and not _LEADERS.search(ln.text)]
        if len(numbered) < 3 or len(numbered) < 0.5 * len(lines):
            continue
        titled = any(_CONTENTS_TITLE.match(ln.text.strip()) for ln in lines)
        numbers = [int(ln.text.split()[-1]) for ln in numbered]
        rising = sum(1 for a, b in zip(numbers, numbers[1:]) if b >= a) >= 0.8 * (len(numbers) - 1)
        if not titled and not (rising and max(numbers) <= len(pages) + 60):
            continue  # a chronology, a table of years, an index: not a contents page
        gone = {id(ln) for ln in numbered} | {id(ln) for ln in lines if _CONTENTS_TITLE.match(ln.text.strip())}
        removed += len(gone)
        page.lines = [ln for ln in page.lines if id(ln) not in gone]
    return removed


def drop_running(pages: list[PageText], body: float, leading: float, title: str = "") -> int:
    """Removes running headers and footers, page numbers and dotted contents lines from ``pages`` (in place).
    Returns how many lines went.

    A candidate is one of the two outermost lines at the top or the bottom of a page, inside ``ZONE``. Repetition alone
    never removes a line of the text (a long book repeats whole lines: "— Tak." at the foot of two pages): the line
    must also look like a header, set apart from the text by a gap, or set in another size or style."""
    candidates: list[tuple[PageText, Line, str]] = []
    for page in pages:
        by_top = sorted(page.lines, key=lambda ln: ln.top)
        top = [ln for ln in by_top[:2] if ln.top < page.height * ZONE]
        bottom = [ln for ln in by_top[-2:] if ln.bottom > page.height * (1 - ZONE) and ln not in top]
        candidates += [(page, ln, "top") for ln in top] + [(page, ln, "bottom") for ln in bottom]
    keys = Counter(_key(ln.text) for _, ln, _ in candidates)
    exact = Counter(ln.text.strip() for _, ln, _ in candidates)
    title_key = _key(title) if title else ""
    gone: set[int] = set()
    for page, ln, where in candidates:
        text = ln.text.strip()
        heading_like = ln.size >= body * HEADING_SIZE or (_CHAPTER.match(text) and ln.size >= body * 0.97)
        note_like = where == "bottom" and ln.size <= body * NOTE_SIZE and _NOTE_START.match(text)
        apart = _set_apart(page, ln, leading, where)
        looks = apart or abs(ln.size - body) > body * 0.05 or _styled(ln)
        drop = False
        if _PAGE_NUMBER.match(text):
            drop = apart or abs(ln.size - body) > body * 0.05 or len(page.lines) < 3
        elif heading_like:
            drop = exact[text] >= 3 and apart
        elif note_like:
            drop = False  # a footnote ("1 Ibidem.") may repeat: the notes step decides
        elif (keys[_key(text)] >= 3 or (title_key and _key(text).strip("# ") == title_key)) and looks:
            drop = True
        elif where == "top" and ln.size < body * 0.97 and apart:
            drop = True  # a small line alone at the top of the page
        elif where == "top" and title_key and title_key in _key(text) and len(text) < len(title) + 12 and looks:
            drop = True  # "12   Title" or "Title   12"
        if drop:
            gone.add(id(ln))
    removed = 0
    for page in pages:
        keep = []
        for ln in page.lines:
            if id(ln) in gone or _LEADERS.search(ln.text):
                removed += 1
                continue
            keep.append(ln)
        page.lines = keep
    return removed


def _styled(ln: Line) -> bool:
    """Set in italics or capitals through and through (as running heads often are)."""
    solid = [s for s in ln.spans if s.text.strip()]
    letters = [ch for ch in ln.text if ch.isalpha()]
    return (bool(solid) and all(s.italic for s in solid)) or (len(letters) > 3 and all(ch.isupper() for ch in letters))


def _set_apart(page: PageText, ln: Line, leading: float, where: str = "top") -> bool:
    """A gap of more than a line and a half between ``ln`` and the text below it (a header) or above it (a footer)."""
    if where == "top":
        others = [o.top for o in page.lines if o.top > ln.top + 1]
        return not others or min(others) - ln.top > 1.6 * leading
    others = [o.top for o in page.lines if o.top < ln.top - 1]
    return not others or ln.top - max(others) > 1.6 * leading


# --- 3. footnotes ----------------------------------------------------------------------------------------------------

def take_notes(pages: list[PageText], body: float, leading: float) -> list[Note]:
    """Footnotes out of ``pages`` (in place) into end notes; the raised markers in the text get the note's id."""
    notes: list[Note] = []
    last: Note | None = None
    for page in pages:
        lines = page.lines
        block: list[Line] = []
        for ln in reversed(lines):
            if ln.size <= body * NOTE_SIZE and not _PAGE_NUMBER.match(ln.text.strip()):
                block.insert(0, ln)
            else:
                break
        if not block:
            continue
        rest = lines[:len(lines) - len(block)]
        if rest and block[0].top - rest[-1].top < 1.1 * leading:
            continue  # small lines that run on from the text: not notes
        found: list[Note] = []
        carry = last if last is not None and last.page == page.index - 1 else None
        target: Note | None = None
        ok = True
        for ln in block:
            m = _NOTE_START.match(ln.text)
            runs = _runs(ln.spans)
            if m:
                target = Note(id=len(notes) + len(found) + 1, marker=m.group(1), runs=_cut(runs, m.end()),
                              page=page.index)
                found.append(target)
            elif target is not None:
                _append(target.runs, runs, ln, None)
            elif carry is not None:
                target = carry  # a note running on from the page before
                _append(target.runs, runs, ln, None)
            else:
                ok = False
                break
        if not ok or target is None:
            continue
        page.lines = rest
        markers = {n.marker: n for n in found}
        for ln in rest:
            for sp in ln.spans:
                if sp.sup and sp.text.strip() in markers:
                    note = markers[sp.text.strip()]
                    note.referenced = True
                    sp.text = sp.text.strip()
                    sp.note = note.id
        notes += found
        last = target
    return notes


# --- 4. what each line is --------------------------------------------------------------------------------------------

@dataclass
class _Info:
    line: Line
    kind: str  # "body" | "heading" | "break" | "dropcap"
    level: int = 0
    indent: float = 0.0
    short: bool = False
    gap: float = 0.0  # distance from the line above on the same page (top to top); 0 at the top of a page
    first: bool = False  # first text line of its page


def _margins(pages: list[PageText], body: float) -> dict[int, tuple[float, float]]:
    """(left, right) text edges per page from its body lines; pages with few lines take those of the pages of the
    same side (even/odd)."""
    out: dict[int, tuple[float, float]] = {}
    by_side: dict[int, list[tuple[float, float]]] = {0: [], 1: []}
    for page in pages:
        lines = [ln for ln in page.lines if abs(ln.size - body) < 0.6 and len(ln.text) > 20]
        if len(lines) >= 4:
            xs = sorted(ln.x0 for ln in lines)
            left = statistics.median(xs[:max(1, len(xs) // 2)])
            left = min(left, Counter(round(x) for x in xs).most_common(1)[0][0])
            right = sorted(ln.x1 for ln in lines)[int(len(lines) * 0.85)]
            out[page.index] = (left, right)
            by_side[page.index % 2].append((left, right))
    for page in pages:
        if page.index not in out:
            side = by_side[page.index % 2] or by_side[1 - page.index % 2]
            if side:
                out[page.index] = (statistics.median(s[0] for s in side), statistics.median(s[1] for s in side))
            else:
                xs = [ln.x0 for ln in page.lines] or [0.0]
                out[page.index] = (min(xs), max([ln.x1 for ln in page.lines] or [page.width]))
    return out


_LABEL_END = re.compile(r"^\w+\s+(?:[IVXLCDM]{1,7}|\d{1,3})\.?$", re.I)


def _label_shaped(text: str, info: "_Info", centred: bool) -> bool:
    """A chapter label, not a sentence that starts with the same word ("Tom powiedział, że...", "Część ludzi..."):
    short, alone on its line (ending well before the margin, or centred), and no sentence end unless it is
    "Rozdział 4." / "Part IV.". """
    if len(text) > 80 or len(text.split()) > 8 or text.endswith((",", ";", "-")):
        return False
    if not (info.short or centred):
        return False
    return not text.endswith((".", "!", "?", "…", ":")) or bool(_LABEL_END.match(text))


def classify(pages: list[PageText], body: float, leading: float) -> list[_Info]:
    margins = _margins(pages, body)
    out: list[_Info] = []
    for page in pages:
        left, right = margins[page.index]
        prev: Line | None = None
        for n, ln in enumerate(page.lines):
            text = ln.text.strip()
            info = _Info(line=ln, kind="body", indent=ln.x0 - left, short=ln.x1 < right - 1.5 * body,
                         gap=ln.top - prev.top if prev is not None else 0.0, first=n == 0)
            centred = abs((ln.x0 + ln.x1) / 2 - (left + right) / 2) < 0.06 * (right - left) and ln.x0 > left + 2 * body
            solid = [s for s in ln.spans if s.text.strip() and not s.sup]
            all_bold = bool(solid) and all(s.bold for s in solid)
            alone = prev is None or info.gap > 1.5 * leading
            if len(text) == 1 and text.isalpha() and ln.size >= body * 1.8:
                info.kind = "dropcap"  # a large first letter: the start of the paragraph it opens
            elif _SCENE.match(text) and (centred or len(text) <= 5) and not _PAGE_NUMBER.match(text):
                info.kind = "break"
            elif len(text) <= MAX_HEADING and ln.size >= body * HEADING_SIZE:
                info.kind = "heading"
            elif _CHAPTER.match(text) and _label_shaped(text, info, centred) and ln.size >= body * 0.97 and \
                    (all_bold or centred or ln.size >= body * HEADING_SIZE or (prev is not None and alone)
                     or (prev is None and info.short)):
                info.kind = "heading"
            elif _ROMAN_OR_NUMBER.match(text) and (centred or all_bold) and alone:
                info.kind = "heading"  # "IV" or "12" alone over a chapter
            elif all_bold and len(text) <= 100 and alone and not text.endswith((",", ";")) and len(text.split()) <= 14 \
                    and (info.short or centred or prev is not None):
                info.kind = "heading"
            out.append(info)
            prev = ln
    # heading levels by size: the largest is 1; bold lines of the body size are the lowest level
    sizes = sorted({round(i.line.size) for i in out if i.kind == "heading"}, reverse=True)
    for info in out:
        if info.kind == "heading":
            info.level = min(3, sizes.index(round(info.line.size)) + 1) if sizes else 1
    if any(i.kind == "heading" and _CHAPTER.match(i.line.text.strip()) for i in out):
        # the chapter lines set the top level: a larger title page line must not push chapters to level 2
        top = min(i.level for i in out if i.kind == "heading" and _CHAPTER.match(i.line.text.strip()))
        for info in out:
            if info.kind == "heading":
                info.level = max(1, info.level - top + 1)
    return out


# --- 5 + 6. paragraphs and joined lines ------------------------------------------------------------------------------

def vocabulary(lines: list[Line]) -> tuple[Counter, Counter]:
    """(words, hyphenated words) of the book as written inside its lines (not at a line end, where a word may be
    cut), folded to lower case."""
    words: Counter[str] = Counter()
    hyphenated: Counter[str] = Counter()
    for ln in lines:
        found = _WORD.findall(ln.text)
        if ln.hyphen or ln.text.rstrip().endswith("-"):
            found = found[:-1]
        for w in found[1:] if len(found) > 1 else found:
            w = w.casefold()
            if "-" in w:
                hyphenated[w] += 1
                for part in w.split("-"):
                    words[part] += 1
            else:
                words[w] += 1
    return words, hyphenated


def keep_hyphen(left: str, right: str, words: Counter, hyphenated: Counter) -> bool:
    """Whether "left-" at a line end and "right" at the start of the next line stay one hyphenated word ("biało-czerwony")
    rather than one word cut by the typesetter ("przygo-towanie" -> "przygotowanie")."""
    lw = (_WORD.findall(left) or [""])[-1]
    rw = (_WORD.findall(right) or [""])[0]
    if not lw or not rw:
        return True  # "3-" + "4", "x-" + "(": nothing to join
    if right[:1].isupper() or right[:1].isdecimal() or lw.isupper():
        return True  # "Bielsko-Biała", "COVID-19", "PDF-y"
    joined, both = (lw + rw).casefold(), f"{lw}-{rw}".casefold()
    if words[joined] > hyphenated[both]:
        return False
    if hyphenated[both]:
        return True
    if len(lw) >= 3 and len(rw) >= 3 and words[lw.casefold()] and words[rw.casefold()] and lw.casefold().endswith("o"):
        return True  # two words of the book joined by a hyphen: "polsko-niemiecki"
    return False


def _runs(spans: list[Span]) -> list[Run]:
    return [Run(text=s.text, bold=s.bold, italic=s.italic, sup=s.sup, note=s.note) for s in spans]


def _cut(runs: list[Run], chars: int) -> list[Run]:
    """``runs`` without their first ``chars`` characters."""
    out: list[Run] = []
    for r in runs:
        if chars >= len(r.text):
            chars -= len(r.text)
            continue
        out.append(Run(r.text[chars:], r.bold, r.italic, r.sup, r.note))
        chars = 0
    return out


def _push(runs: list[Run], text: str, like: Run | None = None) -> None:
    if not text:
        return
    style = (like.bold, like.italic) if like is not None else (False, False)
    if runs and (runs[-1].bold, runs[-1].italic) == style and not runs[-1].sup and runs[-1].note is None:
        runs[-1].text += text
    else:
        runs.append(Run(text, *style))


def _append(runs: list[Run], more: list[Run], line: Line | None, vocab) -> None:
    """Appends the runs of the next line, joining the boundary (a cut word, a hyphenated one, a space)."""
    more = [Run(r.text, r.bold, r.italic, r.sup, r.note) for r in more if r.text]
    if not more:
        return
    while more and not more[0].sup and not more[0].text.strip():
        more.pop(0)
    if not more:
        return
    more[0].text = more[0].text.lstrip() if not more[0].sup else more[0].text
    if not runs:
        runs.extend(more)
        return
    last = runs[-1]
    tail = last.text.rstrip()
    if tail.endswith("-") and not tail.endswith(("--", " -")) and more[0].text[:1].isalnum():
        words, hyphenated = vocab or (Counter(), Counter())
        if keep_hyphen(tail[:-1], more[0].text, words, hyphenated):
            last.text = tail
        else:
            last.text = tail[:-1]
    elif tail.endswith(("—", "–")) and not tail[-2:-1].isspace() and len(tail) > 1:
        last.text = tail  # "słowo—" + "dalej": the printed form, no space added
    else:
        last.text = tail + " "
    for r in more:
        if runs and (runs[-1].bold, runs[-1].italic) == (r.bold, r.italic) and not r.sup and not runs[-1].sup \
                and r.note is None and runs[-1].note is None:
            runs[-1].text += r.text
        else:
            runs.append(r)


def _strip_runs(runs: list[Run]) -> list[Run]:
    while runs and not runs[-1].text.strip() and runs[-1].note is None:
        runs.pop()
    if runs:
        runs[-1].text = runs[-1].text.rstrip()
        runs[0].text = runs[0].text.lstrip()
    return [r for r in runs if r.text or r.note is not None]


def _plain_styles(lines: list[Line], body: float) -> tuple[bool, bool]:
    """(bold is the body's own style, italic is): then marking it in the EPUB says nothing."""
    total = bold = italic = 0
    for ln in lines:
        if abs(ln.size - body) > 0.6:
            continue
        for s in ln.spans:
            n = len(s.text.strip())
            total += n
            bold += n if s.bold else 0
            italic += n if s.italic else 0
    return (total > 0 and bold > total * 0.5), (total > 0 and italic > total * 0.5)


def paragraphs(infos: list[_Info], pictures: dict[int, list[Picture]], body: float, leading: float,
               vocab) -> list[Block]:
    blocks: list[Block] = []
    para: Block | None = None
    prev: _Info | None = None
    pending = {k: sorted(v, key=lambda p: p.top) for k, v in pictures.items()}

    def flush() -> None:
        nonlocal para
        if para is not None:
            para.runs = _strip_runs(para.runs)
            if para.runs:
                blocks.append(para)
        para = None

    def pictures_before(page: int, top: float | None) -> None:
        waiting = pending.get(page) or []
        while waiting and (top is None or waiting[0].top <= top):
            pic = waiting.pop(0)
            flush()
            blocks.append(Block(kind="image", image=pic.name, page=page))

    last_page = None
    glue = False  # the line after a drop cap goes on from its letter without a space
    for info in infos:
        ln = info.line
        if last_page is not None and ln.page != last_page:
            for page in sorted(p for p in pending if last_page <= p < ln.page):
                pictures_before(page, None)
        last_page = ln.page
        pictures_before(ln.page, ln.top)
        if info.kind == "dropcap":
            flush()
            para = Block(kind="p", page=ln.page, runs=[Run(ln.text.strip())])
            glue = True
            prev = info
            continue
        if glue and info.kind == "body" and para is not None:
            more = _runs(ln.spans)
            more[0].text = more[0].text.lstrip()
            para.runs.extend(more)
            glue = False
            prev = info
            continue
        glue = False
        if info.kind == "break":
            flush()
            if blocks and blocks[-1].kind != "break":
                blocks.append(Block(kind="break", runs=[Run(ln.text.strip())], page=ln.page))
            prev = info
            continue
        if info.kind == "heading":
            flush()
            text = ln.text.strip()
            last = blocks[-1] if blocks else None
            if last is not None and last.kind == "h" and prev is not None and prev.kind == "heading" \
                    and (ln.page == prev.line.page and info.gap < 4 * leading):
                last.parts = (last.parts or [last.text]) + [text]
                last.level = min(last.level, info.level)
                last.runs = [Run(_join_parts(last.parts))]
            else:
                blocks.append(Block(kind="h", runs=[Run(text)], level=info.level, page=ln.page))
            prev = info
            continue
        # a caption under a picture: small or italic, centred, right below it
        if blocks and blocks[-1].kind == "image" and para is None and blocks[-1].caption is None \
                and blocks[-1].page == ln.page and len(ln.text) < 200 and \
                (ln.size < body * 0.97 or all(s.italic for s in ln.spans if s.text.strip())) and info.indent > body:
            blocks[-1].caption = _strip_runs(_runs(ln.spans))
            prev = info
            continue
        new = para is None or prev is None or prev.kind not in ("body", "dropcap") \
            or _starts_paragraph(info, prev, body, leading)
        if new:
            flush()
            para = Block(kind="p", page=ln.page)
            _append(para.runs, _runs(ln.spans), ln, vocab)
        else:
            _append(para.runs, _runs(ln.spans), ln, vocab)
        prev = info
    flush()
    for page in sorted(pending):
        pictures_before(page, None)
    for n, b in enumerate(blocks, start=1):
        b.id = n
    return blocks


def _join_parts(parts: list[str]) -> str:
    out = parts[0]
    for p in parts[1:]:
        out = out.rstrip() + ("" if out.rstrip().endswith(tuple(".:!?–—-")) else ".") + " " + p.strip()
    return out


def _starts_paragraph(info: _Info, prev: _Info, body: float, leading: float) -> bool:
    ln, before = info.line, prev.line
    indented = body * 0.6 < info.indent < body * 8
    if abs(ln.size - before.size) > 0.15 * body:
        return True
    ended = before.text.rstrip().endswith(TERMINAL)
    if ln.page != before.page:  # over a page break: the new page says whether a paragraph starts
        return indented or (prev.short and ended)
    if info.gap > 1.45 * leading:
        return True
    if indented and not (prev.indent > body * 0.6 and abs(prev.indent - info.indent) < 1):
        return True
    return prev.short and ended


# --- the whole book --------------------------------------------------------------------------------------------------

def reflow(pages: list[PageText], *, title: str = "") -> Document:
    """The book's structure from its pages (``pages`` are changed: headers and notes are taken out)."""
    for page in pages:
        order_lines(page)
        drop_backgrounds(page)
    lines = [ln for p in pages for ln in p.lines]
    body, leading = body_metrics(lines)
    vocab = vocabulary(lines)
    dropped = drop_running(pages, body, leading, title) + drop_printed_contents(pages)
    notes = take_notes(pages, body, leading)
    infos = classify(pages, body, leading)
    plain_bold, plain_italic = _plain_styles([i.line for i in infos if i.kind == "body"], body)
    blocks = paragraphs(infos, {p.index: list(p.pictures) for p in pages if p.pictures}, body, leading, vocab)
    for b in blocks:
        for r in b.runs:
            if plain_bold or b.kind == "h":
                r.bold = False
            if plain_italic or b.kind == "h":
                r.italic = False
    for n in notes:
        for r in n.runs:
            r.bold = r.bold and not plain_bold
            r.italic = r.italic and not plain_italic
    stats = {"pages": len(pages), "body_size": body, "running_lines": dropped, "notes": len(notes),
             "headings": sum(1 for b in blocks if b.kind == "h"), "paragraphs": sum(1 for b in blocks if b.kind == "p"),
             "pictures": sum(1 for b in blocks if b.kind == "image"),
             "chars": sum(len(b.text) for b in blocks)}
    return Document(blocks=blocks, notes=notes, stats=stats)


def document_json(doc: Document) -> dict:
    return {"blocks": [asdict(b) for b in doc.blocks], "notes": [asdict(n) for n in doc.notes], "stats": doc.stats}


def document_from_json(data: dict) -> Document:
    def runs(items):
        return [Run(**r) for r in items or []]

    blocks = [Block(**{**b, "runs": runs(b.get("runs")), "caption": runs(b["caption"]) if b.get("caption") else None})
              for b in data.get("blocks", [])]
    notes = [Note(**{**n, "runs": runs(n.get("runs"))}) for n in data.get("notes", [])]
    return Document(blocks=blocks, notes=notes, stats=data.get("stats") or {})
