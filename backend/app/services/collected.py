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
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .archive import PdfContainer, open_container
from .images import open_image

log = logging.getLogger(__name__)

# ``Comic.collected_source`` of a list the AI gave (0.46, "Recalculate coverage"): "ai" from what the model knows,
# AI_WEB found with a web search (its pages in ``Comic.collected_sources_json``)
AI, AI_WEB = "ai", "ai_web"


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


_TRIGGER = re.compile(
    r"(?:"
    r"originally\s+published\s+(?:in\s+(?:single\s+)?(?:magazine|comic\s*book)\s+form\s+)?(?:as|in)"
    r"|contains?\s+material\s+originally\s+published\s+(?:in\s+(?:single\s+)?magazine\s+form\s+)?(?:as|in)"
    r"|collect(?:s|ing|ed\s+in|ed)?(?:\s+issues)?"
    r"|reprint(?:s|ing)"
    r"|(?:zawiera|obejmuje|zawieraj[aą]cy)\s+(?:materia[łl]y\s+|zeszyty\s+|numery\s+|komiksy\s+)?"
    r"(?:(?:opublikowane|wydane)\s+)?(?:(?:pierwotnie|oryginalnie)\s+)?(?:w\s+zeszytach|w\s+magazynach|jako|w)?"
    r"|(?:pierwotnie|oryginalnie)\s+(?:opublikowan[eoay]|wydan[eoay])\s+(?:w\s+zeszytach\s+|w\s+|jako\s+)?"
    r")\b",
    re.I,
)
_STOP = re.compile(
    r"copyright|©|\(c\)\s*\d|all\s+rights|first\s+printing|printed\s+in|wszelkie\s+prawa|"
    r"wydanie\s+i\b|isbn|published\s+by|\n\s*\n",
    re.I,
)
_RANGE = re.compile(
    r"(?:#|\bno\.?\s*|\bnos\.?\s*|\bissues?\s+|\bnr\.?\s*)?(\d{1,4}(?:\.\d)?)(?:\s*[-–—]\s*#?(\d{1,4}))?",
    re.I,
)


def _clean_title(raw: str) -> tuple[str, int | None]:
    year = None
    if m := re.search(r"\((19\d\d|20\d\d)\)", raw):
        year = int(m.group(1))
        raw = raw[: m.start()] + raw[m.end():]
    raw = re.sub(r"\b(issues?|nos?\.?|nr\.?|numbers?|zeszyt(?:y|ach)?|the\s+comic\s+book)\b", " ", raw, flags=re.I)
    raw = re.sub(r"[#\s]+$", "", raw)
    raw = re.sub(r"^\s*(?:and|&|i|oraz|as|in|w)\s+", "", raw, flags=re.I)
    title = re.sub(r"\s+", " ", raw).strip(" ,.:;-–")
    if title.isupper() and len(title) > 3:
        title = re.sub(r"[A-Z0-9']+", lambda m: m.group(0).capitalize(), title)
        title = re.sub(r"(?<=\s)(Of|The|And|In|A|An)\b", lambda m: m.group(1).lower(), title)
        title = re.sub(r"\bX-men\b", "X-Men", title)
    return title, year


def parse_collected(text: str) -> tuple[list[IssueRange], str | None]:
    """Returns (ranges, matched_sentence)."""
    if not text:
        return [], None
    flat = text.replace("’", "'")
    for trig in _TRIGGER.finditer(flat):
        chunk = flat[trig.end(): trig.end() + 500]
        if stop := _STOP.search(chunk):
            chunk = chunk[: stop.start()]
        # sentence end: ". " followed by an uppercase word that is not part of a title list
        if end := re.search(r"\.\s+(?=[A-Z][a-z])", chunk):
            chunk = chunk[: end.start()]
        ranges = _ranges_from_chunk(chunk)
        if ranges:
            sentence = (flat[trig.start(): trig.end()] + chunk).strip()
            return ranges, re.sub(r"\s+", " ", sentence)[:400]
    return [], None


def _ranges_from_chunk(chunk: str) -> list[IssueRange]:
    out: list[IssueRange] = []
    last_title = ""
    last_year = None
    segments = re.split(r",|;|\band\b|\boraz\b|\s&\s|\si\s", chunk.replace("\n", " "))
    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        seg_year = None
        if ym := re.search(r"\((19\d\d|20\d\d)\)", seg):
            seg_year = int(ym.group(1))
            seg = seg[: ym.start()] + " " + seg[ym.end():]
        has_marker = "#" in seg or re.search(r"\b(no|nos|nr|issues?)\b", seg, re.I)
        m = re.search(r"#\s*" + _RANGE.pattern, seg, re.I) if "#" in seg else _RANGE.search(seg)
        if not m:
            continue
        head = seg[: m.start()]
        title, year = _clean_title(head)
        year = year or seg_year
        if not title and not last_title:
            continue
        if title and not has_marker and not re.search(r"[A-Z]{2,}", head):
            # "published in 2012" etc. — numbers without '#' need an UPPERCASE title
            continue
        start = m.group(1)
        if not has_marker and int(float(start)) > 999:
            continue
        if title:
            last_title, last_year = title, year
        out.append(IssueRange(title=title or last_title, start=start, end=m.group(2), year=year or last_year))
        # further ranges in the same segment: "#1-6, #8"
        for extra in _RANGE.finditer(seg, m.end()):
            if "#" in seg[m.end(): extra.end()]:
                out.append(IssueRange(title=out[-1].title, start=extra.group(1), end=extra.group(2), year=out[-1].year))
    # de-duplicate, keep order
    seen, unique = set(), []
    for r in out:
        key = (r.title.lower(), r.start, r.end)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def ranges_to_json(ranges: list[IssueRange]) -> list[dict]:
    return [asdict(r) | {"label": r.label()} for r in ranges]


# --- OCR ---------------------------------------------------------------------

def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def _ocr_image(data: bytes, langs: str) -> str:
    img = open_image(data).convert("L")
    if img.width < 1400:
        factor = 1400 / img.width
        img = img.resize((1400, int(img.height * factor)))
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "page.png"
        img.save(src)
        try:
            res = subprocess.run(
                ["tesseract", str(src), "stdout", "-l", langs, "--psm", "3"],
                capture_output=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ""
    return res.stdout.decode("utf-8", "ignore")


def candidate_pages(page_count: int) -> list[int]:
    """Indicia usually sits on pages 2-6 or in the last few pages."""
    front = list(range(1, min(page_count, 8)))
    back = list(range(max(len(front) + 1, page_count - 5), page_count))
    return front + back[::-1]


def find_in_file(path: Path, page_names: list[str], page_count: int, langs: str, use_ocr: bool,
                 seen: list[str] | None = None):
    """Returns (ranges, sentence, source) or ([], None, None). ``seen`` (0.31): every page text read on the way (the
    PDF text layer, the OCR of each page) is appended to it, so the ISBN printed on the indicia page comes from the
    same pass (services/isbn.py), never from a second OCR."""
    pages = candidate_pages(page_count)
    is_pdf = not page_names
    if is_pdf:
        with PdfContainer(path) as pdf:
            texts = [pdf.page_text(i) for i in pages]
        if seen is not None:
            seen.extend(texts)
        ranges, sentence = parse_collected("\n".join(texts))
        if ranges:
            return ranges, sentence, "pdf_text"
    if not use_ocr or not tesseract_available():
        return [], None, None
    container = PdfContainer(path) if is_pdf else open_container(path)
    with container:
        prefetched: dict[str, bytes] | None = None
        if not is_pdf and container.solid:
            # one decompression pass for all candidate pages instead of one per page
            try:
                prefetched = container.read_many([page_names[i] for i in pages])
            except Exception as exc:  # noqa: BLE001 - fall back to per-page reads
                log.debug("Batch read failed for %s: %s", path, exc)
        for i in pages:
            try:
                if is_pdf:
                    data = container.render(i, target_width=2000)
                elif prefetched is not None:
                    data = prefetched.get(page_names[i])
                    if data is None:
                        continue
                else:
                    data = container.read(page_names[i])
                text = _ocr_image(data, langs)
            except Exception as exc:  # corrupt page, OCR crash...
                log.debug("OCR failed for %s page %s: %s", path, i, exc)
                continue
            if seen is not None:
                seen.append(text)
            ranges, sentence = parse_collected(text)
            if ranges:
                return ranges, sentence, "ocr"
    return [], None, None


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
