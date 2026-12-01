#!/usr/bin/env python3
"""Generates a small fake library for development/testing.

    python scripts/make_sample_library.py ./library

Creates CBZ/CB7/PDF files with generated pages (no copyrighted content),
TPBs and an omnibus with indicia pages for the OCR path (overlapping: coverage markers), manga, e-books (EPUB/MOBI/FB2/PDF in Books),
audiobooks (a folder of MP3 tracks with a cover, an M4B with chapters; one of them is the audio of a Books entry; one more
waits in Dump/Audiobooks), training videos (a course of two chapters with subtitles, MKV and AVI lessons and attachments: PDF,
HTML with a script, MHTML, ZIP, TXT; its Books entry; one more course waiting in Dump/Videos), magazines (issues, a special, an issue in Dump/Magazines and a short-code name
in Dump/Books), Dump items and a duplicate.
Requires Pillow (and py7zr for the .cb7 sample, mutagen for the audiobooks' tags).
"""

import io
import shutil
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audiofiles  # noqa: E402
import bookfiles  # noqa: E402
import layoutpdf  # noqa: E402
import videofiles  # noqa: E402
import write_guard  # noqa: E402

PALETTE = [(196, 30, 58), (30, 90, 196), (40, 150, 70), (230, 160, 20), (120, 40, 160), (20, 20, 20)]


def font(size: int):
    for name in ("DejaVuSans-Bold.ttf", "Arial Bold.ttf", "Helvetica.ttc", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def page(title: str, n: int, color, size=(800, 1200)) -> Image.Image:
    img = Image.new("RGB", size, color if n == 0 else (245, 242, 235))
    d = ImageDraw.Draw(img)
    if n == 0:
        d.rectangle((40, 40, size[0] - 40, size[1] - 40), outline=(255, 255, 255), width=8)
        d.multiline_text((80, 120), title.replace(" ", "\n", 2), fill=(255, 255, 255), font=font(64), spacing=12)
        d.text((80, size[1] - 160), "COVER", fill=(255, 255, 255), font=font(48))
    else:
        for i in range(3):  # three "panels"
            y = 60 + i * 370
            d.rectangle((60, y, size[0] - 60, y + 330), outline=color, width=6)
        d.text((80, 80), f"{title} — page {n + 1}", fill=(30, 30, 30), font=font(32))
    return img


def indicia(text: str, size=(800, 1200), points: int = 22) -> Image.Image:
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.multiline_text((60, 700), text, fill=(0, 0, 0), font=font(points), spacing=8)
    return img


def jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def cbz(path: Path, title: str, pages: int, color, comicinfo: str | None = None, extra: dict | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            img = (extra or {}).get(i) or page(title, i, color)
            zf.writestr(f"{title.replace(' ', '_')}_{i + 1:03d}.jpg", jpeg(img))
        if comicinfo:
            zf.writestr("ComicInfo.xml", comicinfo)


def pdf(path: Path, label: str, pages: int, color, size=(800, 1200), **info):
    path.parent.mkdir(parents=True, exist_ok=True)
    imgs = [page(label, i, color, size) for i in range(pages)]
    imgs[0].save(path, save_all=True, append_images=imgs[1:], **info)


def cb7(path: Path, title: str, pages: int, color):
    import py7zr

    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for i in range(pages):
            zf.writestr(jpeg(page(title, i, color)), f"{i + 1:03d}.jpg")


def main(root: Path) -> None:
    comics, manga, artbooks, books, dump = root / "Comics", root / "Manga", root / "Artbooks", root / "Books", root / "Dump"
    for p in (comics, manga, artbooks, books, dump / "Manga", dump / "Artbooks", dump / "Books"):
        p.mkdir(parents=True, exist_ok=True)

    asm = comics / "Example Press" / "The Amazing Paper Knight (2018)"
    for n in (1, 2, 3):
        cbz(asm / f"The Amazing Paper Knight {n:03d} (2018).cbz", f"Amazing Paper Knight {n}", 22, PALETTE[0])
    for name in ("Rocket Mole 001 (2019)", "Paper Knight - Rocket Mole 001 (2016)", "Rocket Mole & Comet Girl 001 (2024)"):
        cbz(comics / "Example Press" / name.rsplit(" 0", 1)[0] / f"{name}.cbz", name.split(" (")[0], 20, PALETTE[0])
    cbz(comics / "Paper knight Vol1.cbz", "Paper knight Vol 1", 24, PALETTE[1])
    cbz(comics / "Paper knight Vol2.cbz", "Paper knight Vol 2", 24, PALETTE[1])
    wardens_indicia = indicia(
        "STAR WARDENS, VOLUME ONE. First printing. October 2012.\n"
        "Published by Sample Comics, Inc.\n"
        "Originally published in single magazine form as STAR WARDENS #1-6.\n"
        "All rights reserved."
    )
    cbz(comics / "Sample Comics" / "Star Wardens" / "Star Wardens Vol. 1 TPB (2012).cbz", "Star Wardens Vol 1", 120, PALETTE[2], extra={2: wardens_indicia})
    # 0.46: a second TPB and an omnibus collecting both -> markers (I/T/O), "fully contained in", overlaps
    wardens2_indicia = indicia(
        "STAR WARDENS, VOLUME TWO. First printing. June 2013.\n"
        "Published by Sample Comics, Inc.\n"
        "Originally published as STAR WARDENS #7-12.\n"
        "All rights reserved.", points=30  # bigger: OCR reads "#7-12." at 22 points as "#7-1:"
    )
    cbz(comics / "Sample Comics" / "Star Wardens" / "Star Wardens Vol. 2 TPB (2013).cbz", "Star Wardens Vol 2", 120, PALETTE[2], extra={2: wardens2_indicia})
    omni_indicia = indicia(
        "STAR WARDENS OMNIBUS, VOLUME ONE. First printing. 2019.\n"
        "Published by Sample Comics, Inc.\n"
        "Originally published as STAR WARDENS #1-12.\n"
        "All rights reserved.", points=30
    )
    cbz(comics / "Sample Comics" / "Star Wardens" / "Star Wardens Omnibus Vol. 1 (2019).cbz", "Star Wardens Omnibus 1", 140, PALETTE[2],
        extra={2: omni_indicia})
    for n in (1, 2, 7):  # single issues next to the TPB -> coverage map shows the overlap
        cbz(comics / "Sample Comics" / "Star Wardens" / f"Star Wardens {n:03d} (2012).cbz", f"Star Wardens {n}", 22, PALETTE[2])
    pdf(comics / "Lantern House" / "Ember Hound" / "Ember Hound - Seed of Ashes (1994).pdf", "Ember Hound Seed", 12, PALETTE[3])
    # a story arc (0.28): a CBZ named "story arc" and a .txt of the same name listing the issues inside
    arc = comics / "Sample Comics" / "Star Wardens" / "Star Wardens - The War Story Arc (2014).cbz"
    cbz(arc, "Star Wardens War Arc", 40, PALETTE[2])
    arc.with_suffix(".txt").write_text("Star Wardens (2012) #19-24\nStar Wardens (2012) #25-30\nAfterword by the authors\n", encoding="utf-8")
    cb7(comics / "Meridian Comics" / "Night Owl" / "Night Owl 001 (2016).cb7", "Night Owl 1", 20, PALETTE[5])
    # a long series name (library and Dump): it must wrap in titles and edit fields, never scroll sideways
    long_name = "The Remarkably Long-Winded Chronicles of Sample Hero - Treasury Library Edition"
    # an issue title without spaces: it breaks in the tile's grey line and in the series table on a phone
    long_title = "The_First_Chapter_Of_The_Chronicles_Written_Without_A_Single_Space_Between_Its_Words"
    cbz(comics / "Sample Comics" / long_name / f"{long_name} 001 (2024).cbz", "Long Chronicles 1", 18, PALETTE[3],
        comicinfo=f'<?xml version="1.0"?><ComicInfo><Series>{long_name}</Series><Number>1</Number><Year>2024</Year>'
                  f"<Title>{long_title}</Title></ComicInfo>")
    cbz(manga / "Iron Petal" / "Iron Petal v01 (2003).cbz", "Iron Petal 1", 40, PALETTE[5])
    # artbooks: landscape PDFs with document info (title/author are read by the app)
    pdf(artbooks / "Sample Art Studio" / "The Art of Sample Game.pdf", "The Art of Sample Game", 16, PALETTE[4],
        size=(1400, 1000), title="The Art of Sample Game", author="Sample Art Studio")
    pdf(dump / "Artbooks" / "Sketchbook Vol. 2 (2019).pdf", "Sketchbook 2", 8, PALETTE[3], size=(1400, 1000))
    # e-books: a series of EPUBs (Calibre series meta), a lone EPUB without a cover, MOBI, FB2 and a PDF book
    for n, title in ((1, "The Sample Colour"), (2, "The Sample Light"), (4, "Sample Mort")):
        bookfiles.make_epub(books / "Sample Author" / "Sampleworld" / f"{title} ({1983 + n}).epub", title, ["Sample Author"],
                            series="Sampleworld", index=str(n), publisher="Sample House", year=1983 + n,
                            description=f"Book {n} of the Sampleworld series, generated for testing.",
                            isbn="978-3-16-148410-0" if n == 1 else None)  # 0.31: an ISBN in the package (an example ISBN)
    bookfiles.make_epub(books / "Lone Writer" / "A Lonely Novel.epub", "A Lonely Novel", ["Lone Writer"], cover=False, chapters=5)
    bookfiles.make_mobi(books / "Sample Author" / "Sample Stories.mobi", "Sample Stories", "Sample Author", publisher="Sample House", year=1990)
    bookfiles.make_fb2(books / "Classics" / "Sample Classic.fb2", "Sample Classic", [("Sam", "Classic")], series="Sample Classics", index="1", year=1920)
    pdf(books / "Manuals" / "Sample Manual.pdf", "Sample Manual", 6, PALETTE[2], title="Sample Manual", author="Doc Sample")
    # 1.4: a typeset text PDF (headers, page numbers, hyphenated words, footnotes, a figure) for "Make an EPUB copy"
    layoutpdf.typeset_book(books / "Sample Author" / "A Typeset Novel" / "A Typeset Novel.pdf", title="A Typeset Novel",
                           author="Sample Author", chapters=[
                               {"heading": f"Chapter {n}", "subtitle": f"Part of the sample {n}",
                                "paragraphs": [layoutpdf.filler(n * 7 + k, 6) + (" A footnote here[1]." if k == 1 else "")
                                               for k in range(7)] + (["***", layoutpdf.filler(n, 4)] if n == 2 else []),
                                "notes": {"1": f"A footnote of chapter {n}."}} for n in range(1, 5)])
    # one book, three files (EPUB + PDF + ZIP attachment, linked by the shared name) with a long name: the book
    # page's file list must stay readable on a phone
    many = books / "Longname Authorson" / "Authorson Longname - The Considerably Lengthy Sample Novel"
    bookfiles.make_epub(many.with_suffix(".epub"), "The Considerably Lengthy Sample Novel", ["Longname Authorson"], year=2023)
    pdf(many.with_suffix(".pdf"), "Lengthy Novel", 4, PALETTE[1], title="The Considerably Lengthy Sample Novel",
        author="Longname Authorson")
    with zipfile.ZipFile(many.with_suffix(".zip"), "w") as z:
        z.writestr("extras/notes.txt", "Extras of the sample novel.\n")
    # a long book name with an ISBN in it: the ISBN is kept apart, the title wraps ("Start reading: ..." too)
    bookfiles.make_epub(books / "Sample Bestiary" / "Sample Bestiary - Stats and Facts on over 1,000 Remarkably Long-Named"
                        " Creatures of the Sample World (9780306406157) (2024).epub", "", [], cover=False)
    # audiobooks: a folder of MP3 tracks (silent, 20 s each, a cover picture) that reads the Books entry "The
    # Sample Colour" (same title and author: a link suggestion by name), an M4B with chapters, one more in the Dump
    audio = root / "Audiobooks"
    colour = audio / "Sample Author" / "The Sample Colour"
    for n in range(1, 5):
        audiofiles.make_mp3(colour / f"{n:02d} - The Sample Colour.mp3", 20.0, title=f"Chapter {n}", artist="Sample Author",
                            album="The Sample Colour", narrator="Sam Reader", year=2010)
    (colour / "cover.jpg").write_bytes(bookfiles.cover_jpeg("The Sample Colour (audio)"))
    audiofiles.make_m4b(audio / "Lone Writer" / "A Chaptered Tale" / "A Chaptered Tale.m4b", title="A Chaptered Tale",
                        artist="Lone Writer", narrator="Nora Voice", year=2015)
    waiting = dump / "Audiobooks" / "Dump Writer - Waiting Story (czyta Ann Voice)"
    for n in range(1, 3):
        audiofiles.make_mp3(waiting / f"{n:02d}.mp3", 10.0, title=f"Part {n}")
    # training videos: a course of two chapters (lessons of 30 s, one with SubRip subtitles, one MKV that
    # browsers do not play), course attachments (PDF, an HTML page whose script must never run: it would change the
    # page title and write to localStorage, MHTML, a ZIP of two files, TXT), a chapter attachment, and the Books entry
    # of the same title and author (a link suggestion by name); one more course waits in Dump/Videos
    course = root / "Videos" / "Sample Trainer" / "Practical Containers"
    intro, deep = course / "01 - Getting Started", course / "02 - Going Further"
    videofiles.make_video(intro / "01 - Welcome.mp4")
    (intro / "01 - Welcome.srt").write_text(videofiles.srt(("Welcome to the sample course", "Subtitles work")), encoding="utf-8")
    (intro / "01 - Welcome.pl.srt").write_text(videofiles.srt(("Witaj w kursie", "Napisy działają")), encoding="utf-8")
    videofiles.make_video(intro / "02 - Installing.webm")
    videofiles.make_video(deep / "03 - Images.mp4")
    videofiles.make_video(deep / "04 - Networks (MKV).mkv")  # Chromium 13x+ plays MKV; Firefox and Safari do not
    videofiles.make_video(deep / "05 - Old Recording.avi")  # no browser plays AVI: "Open in VLC"
    videofiles.make_video(deep / "06 - Flash Recording.flv")  # FLV too, always "Open in VLC"
    (deep / "networks-cheatsheet.txt").write_text("docker network ls\n", encoding="utf-8")
    att = course / "Attachments"
    pdf(att / "Slides.pdf", "Course slides", 2, PALETTE[1])
    (att / "Lab guide.html").write_text(
        "<!doctype html><html><head><meta charset='utf-8'><title>Lab guide</title>"
        "<script>document.title='SCRIPT RAN';try{localStorage.setItem('rl-sandbox-test','ran')}catch(e){}</script>"
        "</head><body><h1>Lab guide</h1><p>Step 1: start a container.</p></body></html>", encoding="utf-8")
    (att / "Saved article.mhtml").write_text("MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary=x\r\n\r\n--x--\r\n",
                                             encoding="utf-8")
    with zipfile.ZipFile(att / "Exercise files.zip", "w") as z:
        z.writestr("compose.yml", "services:\n  web:\n    image: nginx\n")
        z.writestr("README.md", "# Exercise files\n")
    (att / "Notes.txt").write_text("Remember to clean up the containers.\n", encoding="utf-8")
    (course / "cover.jpg").write_bytes(bookfiles.cover_jpeg("Practical Containers"))
    bookfiles.make_epub(books / "Sample Trainer" / "Practical Containers.epub", "Practical Containers", ["Sample Trainer"],
                        year=2022)
    waiting_course = dump / "Videos" / "Waiting Course"
    for n in (1, 2):
        videofiles.make_video(waiting_course / f"Lesson {n}.mp4")
    (waiting_course / "Resources").mkdir(parents=True, exist_ok=True)
    (waiting_course / "Resources" / "handout.txt").write_text("Handout\n", encoding="utf-8")
    # magazines: issues of one title over two years (a gap for the missing-issue placeholders), one issue in
    # two formats (EPUB + PDF: one item), a special; in the Dump an issue in Dump/Magazines and a short-code e-book in
    # Dump/Books ("lm252_epub.epub": a short code of the shipped list, embedded title "LinuxMagazine nr 252 4XQ0252": the
    # Magazines proposal by its name)
    mags = root / "Magazines" / "Sample Monthly"
    pdf(mags / "2023" / "Sample Monthly 236 (2023-07).pdf", "Sample Monthly 236", 6, PALETTE[1])
    pdf(mags / "2024" / "Sample Monthly 248 (2024-07).pdf", "Sample Monthly 248", 6, PALETTE[2])
    pdf(mags / "2024" / "Sample Monthly 249 (2024-08).pdf", "Sample Monthly 249", 6, PALETTE[3])
    bookfiles.make_epub(mags / "2024" / "Sample Monthly 249 (2024-08).epub", "SampleMonthly nr 249 4XQ0249",
                        ["Sample Monthly"], year=2024, language="pl")
    pdf(mags / "2024" / "Sample Monthly 251 (2024-10).pdf", "Sample Monthly 251", 6, PALETTE[4])
    pdf(mags / "Specials" / "Sample Monthly - Small Computer Projects (2024).pdf", "Small Computer Projects", 8, PALETTE[0])
    cbz(dump / "Magazines" / "Sample Gamer 245.cbz", "Sample Gamer 245", 10, PALETTE[0])
    bookfiles.make_epub(dump / "Books" / "lm252_epub.epub", "LinuxMagazine nr 252 4XQ0252", ["Linux Magazine"],
                        year=2024, language="pl")
    bookfiles.make_epub(dump / "Books" / "Waiting Novel.epub", "Waiting Novel", ["Dump Writer"])
    bookfiles.make_epub(dump / "Loose Novel (2001).epub", "Loose Novel", ["Loose Writer"], year=2001)

    king_cinder_info = """<?xml version="1.0"?>
<ComicInfo>
  <Series>King Cinder</Series><Number>1</Number><Year>2021</Year><Month>8</Month>
  <Publisher>Sample Comics</Publisher><Writer>Jan Example, Ada Sample</Writer>
  <Summary>The king of the ashes returns.</Summary><Characters>Cinder, Tom Example</Characters>
</ComicInfo>"""
    cbz(dump / "King Cinder 001 (2021) (Digital).cbz", "King Cinder 1", 30, PALETTE[4], comicinfo=king_cinder_info)
    pdf(dump / "Sky Wardens Prime 003 (2025).pdf", "Sky Wardens Prime 3", 10, PALETTE[1])
    cbz(dump / "Manga" / "Saw Spirit v01.cbz", "Saw Spirit 1", 36, PALETTE[0])
    # a manga series folder with alternate covers ("Covers", linked to their volumes by name) and an
    # extra ("Attachments", filed as a special of the series) - services/dump_extras.py
    blade = dump / "Manga" / "Paper Blade"
    for v in (1, 2):
        cbz(blade / f"Paper Blade, v{v:02d} [2010].cbz", f"Paper Blade {v}", 20, PALETTE[v])
    cbz(blade / "Attachments" / "Paper Blade, Official Fanbook [2014].cbz", "Paper Blade Fanbook", 12, PALETTE[5])
    (blade / "Covers").mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(("12v0.jpg", "12v1.jpg", "12v2.jpg", "12v2dvd.jpg")):
        (blade / "Covers" / name).write_bytes(jpeg(page(f"Alt cover {name}", 0, PALETTE[i % len(PALETTE)])))
    cbz(dump / f"{long_name} 002 (2024).cbz", "Long Chronicles 2", 18, PALETTE[3])
    # 0.57: a Dump frame of long scene-style names; its edit forms must fit a phone (scripts/ui_phone_overflow.py)
    for v in (20, 21):
        cbz(dump / f"Example Archives - The Amazing Paper Knight v{v} (2018) (Digital) (Sample-Scans).cbz",
            f"Archives APK {v}", 8, PALETTE[0])
    # and names with no space to break at (series names of 50+ characters, file names of 100+)
    for v in (1, 2):
        cbz(dump / f"Amazing_Paper_Knight_Archives_Hardcover_Collection_Volume_{v:03d}_(2018)_(Digital)_(Sample-Scans).cbz",
            f"Archives HC {v}", 8, PALETTE[5])
    shutil.copy(asm / "The Amazing Paper Knight 001 (2018).cbz", dump / "APK 1 copy.cbz")
    # 0.31: a ZIP of comics (unpacked into "Sample Pack/") and a password-protected one (left as it is, with the
    # reason on its Dump card)
    pack = root / ".pack"
    for n in (1, 2):
        cbz(pack / f"Sample Pack {n:03d}.cbz", f"Sample Pack {n}", 6, PALETTE[n])
    for name, locked in (("Sample Pack.zip", False), ("Locked Pack.zip", True)):
        with zipfile.ZipFile(dump / name, "w") as z:
            for n in (1, 2):
                z.write(pack / f"Sample Pack {n:03d}.cbz", f"Sample Pack/Sample Pack {n:03d}.cbz")
        if locked:  # the encryption flag in every header: the app refuses it as password-protected
            data = bytearray((dump / name).read_bytes())
            for sig, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
                i = data.find(sig)
                while i != -1:
                    data[i + at] |= 1
                    i = data.find(sig, i + 4)
            (dump / name).write_bytes(bytes(data))
    shutil.rmtree(pack)
    # marks the folder as a throw-away sample library: smoke_api.py runs on it without --even-if-in-use
    (root / write_guard.SAMPLE_MARKER).write_text("Made by scripts/make_sample_library.py\n", encoding="utf-8")
    print(f"Sample library created in {root.resolve()}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "library"))
