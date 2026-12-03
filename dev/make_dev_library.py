#!/usr/bin/env python3
"""Builds the DEV collection: a collection layout and file names from a manifest, with tiny placeholder files.

    backend/.venv/bin/python dev/make_dev_library.py                       # from dev/manifest.local.json
    backend/.venv/bin/python dev/make_dev_library.py --manifest dev/manifest.example.json

The manifest lists every file of a collection (path relative to the collection root, page count, ComicInfo.xml
if the file has one): `dev/manifest.example.json` (made-up names), or your own `dev/manifest.local.json`
(git-ignored) describing the collection you want to mirror. Every file becomes a placeholder with the same name
and the same number of pages, so formats (TPB / omnibus by page count), ComicInfo.xml, Dump proposals and series
grouping behave as on the real files, but each page is a
48x72 px image (an 800-page omnibus is about half a megabyte). Page 1 is a small cover with the title.

Formats: .cbz/.zip -> ZIP, .cbr/.rar and .cb7/.7z -> 7z (RAR cannot be written; the app detects archives by
content, so a 7z named .cbr exercises the same CBR paths), .cbt/.tar -> tar, .pdf -> PDF.
E-books (under library/Books, dump/Books, or any .mobi/.azw/.azw3/.fb2; an .epub outside a comics library):
a small generated EPUB / KEPUB / MOBI / PRC / PDB / FB2 / FB2.ZIP / DOCX / ODT with the title and author taken
from the file name ("Author - Title"); DJVU, TXT, RTF and HTML get a few bytes (the app falls back to the name).
Files that go with a book (ZIP, RAR, 7Z, pictures, audio under library/Books): a few placeholder bytes; the app
never opens them.
Magazines (library/Magazines, dump/Magazines): PDFs and comic archives get placeholder pages like comics,
an EPUB issue a small generated EPUB (the title from the file name).
Training videos (anything under library/Videos or dump/Videos): a lesson becomes a copy of the 30-second
test pattern (`scripts/videofiles.py`, MP4/WebM/MKV; an AVI or FLV gets a header only), an attachment a few placeholder bytes
(a ZIP: a one-file ZIP); the real length of a lesson is kept in the manifest (``video_seconds``) only.

Audiobook tracks (any audio file outside library/Books, e.g. library/Audiobooks and dump/Audiobooks): a
2-second silent MP3 (`scripts/audiofiles.py`) for .mp3, the 6-second chaptered M4B fixture for .m4b/.m4a, a few bytes
for other types (OGG/Opus/FLAC: listed by the app as "no playable audio"); the real length is kept in the manifest
(``audio_seconds``) only.
An entry with ``"sample_pages": "ja"`` or ``"en_sfx"`` (0.41) gets readable pages instead of placeholders: every inner
page is a synthetic drawn page (no real comic art) with Japanese balloons, or with sparse English lettering and sound effects
(`backend/tests/fixtures/ocr_page_*.png`), so the OCR language detection has something to read (a Japanese manga
must come out "ja", an English comic never). `--ocr-samples` adds two such files to the Dump of any manifest.
The output folder is replaced, never merged, so it always mirrors the manifest.
"""

import argparse
import hashlib
import io
import json
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import audiofiles  # noqa: E402
import bookfiles  # noqa: E402
import videofiles  # noqa: E402

BOOK_FOLDERS = ("library/Books/", "dump/Books/")
OCR_PAGES = {"ja": "ocr_page_ja.png", "en_sfx": "ocr_page_en_sfx.png"}  # in backend/tests/fixtures
OCR_SAMPLES = [  # made-up names that say nothing about the language: only the pages can tell
    {"path": "dump/Manga/Kaze Monogatari v01 (2019).cbz", "pages": 12, "comicinfo": None, "sample_pages": "ja"},
    {"path": "dump/Comics/Night Patrol 004 (2008).cbz", "pages": 12, "comicinfo": None, "sample_pages": "en_sfx"},
]
BOOK_ONLY_EXTS = (".mobi", ".azw", ".azw3", ".fb2", ".kepub", ".prc", ".pdb", ".fb2.zip", ".djvu", ".djv")
# in a Books folder: documents are books, archives / pictures / audio are attachments of a book
DOC_EXTS = (".txt", ".rtf", ".docx", ".odt", ".html", ".htm")
ATTACHMENT_EXTS = (".zip", ".rar", ".7z", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp3", ".m4a", ".m4b", ".flac",
                   ".ogg", ".opus")
AUDIO_EXTS = (".mp3", ".m4a", ".m4b", ".flac", ".ogg", ".oga", ".opus", ".aac", ".wav")
VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mkv", ".avi", ".mov", ".flv", ".mpg", ".mpeg", ".vob", ".wmv", ".ts", ".m2ts",
              ".mts", ".3gp")


def _in_videos(rel: str) -> bool:
    """library/Videos or dump/Videos (any case): training video courses (lessons and attachments)."""
    parts = [x.lower() for x in Path(rel).parts]
    return len(parts) >= 2 and parts[1] in ("videos", "video", "filmy", "wideo")


def _ext(name: str) -> str:
    return ".fb2.zip" if name.lower().endswith(".fb2.zip") else Path(name).suffix.lower()


def _in_books(rel: str) -> bool:
    low = rel.replace("\\", "/").lower()
    return any(low.startswith(f.lower()) for f in BOOK_FOLDERS)


def _color(text: str) -> tuple[int, int, int]:
    h = hashlib.sha1(text.encode()).digest()
    return 60 + h[0] % 150, 60 + h[1] % 150, 60 + h[2] % 150


def _cover(title: str) -> bytes:
    img = Image.new("RGB", (160, 240), _color(title))
    draw = ImageDraw.Draw(img)
    words, lines, line = title.split(), [], ""
    for w in words:  # crude wrap: the title stays readable on the placeholder
        if len(line) + len(w) > 18:
            lines.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    lines.append(line)
    for i, text in enumerate(lines[:9]):
        draw.text((8, 8 + i * 14), text, fill=(255, 255, 255))
    draw.rectangle((2, 2, 157, 237), outline=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=60)
    return buf.getvalue()


def _page(i: int, title: str) -> bytes:
    img = Image.new("RGB", (48, 72), tuple(max(0, c - 40) for c in _color(title)))
    ImageDraw.Draw(img).text((4, 30), str(i + 1), fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=40)
    return buf.getvalue()


def _pages(title: str, count: int, sample: str | None = None) -> list[tuple[str, bytes]]:
    if sample:
        page = (HERE.parent / "backend" / "tests" / "fixtures" / OCR_PAGES[sample]).read_bytes()
        return [("0000.jpg", _cover(title))] + [(f"{i:04d}.png", page) for i in range(1, max(2, count))]
    return [(f"{i:04d}.jpg", _cover(title) if i == 0 else _page(i, title)) for i in range(max(1, count))]


def _is_book(rel: str, ext: str) -> bool:
    low = rel.replace("\\", "/").lower()
    if ext in BOOK_ONLY_EXTS:
        return True
    in_books = any(low.startswith(f.lower()) for f in BOOK_FOLDERS)
    # an EPUB magazine issue (library/Magazines, dump/Magazines) is an e-book too
    in_magazines = len(low.split("/")) > 2 and low.split("/")[1] in ("magazines", "magazyny", "czasopisma", "gazety")
    return in_books or (ext == ".epub" and (not low.startswith("library/") or in_magazines))  # an EPUB in Dump is a book


def _build_book(path: Path, title: str, pages: int) -> Path:
    author, name, year = title, title, None
    if " - " in title:
        author, name = title.split(" - ", 1)
    else:
        author = path.parent.name if path.parent.name not in ("Books", "dump", "library") else "Unknown Author"
    ext = _ext(path.name)
    if ext in (".epub", ".kepub"):
        return bookfiles.make_epub(path, name, [author], chapters=max(1, min(pages, 12)), year=year)
    if ext in (".mobi", ".azw", ".azw3", ".prc", ".pdb"):
        return bookfiles.make_mobi(path, name, author)
    first, _, last = author.rpartition(" ")
    if ext == ".fb2":
        return bookfiles.make_fb2(path, name, [(first or "A.", last or author)])
    if ext == ".fb2.zip":
        inner = bookfiles.make_fb2(path.with_name(path.name + ".tmp.fb2"), name, [(first or "A.", last or author)])
        with zipfile.ZipFile(path, "w") as zf:
            zf.write(inner, path.name[: -len(".zip")])
        inner.unlink()
        return path
    if ext == ".docx":
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
                        'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                        f"<dc:title>{name}</dc:title><dc:creator>{author}</dc:creator></cp:coreProperties>")
        return path
    if ext == ".odt":
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("meta.xml", '<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                        ' xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0" xmlns:dc="http://purl.org/dc/'
                        f'elements/1.1/"><office:meta><dc:title>{name}</dc:title><meta:initial-creator>{author}'
                        "</meta:initial-creator></office:meta></office:document-meta>")
        return path
    if ext in (".html", ".htm"):
        path.write_text(f"<html><head><title>{name}</title></head><body><p>{name}</p></body></html>", encoding="utf-8")
        return path
    if ext in (".txt", ".rtf", ".djvu", ".djv"):
        path.write_bytes((b"AT&TFORM" if ext.startswith(".djv") else b"") + name.encode())
        return path
    raise SystemExit(f"Unknown book format: {path}")


def _build_attachment(path: Path, title: str) -> Path:
    """A file that goes with a book: the app never opens it, so a few bytes do (a real zip for ZIP)."""
    if _ext(path.name) == ".zip":
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("README.txt", f"Extras of {title}")
    else:
        path.write_bytes(f"placeholder for {title}".encode())
    return path


def _build_article(path: Path, entry: dict) -> Path:
    """A file dropped into the Articles inbox: a Markdown note with YAML front matter (and the pictures it links, made
    next to it), or an MHTML page with one picture part, as a browser saves it. Made-up text only."""
    art = entry["article"]
    if path.suffix.lower() == ".md":
        head = "".join(f"{k}: {json.dumps(art[k], ensure_ascii=False)}\n" for k in
                       ("title", "source", "author", "created", "published") if art.get(k))
        path.write_text(f"---\n{head}---\n\n# {art['title']}\n\n{art['text']}", encoding="utf-8")
        for name in entry.get("pictures") or []:
            img = Image.new("RGB", (120, 80), _color(name))
            img.save(path.parent / name)
        return path
    from email.mime.base import MIMEBase
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email import encoders

    picture_url = art["source"].rstrip("/") + "/picture.png"
    buf = io.BytesIO()
    Image.new("RGB", (160, 100), _color(art["title"])).save(buf, "PNG")
    msg = MIMEMultipart("related", type="text/html")
    msg["Snapshot-Content-Location"] = art["source"]
    msg["Subject"] = art["title"]
    msg["Date"] = "Tue, 10 Jun 2025 17:30:00 +0000"
    page = (f"<!doctype html><html lang=\"en\"><head><title>{art['title']}</title>"
            f"<meta property=\"article:published_time\" content=\"{art.get('published', '')}\">"
            f"<meta name=\"author\" content=\"{art.get('author', '')}\"></head><body><nav>Home | About</nav><article>"
            f"<h1>{art['title']}</h1>" + "".join(f"<p>{s.strip()}.</p>" for s in art["text"].split(".") if s.strip())
            + f"<p><img src=\"{picture_url}\" alt=\"the harbour\"></p></article><footer>Footer</footer></body></html>")
    part = MIMEText(page, "html", "utf-8")
    part["Content-Location"] = art["source"]
    msg.attach(part)
    pic = MIMEBase("image", "png")
    pic.set_payload(buf.getvalue())
    encoders.encode_base64(pic)
    pic["Content-Location"] = picture_url
    msg.attach(pic)
    path.write_bytes(msg.as_bytes())
    return path


def _build_watch(path: Path, entry: dict) -> Path:
    """An EXPERIMENTAL YouTube-section video folder as the app writes it (``path`` is its ``watch.json``): the 30-second
    test pattern as ``video.mp4``, subtitles in the video's language, a thumbnail and the record. Made-up text and a
    made-up 11-character id only (no real video)."""
    w = entry["watch"]
    folder = path.parent
    videofiles.make_video(folder / "video.mp4")
    Image.new("RGB", (640, 360), _color(w["title"])).save(folder / "thumbnail.jpg", "JPEG")
    subs = []
    if w.get("subtitles"):
        name = f"subtitles.{w.get('language', 'en')}{'.auto' if w.get('auto') else ''}.srt"
        cues = [line.strip() for line in w["subtitles"].split(".") if line.strip()]
        text = "".join(f"{i}\n00:00:{(i - 1) * 3:02d},000 --> 00:00:{i * 3 - 1:02d},500\n{c}.\n\n" for i, c in enumerate(cues, 1))
        (folder / name).write_text(text, encoding="utf-8")
        subs.append({"lang": w.get("language", "en"), "source": "youtube_auto" if w.get("auto") else "youtube", "file": name})
    record = {"uid": hashlib.sha1(w["video_id"].encode()).hexdigest()[:32], "video_id": w["video_id"],
              "url": f"https://www.youtube.com/watch?v={w['video_id']}", "title": w["title"], "channel": w.get("channel"),
              "description": w.get("description"), "duration_s": 30.0, "upload_date": w.get("upload_date"),
              "language": w.get("language", "en"), "quality": 1080, "width": 320, "height": 240, "vcodec": "avc1",
              "acodec": None, "file": "video.mp4", "subtitles": subs, "thumbnail": "thumbnail.jpg",
              "saved_at": w.get("saved_at"), "summary": None, "app": "RealLibrary DEV placeholder"}
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def build(entry: dict, root: Path) -> Path:
    path = root / entry["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = _ext(path.name)
    if entry.get("watch"):  # an EXPERIMENTAL YouTube-section video (the wizard's "Turn on the YouTube section?")
        return _build_watch(path, entry)
    if entry.get("article"):  # a saved article waiting in the Articles inbox (the wizard's "Turn on Articles?")
        return _build_article(path, entry)
    title = path.name[: len(path.name) - len(ext)] if ext else path.name
    if _in_books(entry["path"]) and ext in ATTACHMENT_EXTS:
        return _build_attachment(path, title)
    if _in_videos(entry["path"]):  # a lesson (the 30 s test pattern) or an attachment of a video course
        if ext in VIDEO_EXTS:
            return videofiles.make_video(path)
        if ext == ".zip":
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("placeholder.txt", f"placeholder for {title}")
            return path
        path.write_bytes(f"placeholder for {title}".encode())
        return path
    if ext in AUDIO_EXTS:  # an audiobook track (outside Books, where audio is an attachment)
        if ext == ".mp3":
            return audiofiles.make_mp3(path, 2.0, title=title)
        if ext in (".m4b", ".m4a"):
            return audiofiles.make_m4b(path)
        path.write_bytes(f"placeholder for {title}".encode())
        return path
    if ext in VIDEO_EXTS:  # a video episode of a podcast (library/Podcasts, dump/Podcasts)
        return videofiles.make_video(path)
    if (_is_book(entry["path"], ext) and ext != ".pdf") or (_in_books(entry["path"]) and ext in DOC_EXTS):
        return _build_book(path, title, int(entry.get("pages") or 1))
    pages = _pages(title, int(entry.get("pages") or 1), entry.get("sample_pages"))
    info = entry.get("comicinfo")
    if ext in (".cbz", ".zip", ".epub"):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
            for name, data in pages:
                zf.writestr(name, data)
            if info:
                zf.writestr("ComicInfo.xml", info)
    elif ext in (".cbr", ".rar", ".cb7", ".7z"):
        import py7zr

        with py7zr.SevenZipFile(path, "w") as zf:
            for name, data in pages:
                zf.writestr(data, name)
            if info:
                zf.writestr(info.encode(), "ComicInfo.xml")
    elif ext in (".cbt", ".tar"):
        with tarfile.open(path, "w") as tf:
            for name, data in pages:
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    elif ext == ".pdf":
        images = [Image.open(io.BytesIO(data)).convert("RGB") for _, data in pages]
        images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    else:
        raise SystemExit(f"Unknown format: {entry['path']}")
    _story_arc_list(path, title, entry)
    return path


def _story_arc_list(path: Path, title: str, entry: dict) -> None:
    """A story arc (a .cbz/.cbr named "story arc", 0.28) comes with a .txt list of the issues inside: the
    manifest's ``story_arc_list`` lines, else a placeholder list, so DEV has the companion file a real story arc has."""
    import re

    if path.suffix.lower() not in (".cbz", ".cbr") or not re.search(r"(?<![a-z])story[\s_-]*arcs?(?![a-z])", title, re.I):
        return
    lines = entry.get("story_arc_list") or [f"{title.split(' Story')[0].strip() or title} #1-6"]
    path.with_suffix(".txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--manifest", default=str(HERE / "manifest.local.json"))
    ap.add_argument("--out", default=str(HERE / "collection"), help="collection root (mounted at /collection in dev/docker-compose.yml)")
    ap.add_argument("--ocr-samples", action="store_true",
                    help="add a Japanese manga and a sparse English comic with synthetic readable pages to the Dump (OCR checks)")
    args = ap.parse_args()
    manifest = Path(args.manifest)
    if not manifest.exists():
        manifest = HERE / "manifest.example.json"
        print(f"No {args.manifest}: using {manifest.name} (write dev/manifest.local.json to mirror your own collection)")
    entries = json.loads(manifest.read_text())
    if args.ocr_samples:
        entries += [e for e in OCR_SAMPLES if e["path"] not in {x["path"] for x in entries}]
    out = Path(args.out)
    if out.exists() and any(out.iterdir()) and not (out / "library").is_dir():
        sys.exit(f"{out} is not empty and holds no library/ folder made by this script: choose another --out")
    if out.exists():
        shutil.rmtree(out)
    for folder in ("library/Comics", "library/Manga", "library/Artbooks", "library/Books", "dump/Manga", "dump/Artbooks",
                   "dump/Books", "_Trash"):
        (out / folder).mkdir(parents=True, exist_ok=True)
    size = 0
    for entry in entries:
        size += build(entry, out).stat().st_size
    print(f"{len(entries)} placeholder files, {size / 1024 / 1024:.1f} MB, in {out}")


if __name__ == "__main__":
    main()
