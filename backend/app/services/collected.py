"""Which single issues does a TPB / omnibus collect?

Collected editions print it in the indicia (copyright) page, e.g.::

    Originally published in single magazine form as THE AMAZING SPIDER-MAN #1-6.
    Contains material originally published in magazine form as SAGA #1-6.
    Zawiera materiały opublikowane pierwotnie w zeszytach BATMAN #1-7 i ANNUAL #1.

Text comes from (in order): ComicInfo summary/notes, ComicVine description,
the PDF text layer and finally OCR (tesseract) of the first/last pages.
"""

import logging
import re
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageOps

from . import collected_text, fan_made, ocr, page_contents
from .archive import PdfContainer, open_container
from .collected_text import IssueRange, Reading
from .images import open_image

log = logging.getLogger(__name__)

# ``Comic.collected_source`` of a list the AI gave (0.46, "Recalculate coverage"): "ai" from what the model knows,
# AI_WEB found with a web search (its pages in ``Comic.collected_sources_json``)
AI, AI_WEB = "ai", "ai_web"
PAGES = "pages"  # ... and of one read from the names of the pages (``page_contents``)
# the second, closer look at a page (``_read_closely``)
OVERLAP = 0.12  # of a part's size, so that no line is cut in two
TILED_WIDTH = 4000  # pixels the whole page is enlarged to (at most twice)
CLOSE_PAGES = 3
PRINTED = 12  # words of four letters or more: a page of print, not a drawing
_LONG_WORD = re.compile(r"[^\W\d_]{4,}")


def parse_collected(text: str, own: str = "") -> tuple[list[IssueRange], str | None]:
    """Returns (ranges, matched_sentence): the best list in ``text`` (``collected_text.read``)."""
    got = collected_text.read(text, own)
    return got.ranges, got.sentence


def own_name(comic) -> str:
    """The names a comic goes by, a line each: its real list usually repeats one of them."""
    return "\n".join(x for x in (comic.series_name, comic.edition_line, comic.title, comic.file_name,
                                comic.original_name) if x)


def ranges_to_json(ranges: list[IssueRange]) -> list[dict]:
    return [{"title": r.title, "start": r.start, "end": r.end, "year": r.year, "label": r.label()} for r in ranges]


# --- OCR ---------------------------------------------------------------------

def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def langs_for(comic, configured: str) -> str:
    """The languages to read ``comic`` with, of the ``configured`` ones ("eng+pol"): an English book is read with
    English alone, a quarter faster and no worse. Any other book with all of them (its list may name the originals)."""
    return "eng" if comic.language == "en" and "eng" in configured.split("+") else configured


def _tesseract(img: Image.Image, langs: str, layout: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "page.pgm"  # plain grey pixels: packing a large page as PNG took half as long as reading it
        img.convert("L").save(src)
        return ocr.text(str(src), ["-l", langs, "--psm", layout], timeout=120)


def _ocr_image(data: bytes, langs: str) -> str:
    img = open_image(data).convert("L")
    if img.width < 1400:
        factor = 1400 / img.width
        img = img.resize((1400, int(img.height * factor)))
    return _tesseract(img, langs, "3")


def _tiles(img: Image.Image):
    """The page in six overlapping parts, each enlarged and twice: light letters on dark, then dark letters on light.
    The lightest and the darkest of the three colours keep coloured letters apart from the drawing behind them. All
    parts come the first way before any comes the second: most lists over a drawing are printed light, and the search
    ends at a certain one."""
    img = img.convert("RGB")
    columns, rows = (3, 2) if img.width > img.height else (2, 3)
    wide, high = img.width / columns, img.height / rows
    scale = min(2.0, max(1.0, TILED_WIDTH / img.width))

    def part(row: int, column: int) -> tuple[Image.Image, ...]:
        out = img.crop((int(max(0, (column - OVERLAP) * wide)), int(max(0, (row - OVERLAP) * high)),
                        int(min(img.width, (column + 1 + OVERLAP) * wide)),
                        int(min(img.height, (row + 1 + OVERLAP) * high))))
        if scale > 1:
            out = out.resize((int(out.width * scale), int(out.height * scale)), Image.Resampling.LANCZOS)
        return out.split()

    places = [(row, column) for row in range(rows) for column in range(columns)]
    for place in places:
        red, green, blue = part(*place)
        yield ImageOps.invert(ImageOps.autocontrast(ImageChops.darker(ImageChops.darker(red, green), blue), cutoff=1))
    for place in places:
        red, green, blue = part(*place)
        yield ImageOps.autocontrast(ImageChops.lighter(ImageChops.lighter(red, green), blue), cutoff=1)


def _read_closely(data: bytes, langs: str, own: str, seen: list[str] | None) -> Reading:
    """The small print over a drawing that a whole page's OCR misses (a back cover): the page part by part."""
    best = Reading()
    for part in _tiles(open_image(data)):
        text = _tesseract(part, langs, "11")
        if seen is not None:
            seen.append(text)
        got = collected_text.read(text, own)
        if got.rank > best.rank:
            best = got
        if best.score >= collected_text.CERTAIN:
            break
    return best


def candidate_pages(page_count: int) -> list[int]:
    """Indicia usually sits on pages 2-6 or in the last few pages."""
    front = list(range(1, min(page_count, 8)))
    back = list(range(max(len(front) + 1, page_count - 5), page_count))
    return front + back[::-1]


def _close_pages(pages: list[int], texts: dict[int, str]) -> list[int]:
    """The pages worth a second, closer look: the back cover (the last page; some files keep it behind the front cover)
    and their neighbours, when the first look found print on them and not only a drawing."""
    if not pages:
        return []
    order = dict.fromkeys([max(pages), pages[0], max(pages) - 1, *pages[1:2]])
    return [i for i in order if i in texts and len(_LONG_WORD.findall(texts[i])) >= PRINTED][:CLOSE_PAGES]


def find_in_file(path: Path, page_names: list[str], page_count: int, langs: str, use_ocr: bool,
                 seen: list[str] | None = None, own: str = ""):
    """Returns (ranges, sentence, source) or ([], None, None). ``seen`` (0.31): every page text read on the way (the
    PDF text layer, the OCR of each page) is appended to it, so the ISBN printed on the indicia page comes from the
    same pass (services/isbn.py), never from a second OCR. ``own``: the book's name, which its real list repeats.

    The best list of all candidate pages wins (a page of credits or of other books can look like one); the search ends
    early only at a list that is certain. Without a certain one the names of the pages decide when they are those of
    single issues (``page_contents``); else, when no page has a list, a few pages are read again part by part. The
    pages of a fan-made book speak of the books they were taken from: there the names come first."""
    named = page_contents.from_names(page_names, own)
    from_names = (named, page_contents.sentence(named), PAGES)
    if named and fan_made.named(own):
        return from_names
    pages = candidate_pages(page_count)
    is_pdf = not page_names
    if is_pdf:
        with PdfContainer(path) as pdf:
            texts = [pdf.page_text(i) for i in pages]
        if seen is not None:
            seen.extend(texts)
        got = max((collected_text.read(t, own) for t in texts), key=lambda r: r.rank, default=Reading())
        if not got.ranges:
            got = collected_text.read("\n".join(texts), own)
        if got.ranges:
            return got.ranges, got.sentence, "pdf_text"
    if not use_ocr or not tesseract_available():
        return from_names if named else ([], None, None)
    container = PdfContainer(path) if is_pdf else open_container(path)
    with container:
        prefetched: dict[str, bytes] | None = None
        if not is_pdf and container.solid:
            # one decompression pass for all candidate pages instead of one per page
            try:
                prefetched = container.read_many([page_names[i] for i in pages])
            except Exception as exc:  # noqa: BLE001 - fall back to per-page reads
                log.debug("Batch read failed for %s: %s", path, exc)

        def page(i: int) -> bytes | None:
            if is_pdf:
                return container.render(i, target_width=2000)
            return prefetched.get(page_names[i]) if prefetched is not None else container.read(page_names[i])

        best, texts = Reading(), {}
        for i in pages:
            try:
                data = page(i)
                if data is None:
                    continue
                texts[i] = _ocr_image(data, langs)
            except Exception as exc:  # corrupt page, OCR crash...
                log.debug("OCR failed for %s page %s: %s", path, i, exc)
                continue
            if seen is not None:
                seen.append(texts[i])
            got = collected_text.read(texts[i], own)
            if got.rank > best.rank:
                best = got
            if best.score >= collected_text.CERTAIN:
                break
        if named and best.score < collected_text.CERTAIN:
            return from_names
        if not best.ranges:
            for i in _close_pages(pages, texts):
                try:
                    data = page(i)
                    got = _read_closely(data, langs, own, seen) if data is not None else Reading()
                except Exception as exc:  # noqa: BLE001 - a corrupt page, as above
                    log.debug("Close OCR failed for %s page %s: %s", path, i, exc)
                    continue
                if got.rank > best.rank:
                    best = got
                if best.score >= collected_text.CERTAIN:
                    break
    return (best.ranges, best.sentence, "ocr") if best.ranges else ([], None, None)


# --- ComicVine ---------------------------------------------------------------------------------------------

def from_comicvine(cv, comic) -> tuple[list[IssueRange], str | None]:
    """The ranges the ComicVine text of the comic's issue (or, without one, of its volume) names, and the sentence
    they came from. Shared by the coverage editor's "From ComicVine" (``POST /comics/{id}/collected/suggest``) and
    "Recalculate coverage" (0.46). Answers are cached in ``cv_cache``: asking again costs no API call. Raises
    ComicVineError like ``ComicVine`` does."""
    from .comicvine import metadata_from_issue, metadata_from_volume

    if comic.cv_issue_id:
        text = metadata_from_issue(cv.issue(comic.cv_issue_id), None).description or ""
    elif comic.cv_volume_id:
        text = metadata_from_volume(cv.volume(comic.cv_volume_id)).description or ""
    else:
        return [], None
    return parse_collected(text)
