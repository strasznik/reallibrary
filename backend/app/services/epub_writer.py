"""An EPUB 3 from a reflowed document (services/pdf_reflow.py): the package an e-reader expects.

* ``mimetype`` first and stored, ``META-INF/container.xml``, the package document ``OEBPS/content.opf`` (title,
  authors, language, ISBN, publisher, date, description, ``dcterms:modified``, a stable identifier, the cover);
* one XHTML file per chapter (split at the top heading level; a long stretch without headings is split by size so
  readers stay quick), a cover page, end notes with links both ways;
* the table of contents twice: the EPUB 3 navigation document (``nav.xhtml``) and the NCX for older readers;
* one small stylesheet: left-aligned text with indented paragraphs (no justification: readers without hyphenation
  for the language leave wide gaps), centred headings, figures that fit the screen.

The text is escaped, never changed. ``GENERATOR`` marks the file as made by this conversion (book_quality labels it
"converted").
"""

from __future__ import annotations

import html
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .pdf_reflow import Block, Document, Run

GENERATOR = "RealLibrary PDF to EPUB"
SPLIT_CHARS = 120_000  # characters of text per file at most (a long chapter is continued in the next file)
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")

CSS = """body { margin: 0 4%; line-height: 1.45; text-align: left; hyphens: auto; -webkit-hyphens: auto; }
p { margin: 0; text-indent: 1.4em; orphans: 2; widows: 2; }
h1 + p, h2 + p, h3 + p, .scene + p, .figure + p, .title + p, p.first { text-indent: 0; }
h1, h2, h3 { text-align: center; text-indent: 0; hyphens: none; -webkit-hyphens: none; line-height: 1.25;
  page-break-after: avoid; break-after: avoid; font-weight: bold; }
h1 { font-size: 1.5em; margin: 2.5em 0 1.2em; }
h2 { font-size: 1.25em; margin: 1.8em 0 0.9em; }
h3 { font-size: 1.08em; margin: 1.4em 0 0.7em; }
h1 .part, h2 .part, h3 .part { display: block; font-size: 0.8em; font-weight: normal; margin-top: 0.35em; }
.title { text-align: center; text-indent: 0; margin: 3em 0 2em; }
.title .part { display: block; text-indent: 0; }
.title .part:first-child { font-size: 1.6em; font-weight: bold; margin-bottom: 0.6em; }
.scene { text-align: center; text-indent: 0; margin: 1em 0; }
.figure { text-align: center; text-indent: 0; margin: 1em 0; page-break-inside: avoid; break-inside: avoid; }
.figure img { max-width: 100%; max-height: 95vh; }
.caption { font-size: 0.88em; font-style: italic; text-indent: 0; text-align: center; margin-top: 0.3em; }
sup { font-size: 0.7em; line-height: 0; }
a.noteref { text-decoration: none; }
.notes ol { padding-left: 1.6em; }
.notes li { font-size: 0.92em; margin-bottom: 0.5em; text-align: left; }
.cover { margin: 0; padding: 0; text-align: center; }
.cover img { max-width: 100%; max-height: 100vh; }
"""

LABELS = {"pl": {"notes": "Przypisy", "contents": "Spis treści", "cover": "Okładka", "start": "Początek",
                 "back": "Wróć do tekstu"},
          "en": {"notes": "Notes", "contents": "Contents", "cover": "Cover", "start": "Start",
                 "back": "Back to the text"}}


@dataclass
class Meta:
    title: str
    authors: list[str] = field(default_factory=list)
    language: str = "en"
    isbn: str | None = None
    publisher: str | None = None
    year: int | None = None
    description: str | None = None
    identifier: str | None = None  # stable urn:uuid (else a new one)


def esc(text: str) -> str:
    return html.escape(_XML_BAD.sub("", text), quote=True)


def _labels(lang: str) -> dict:
    return LABELS.get((lang or "en")[:2].lower(), LABELS["en"])


def _runs_html(runs: list[Run], note_file: str) -> str:
    out = []
    for r in runs:
        text = esc(r.text)
        if r.note is not None:
            out.append(f'<sup><a class="noteref" epub:type="noteref" id="ref-{r.note}" '
                       f'href="{note_file}#note-{r.note}">{text}</a></sup>')
            continue
        if r.sup:
            text = f"<sup>{text}</sup>"
        if r.italic:
            text = f"<em>{text}</em>"
        if r.bold:
            text = f"<strong>{text}</strong>"
        out.append(text)
    return "".join(out)


def _key(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def is_title(block: Block, title: str) -> bool:
    """The title page's heading (the book's title, with its author under it): shown, not an entry of the contents."""
    first = (block.parts or [block.text])[0]
    return block.kind == "h" and bool(title) and _key(first) == _key(title)


@dataclass
class _File:
    name: str
    blocks: list[Block]
    heading: Block | None


def split_files(doc: Document, title: str) -> list[_File]:
    """Chapters as files: a new file at each heading of the top level (or the second level when the top one names
    only one heading), the front matter before the first chapter in a file of its own, long stretches split by size."""
    heads = [b for b in doc.blocks if b.kind == "h" and not is_title(b, title)]
    levels = sorted({b.level for b in heads})
    split_at = levels[0] if levels else 0
    if levels and sum(1 for b in heads if b.level == split_at) < 2 and len(levels) > 1:
        split_at = levels[1]
    files: list[_File] = []
    cur: list[Block] = []
    head: Block | None = None
    size = 0

    def close() -> None:
        nonlocal cur, head, size
        if cur:
            files.append(_File(name=f"text/ch{len(files) + 1:03d}.xhtml", blocks=cur, heading=head))
        cur, head, size = [], None, 0

    for b in doc.blocks:
        if b.kind == "h" and not is_title(b, title) and b.level <= split_at:
            close()
            head = b
        elif size > SPLIT_CHARS and b.kind in ("p", "xhtml"):
            close()
        cur.append(b)
        size += len(b.text) or len(b.html or "")
    close()
    return files


def _xhtml(title: str, lang: str, body: str) -> str:
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
            f'xml:lang="{esc(lang)}" lang="{esc(lang)}">\n<head>\n<meta charset="utf-8"/>\n<title>{esc(title)}</title>\n'
            '<link rel="stylesheet" type="text/css" href="../style.css"/>\n</head>\n'
            f"<body>\n{body}\n</body>\n</html>\n")


def _heading_html(b: Block, anchor: str) -> str:
    tag = f"h{max(1, min(3, b.level or 1))}"
    parts = b.parts or [b.text]
    inner = esc(parts[0]) + "".join(f'<span class="part">{esc(p)}</span>' for p in parts[1:])
    return f'<{tag} id="{anchor}">{inner}</{tag}>'


def _block_html(b: Block, title: str, note_file: str, pictures: dict[str, str]) -> str:
    if b.kind == "xhtml":
        return b.html or ""
    if b.kind == "h":
        if is_title(b, title):
            parts = b.parts or [b.text]
            return '<div class="title">' + "".join(f'<p class="part">{esc(p)}</p>' for p in parts) + "</div>"
        return _heading_html(b, f"h{b.id}")
    if b.kind == "break":
        return f'<p class="scene">{esc(b.text) or "* * *"}</p>'
    if b.kind == "image":
        src = pictures.get(b.image or "")
        if not src:
            return ""
        cap = f'<p class="caption">{_runs_html(b.caption, note_file)}</p>' if b.caption else ""
        alt = esc("".join(r.text for r in b.caption)) if b.caption else ""
        return f'<div class="figure"><img src="../{src}" alt="{alt}"/>{cap}</div>'
    return f"<p>{_runs_html(b.runs, note_file)}</p>"


IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
               ".svg": "image/svg+xml", ".webp": "image/webp"}


def write_epub(dest: Path, doc: Document, meta: Meta, *, pictures_dir: Path | None = None,
               cover: bytes | None = None, extra_pictures: dict[str, bytes] | None = None,
               generator: str = GENERATOR,
               modified: datetime | None = None) -> dict:
    """Writes the EPUB to ``dest`` (a new file). Returns what it holds: chapters, toc entries, notes, pictures.
    ``extra_pictures``: files the "xhtml" blocks link (``images/<name>`` -> bytes). ``modified`` (naive UTC) makes the file
    the same bytes every time it is written from the same input (``dcterms:modified`` and the ZIP entries' times;
    with ``meta.identifier`` set): an e-reader's KOSync "Binary" matching finds a rebuilt copy again."""
    lang = (meta.language or "en").strip() or "en"
    labels = _labels(lang)
    title = meta.title.strip() or "Untitled"
    files = split_files(doc, title)
    note_file = "notes.xhtml"
    pictures: dict[str, str] = {}
    picture_data: dict[str, bytes] = {}
    for b in doc.blocks:
        if b.kind == "image" and b.image and pictures_dir is not None and b.image not in pictures:
            src = pictures_dir / b.image
            if src.is_file():
                href = f"images/{b.image}"
                pictures[b.image] = href
                picture_data[href] = src.read_bytes()

    for href, data in (extra_pictures or {}).items():
        picture_data["images/" + href.split("/")[-1]] = data

    # which file holds which note reference (for the way back)
    ref_file: dict[int, str] = {}
    for f in files:
        for b in f.blocks:
            for r in b.runs:
                if r.note is not None:
                    ref_file.setdefault(r.note, f.name)

    texts: dict[str, str] = {}
    for f in files:
        name = f.heading.text if f.heading is not None else title
        body = "\n".join(h for b in f.blocks if (h := _block_html(b, title, note_file, pictures)))
        section = "chapter" if f.heading is not None else "frontmatter" if f is files[0] else "bodymatter"
        texts[f.name] = _xhtml(name, lang, f'<section epub:type="{section}">\n{body}\n</section>')
    if doc.notes:
        items = []
        for n in doc.notes:
            back = f' <a href="{ref_file[n.id].removeprefix("text/")}#ref-{n.id}">↩</a>' if n.id in ref_file else ""
            items.append(f'<li id="note-{n.id}" epub:type="endnote"><p>{_runs_html(n.runs, note_file)}{back}</p></li>')
        texts["text/" + note_file] = _xhtml(labels["notes"], lang, (
            f'<section epub:type="endnotes" class="notes">\n<h1 id="notes">{esc(labels["notes"])}</h1>\n<ol>\n'
            + "\n".join(items) + "\n</ol>\n</section>"))

    # contents: every heading but the title page's, nested by level
    toc: list[tuple[int, str, str]] = []  # (level, label, href)
    for f in files:
        for b in f.blocks:
            if b.kind == "h" and not is_title(b, title):
                toc.append((b.level or 1, b.text, f"{f.name}#h{b.id}"))
    if doc.notes:
        toc.append((min((t[0] for t in toc), default=1), labels["notes"], f"text/{note_file}#notes"))
    if not toc:
        toc.append((1, title, files[0].name if files else "text/cover.xhtml"))

    ident = meta.identifier or f"urn:uuid:{uuid.uuid4()}"
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
                '<item id="css" href="style.css" media-type="text/css"/>']
    spine = []
    if cover:
        manifest.append('<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" '
                        'properties="cover-image"/>')
        manifest.append('<item id="cover" href="text/cover.xhtml" media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="cover"/>')
        texts["text/cover.xhtml"] = _xhtml(labels["cover"], lang, (
            f'<div class="cover"><img src="../images/cover.jpg" alt="{esc(title)}"/></div>'))
    for n, f in enumerate(files, start=1):
        manifest.append(f'<item id="c{n:03d}" href="{f.name}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="c{n:03d}"/>')
    if doc.notes:
        manifest.append(f'<item id="notes" href="text/{note_file}" media-type="application/xhtml+xml"/>')
        spine.append('<itemref idref="notes"/>')
    for n, href in enumerate(picture_data, start=1):
        kind = IMAGE_TYPES.get(Path(href).suffix.lower(), "image/jpeg")
        manifest.append(f'<item id="img{n:03d}" href="{href}" media-type="{kind}"/>')

    stamp = modified.replace(tzinfo=None) if modified is not None else None
    modified = (stamp or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    md = [f'<dc:identifier id="uid">{esc(ident)}</dc:identifier>', f"<dc:title>{esc(title)}</dc:title>",
          f"<dc:language>{esc(lang)}</dc:language>", f'<meta property="dcterms:modified">{modified}</meta>']
    for i, author in enumerate(a for a in meta.authors if a and a.strip()):
        md.append(f'<dc:creator id="creator{i + 1}">{esc(author.strip())}</dc:creator>')
        md.append(f'<meta refines="#creator{i + 1}" property="role" scheme="marc:relators">aut</meta>')
    if meta.isbn:
        md.append(f'<dc:identifier id="isbn">urn:isbn:{esc(meta.isbn)}</dc:identifier>')
    if meta.publisher:
        md.append(f"<dc:publisher>{esc(meta.publisher)}</dc:publisher>")
    if meta.year:
        md.append(f"<dc:date>{int(meta.year):04d}</dc:date>")
    if meta.description:
        md.append(f"<dc:description>{esc(meta.description)}</dc:description>")
    if cover:
        md.append('<meta name="cover" content="cover-image"/>')
    md.append(f'<meta name="generator" content="{esc(generator)}"/>')
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid" '
           f'xml:lang="{esc(lang)}">\n<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n' + "\n".join(md)
           + "\n</metadata>\n<manifest>\n" + "\n".join(manifest) + '\n</manifest>\n<spine toc="ncx">\n'
           + "\n".join(spine) + "\n</spine>\n</package>\n")

    nav = _xhtml(labels["contents"], lang, (
        f'<nav epub:type="toc" id="toc">\n<h1>{esc(labels["contents"])}</h1>\n' + _nav_list(toc) + "\n</nav>\n"
        + ('<nav epub:type="landmarks" hidden="hidden">\n<ol>\n'
           + (f'<li><a epub:type="cover" href="text/cover.xhtml">{esc(labels["cover"])}</a></li>\n' if cover else "")
           + f'<li><a epub:type="bodymatter" href="{files[0].name if files else "nav.xhtml"}">'
           f'{esc(labels["start"])}</a></li>\n</ol>\n</nav>'))).replace('href="../style.css"', 'href="style.css"')
    ncx = _ncx(ident, title, toc)

    tmp = dest.with_name(dest.name + ".part")
    when = (max(stamp.year, 1980), stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second) if stamp else None

    def entry(name: str):
        if when is None:
            return name
        info = zipfile.ZipInfo(name, date_time=when)
        info.external_attr = 0o644 << 16
        return info

    with zipfile.ZipFile(tmp, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype", **({"date_time": when} if when else {})), "application/epub+zip",
                    compress_type=zipfile.ZIP_STORED)
        z = zipfile.ZIP_DEFLATED
        zf.writestr(entry("META-INF/container.xml"), (
            '<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n<rootfiles>\n'
            '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
            "</rootfiles>\n</container>\n"), compress_type=z)
        zf.writestr(entry("OEBPS/content.opf"), opf, compress_type=z)
        zf.writestr(entry("OEBPS/nav.xhtml"), nav, compress_type=z)
        zf.writestr(entry("OEBPS/toc.ncx"), ncx, compress_type=z)
        zf.writestr(entry("OEBPS/style.css"), CSS, compress_type=z)
        if cover:
            zf.writestr(entry("OEBPS/images/cover.jpg"), cover, compress_type=zipfile.ZIP_STORED)
        for name, text in texts.items():
            zf.writestr(entry("OEBPS/" + name), text, compress_type=z)
        for href, data in picture_data.items():
            zf.writestr(entry("OEBPS/" + href), data, compress_type=zipfile.ZIP_STORED)
    tmp.replace(dest)
    return {"files": len(files), "toc": len(toc), "notes": len(doc.notes), "pictures": len(picture_data),
            "cover": bool(cover)}


def _nav_list(toc: list[tuple[int, str, str]]) -> str:
    """Nested <ol> of the entries (a deeper entry goes inside the one before it)."""
    out = ["<ol>"]
    depth = [toc[0][0] if toc else 1]
    first = True
    for level, label, href in toc:
        if first:
            first = False
        elif level > depth[-1]:
            out.append("<ol>")
            depth.append(level)
        else:
            out.append("</li>")
            while len(depth) > 1 and level < depth[-1]:
                out.append("</ol></li>")
                depth.pop()
        out.append(f'<li><a href="{esc(href)}">{esc(label)}</a>')
    out.append("</li>")
    while len(depth) > 1:
        out.append("</ol></li>")
        depth.pop()
    out.append("</ol>")
    return "\n".join(out)


def _ncx(ident: str, title: str, toc: list[tuple[int, str, str]]) -> str:
    out = []
    stack: list[int] = []
    for n, (level, label, href) in enumerate(toc, start=1):
        while stack and stack[-1] >= level:
            out.append("</navPoint>")
            stack.pop()
        out.append(f'<navPoint id="np{n}" playOrder="{n}"><navLabel><text>{esc(label)}</text></navLabel>'
                   f'<content src="{esc(href)}"/>')
        stack.append(level)
    out += ["</navPoint>"] * len(stack)
    depth = max((t[0] for t in toc), default=1) - min((t[0] for t in toc), default=1) + 1
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n<head>\n'
            f'<meta name="dtb:uid" content="{esc(ident)}"/>\n<meta name="dtb:depth" content="{depth}"/>\n'
            '<meta name="dtb:totalPageCount" content="0"/>\n<meta name="dtb:maxPageNumber" content="0"/>\n</head>\n'
            f"<docTitle><text>{esc(title)}</text></docTitle>\n<navMap>\n" + "\n".join(out) + "\n</navMap>\n</ncx>\n")
