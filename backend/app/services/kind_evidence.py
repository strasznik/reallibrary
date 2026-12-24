"""1.4: what a Dump file is (a book, a comic, a manga, an artbook, a magazine), decided from every source the app
has, each one checking the others.

Until 1.3 the Dump decided a file's kind from the file alone (the hint folders, the file type, the text layer of a
lone PDF, ``text_pdf.py``) and every other source only ran after that guess: the ISBN lookup only for files already
proposed as books, ComicVine only for comics, the AI's book questions only for books. So they never checked each
other. Here every source gives a *vote*: ``Vote(source, kind, strength, reason)``.

Strong votes (each one alone is enough):

* **ComicVine** (``comicvine``): the file is linked to a concrete ComicVine issue or volume (``Comic.cv_issue_id``, a
  matched ``cv_volume_id``: the ``metadata`` job, a sidecar, ComicInfo.xml), or the search of a book-looking file
  (``services/dump_kind_check.py``) found a volume of its name that the file's publisher or an issue of its number
  and year confirms. A comic, or a manga when the volume's publisher publishes manga only (``manga_publisher``).
  A name alone is only a weak vote: novels and their comic adaptations share titles.
* **The ISBN's catalogue record** (``isbn``): comic or manga subjects say comic or manga, other subjects say book
  (``text_pdf.catalog_kind``, stored answers only). A record without subjects is a weak vote of no kind, and a book's
  is weak for a comic archive and next to artbook words: catalogues file many comics under their genre only and have no
  word for an artbook.
* **The AI** (``ai``): one short question about the file (``dump_kind_check``); strong from ``AI_STRONG``
  confidence on.

* **A known magazine title** in the file's name or its embedded title (``name``, ``magazine_votes``), or two hints of a
  periodical together (an ISSN without an ISBN, a magazine-only download site, a publisher of periodicals, a name
  like an issue's). It needs no network; ``_weigh`` says who wins when the catalogue or ComicVine disagrees.

Weak votes (shown, never deciding more than the rules before 1.4 did): the file's own evidence (the pages of a sampled
PDF, ``text_pdf.book_sign``; the file type), the Dump hint folder, artbook words and magazine-like names. *Grey pages*
(``FILE_GREY``: an archive named as a volume, as long as a manga volume, with no colour on three inside pages) say
"perhaps a manga": black and white comics look the same, so this alone only offers the Manga library on the card. It
decides together with a second, independent sign of a manga that is weak on its own (``_grey_confirmed``): the release
tag at the end of the name that the user's own library knows from manga (``release_tag_vote``), the AI unsure, a
ComicVine series of the name.

``combine``: strong votes that agree decide, and the certainty is how many strong sources agree (1 to 3 of
``STRONG_SOURCES``); comic and manga agree (a catalogue often files a manga under comics: manga wins when a strong
source says manga). Strong votes of different kinds are a *conflict*: no automatic decision, the proposal keeps the
library it has (``organizer.propose``) and the Dump card offers the kinds to pick. Only weak votes: the rules of
1.3 decide, unchanged. A single strong source that the file's own pages contradict (``argues``) still decides, but the
AI is asked for a second opinion (``dump_kind_check.asks_when_unsure``).

A library series of the same name leads a file to its library (``organizer.series_lead``), unless a strong vote that can
tell the two kinds apart says the file is something else (``denies``).

Where votes may decide (``applies``): a file in the Dump outside the hint folders and a series folder's extras, of
a type both a comic and a book can have (PDF, EPUB, comic archives), whose format the user did not lock. A hint
folder, a book-only file type (MOBI, AZW3, FB2, ...) and the user's library or format choice on the card keep their
priority: the votes are not shown on such a card (``card``). Everything here reads the database only; the network
sources store their answers first (``isbn_cache``, ``Comic.kind_votes_json``).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import KIND_ARTBOOK, KIND_BOOK, KIND_COMIC, KIND_MAGAZINE, KIND_MANGA, Comic, Library, OrganizeItem

STRONG, WEAK = "strong", "weak"
STRONG_SOURCES = ("comicvine", "isbn", "ai")
KINDS = (KIND_BOOK, KIND_COMIC, KIND_MANGA, KIND_ARTBOOK, KIND_MAGAZINE)
AI_STRONG = 0.8  # the AI's confidence from which its answer decides on its own

# reason codes (the Dump card's chips: frontend components/DumpExtras.tsx, KindEvidence)
CV_ISSUE = "cv_issue"  # linked to a ComicVine issue
CV_VOLUME = "cv_volume"  # linked to a ComicVine volume
CV_FOUND = "cv_found"  # the search found a volume its publisher or an issue confirms
CV_NAME = "cv_name"  # the search found a volume of the name only (weak)
CV_NONE = "cv_none"  # the search found nothing (no vote; shown so the user knows it was asked)
ISBN_SUBJECTS = "isbn_subjects"  # the catalogue's category
ISBN_NO_SUBJECTS = "isbn_no_subjects"  # a record without a category (weak, no kind)
AI_ANSWER = "ai"
FILE_TEXT = "file_text"  # text on the pages of a PDF
FILE_SCANNED = "file_scanned"  # pictures only on the pages of a PDF
FILE_STORE = "file_store"  # a PDF without text, named like a book shop's or a book archive's file
FILE_PAPER = "file_paper"  # a PDF without text whose pages are white and have no colour: a scanned book
FILE_GREY = "file_grey"  # an archive of a volume's length with grey pages inside: perhaps a manga
FILE_EBOOK = "file_ebook"  # an EPUB (or another e-book type)
FILE_ARCHIVE = "file_archive"  # a comic archive (CBZ, CBR, CB7, CBT)
RELEASE_TAG = "release_tag"  # the tag at the end of the name stands on manga in the user's own library
FOLDER = "folder"  # a Dump hint folder
NAME_ARTBOOK = "name_artbook"
NAME_MAGAZINE = "name_magazine"
MAGAZINE_TITLE = "magazine_title"  # the name holds a known magazine title (strong)
ISSN = "issn"  # an ISSN printed in a file that has no ISBN
MAGAZINE_SITE = "magazine_site"  # the tag of a download site that has magazines only
MAGAZINE_PUBLISHER = "magazine_publisher"  # a publisher of periodicals

AMBIGUOUS_EXTS = frozenset({".pdf", ".epub", ".kepub", ".cbz", ".cbr", ".cb7", ".cbt"})
GREY_PAGES = (140, 260)  # a manga volume's length
GREY_COLOUR = 2.0  # per cent of coloured pixels up to which a page is grey
EPUB_TEXT = 2000  # characters from which an EPUB is a text; below, its pages are pictures
COMIC_ARCHIVE_EXTS = frozenset({".cbz", ".cbr", ".cb7", ".cbt", ".zip", ".rar", ".7z", ".tar"})


@dataclass(frozen=True)
class Vote:
    source: str  # comicvine | isbn | ai | file | folder | name | tag | issn | site | publisher
    kind: str | None  # one of KINDS, or None (a source that answered without a kind)
    strength: str  # STRONG | WEAK
    reason: str
    detail: dict | None = None  # what the card says about it beyond the reason (RELEASE_TAG: the tag and its files)

    def as_dict(self) -> dict:
        out = {"source": self.source, "kind": self.kind, "strength": self.strength, "reason": self.reason}
        return out | {"detail": self.detail} if self.detail else out


@dataclass(frozen=True)
class Decision:
    kind: str | None = None  # the decided kind (None: no strong vote, or a conflict)
    certainty: int = 0  # strong sources that agree
    conflict: bool = False
    kinds: tuple[str, ...] = ()  # a conflict's kinds (comic and manga as one, the more specific named)
    sources: tuple[str, ...] = field(default=())  # the strong sources behind ``kind``

    @property
    def reason(self) -> str | None:
        return self.sources[0] if self.sources else None

    def as_dict(self) -> dict:
        return {"kind": self.kind, "certainty": self.certainty, "of": len(STRONG_SOURCES), "conflict": self.conflict,
                "kinds": list(self.kinds)}


def family(kind: str | None) -> str | None:
    """Comic and manga are one family: a strong comic vote and a strong manga vote agree."""
    return KIND_COMIC if kind == KIND_MANGA else kind


def combine(votes: list[Vote]) -> Decision:
    """The decision of a file's votes: strong ones that agree decide (certainty = how many strong sources agree),
    strong ones of different kinds are a conflict, weak ones decide nothing here."""
    strong = [v for v in votes if v.strength == STRONG and v.kind in KINDS]
    if not strong:
        return Decision()
    by_family: dict[str, list[Vote]] = {}
    for vote in strong:
        by_family.setdefault(family(vote.kind), []).append(vote)
    if len(by_family) > 1:
        kinds = []
        for fam, group in by_family.items():
            kinds.append(KIND_MANGA if any(v.kind == KIND_MANGA for v in group) else fam)
        order = {k: i for i, k in enumerate(KINDS)}
        return Decision(conflict=True, kinds=tuple(sorted(kinds, key=lambda k: order.get(k, 99))))
    fam, group = next(iter(by_family.items()))
    kind = KIND_MANGA if any(v.kind == KIND_MANGA for v in group) else fam
    sources = tuple(dict.fromkeys(v.source for v in group))
    # the name and the hints of a periodical count as one source, whatever how many of them speak
    asked = sum(1 for s in sources if s in STRONG_SOURCES)
    return Decision(kind=kind, certainty=min(len(STRONG_SOURCES), asked + (len(sources) > asked)), sources=sources)


def weak_disagree(votes: list[Vote]) -> bool:
    """Votes of different kinds among the weak ones (comic and manga agree): the file's evidence argues."""
    kinds = {family(v.kind) for v in votes if v.strength == WEAK and v.kind in KINDS}
    return len(kinds) > 1


def _pictures(comic: Comic) -> bool | None:
    """The pages of a PDF or an EPUB are pictures (True), text (False), or nothing sure is known (None: a page of some
    text, a file whose pages were not read)."""
    from .text_pdf import SOME_TEXT, TEXT_PAGE_CHARS

    if comic.file_ext in (".epub", ".kepub"):
        return None if comic.text_chars is None else comic.text_chars < EPUB_TEXT
    chars = comic.pdf_page_chars
    if comic.file_ext != ".pdf" or chars is None or SOME_TEXT <= chars < TEXT_PAGE_CHARS:
        return None
    return chars < SOME_TEXT


def argues(comic: Comic, decision: Decision) -> bool:
    """One strong source decided, and the pages say something else: a catalogue's comic full of text (a book about
    comics), its book of nothing but pictures (catalogues file many comics under their genre only), a ComicVine comic
    with a manga's grey pages from a publisher nobody knows for manga. The source still decides; the AI is asked."""
    if len(decision.sources) != 1:
        return False
    if decision.sources == ("comicvine",):
        return decision.kind == KIND_COMIC and grey_volume(comic)
    if decision.sources != ("isbn",):
        return False
    if decision.kind == KIND_BOOK:
        return _pictures(comic) is True and pages_unclear(comic)
    return _pictures(comic) is False


def pages_unclear(comic: Comic) -> bool:
    """A PDF or an EPUB whose pages do not say what it is: a PDF of pictures, or with little text, that has neither a
    shop's name nor a scanned book's paper (``text_pdf.book_sign``), an EPUB of pictures, or one whose pages could not
    be read."""
    from .text_pdf import REASON_PAPER, REASON_STORE, book_sign

    if comic.file_ext not in (".pdf", ".epub", ".kepub") or _pictures(comic) is False:
        return False
    return comic.file_ext != ".pdf" or book_sign(comic, comic.file_name) not in (REASON_STORE, REASON_PAPER)


# --- where votes may decide ---------------------------------------------------------------------------------------

def _parts(library: Library, path: Path) -> tuple[str, ...] | None:
    try:
        return path.relative_to(library.path).parts
    except ValueError:
        return None


def hint_folder(library: Library | None, path: Path) -> str | None:
    """The kind a Dump hint folder (Dump/Books, Dump/Comics, ...) gives the file, else None."""
    from .scanner import DUMP_KIND_FOLDERS

    if library is None or not library.is_dump:
        return None
    parts = _parts(library, path)
    if parts and len(parts) > 1 and parts[0].lower() in DUMP_KIND_FOLDERS:
        return DUMP_KIND_FOLDERS[parts[0].lower()]
    return None


def applies(comic: Comic, path: Path | None = None) -> bool:
    """Whether the votes may decide this file's kind (the module text): a Dump file outside the hint folders and a
    series folder's extras, of a type both comics and books have, no format locked by the user, not an attachment."""
    from .books import file_ext
    from .library import locked_fields
    from .scanner import ATTACHMENT_DIRS

    library = comic.library
    path = path or Path(comic.path)
    if library is None or not library.is_dump or comic.file_role == "attachment" or comic.format == "attachment":
        return False
    if file_ext(path.name) not in AMBIGUOUS_EXTS:
        return False
    parts = _parts(library, path)
    if parts is None or hint_folder(library, path) is not None:
        return False
    if any(part.lower() in ATTACHMENT_DIRS for part in parts[:-1]):
        return False  # a series folder's extra stays with its series (dump_extras.py)
    return "format" not in locked_fields(comic)


# --- the votes ----------------------------------------------------------------------------------------------------

def stored(comic: Comic) -> dict:
    """What the network sources stored on the file (``Comic.kind_votes_json``): {"comicvine": {...}, "ai": {...},
    "isbn_checked": "<isbn>"}."""
    try:
        data = json.loads(comic.kind_votes_json or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def store(comic: Comic, **values) -> None:
    """Merges ``values`` into ``Comic.kind_votes_json`` (None removes a key)."""
    data = stored(comic)
    for key, value in values.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    comic.kind_votes_json = json.dumps(data, sort_keys=True) if data else None


def manga_publisher(db: Session, name: str | None) -> bool:
    """A publisher of manga only: one of the setting ``manga_publishers``, one the shared publisher list files under
    manga and nothing else, in any spelling it knows (never a house that has comics too), or one the list does not
    know whose own name says so ("Example Manga"). A publisher the user took off the setting's built-in list is none."""
    from ..settings_store import DEFAULT_MANGA_PUBLISHERS, get_setting
    from .filename_parser import series_key
    from .publisher_list import resolve

    if not name:
        return False
    own = {series_key(p) for p in get_setting(db, "manga_publishers") or []}
    entry = resolve(name)
    keys = {series_key(name), series_key(entry.name) if entry is not None else ""} - {""}
    if keys & own:
        return True
    if keys & {series_key(p) for p in DEFAULT_MANGA_PUBLISHERS}:
        return False
    return set(entry.kinds) == {KIND_MANGA} if entry is not None else re.search(r"\bmanga\b", name, re.I) is not None


_KANA = re.compile("[\u3041-\u3096\u30a1-\u30fa]")
_EAST_ASIAN = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3]")  # Chinese characters, Hangul
_SAYS_MANGA = re.compile(r"[(\[]manga[)\]]", re.I)


def manga_name(comic: Comic) -> bool:
    """A comic archive whose name says manga: "(Manga)" in brackets, or a Japanese or Korean name: kana, or Chinese
    characters or Hangul in a name whose volume or chapter number the file-name parser read ("例 第05巻",
    ``Comic.number_kind``)."""
    if (comic.file_ext or "") not in COMIC_ARCHIVE_EXTS:
        return False
    name = comic.original_name or comic.file_name or ""
    return bool(_SAYS_MANGA.search(name) or _KANA.search(name)
                or (comic.number_kind in ("vol", "chapter") and _EAST_ASIAN.search(name)))


def comicvine_vote(db: Session, comic: Comic) -> Vote | None:
    """The file's ComicVine link (a match, a sidecar, ComicInfo.xml), else the stored search of
    ``dump_kind_check``."""
    from .comicvine import cached_volume_publisher

    if comic.cv_issue_id or (comic.cv_volume_id and comic.meta_status in ("matched", "volume")):
        reason = CV_ISSUE if comic.cv_issue_id else CV_VOLUME
        publisher = cached_volume_publisher(db, comic.cv_volume_id) if comic.cv_volume_id else None
        kind = KIND_MANGA if manga_publisher(db, publisher) else KIND_COMIC
        return Vote("comicvine", kind, STRONG, reason)
    probe = stored(comic).get("comicvine")
    if not isinstance(probe, dict):
        return None
    kind = probe.get("kind")
    if kind not in KINDS:
        return Vote("comicvine", None, WEAK, CV_NONE)
    return Vote("comicvine", kind, STRONG if probe.get("strong") else WEAK,
                CV_FOUND if probe.get("strong") else CV_NAME)


def isbn_vote(db: Session, isbn: str | None, ext: str = "") -> Vote | None:
    """The catalogue records stored for the ISBN (``isbn_cache``, filled only by the user's ISBN lookup). A "book"
    for a comic archive (``ext``) is weak: catalogues often file collected comics under their genre only (no comic
    subject), and the archive's pages are pictures, so a missing comic subject proves little there; a comic subject
    stays strong."""
    from .text_pdf import catalog_kind, has_record

    if not isbn:
        return None
    kind = catalog_kind(db, isbn)
    if kind == KIND_BOOK and ext in COMIC_ARCHIVE_EXTS:
        return Vote("isbn", kind, WEAK, ISBN_SUBJECTS)
    if kind is not None:
        return Vote("isbn", kind, STRONG, ISBN_SUBJECTS)
    if has_record(db, isbn):
        return Vote("isbn", None, WEAK, ISBN_NO_SUBJECTS)
    return None


def ai_vote(comic: Comic) -> Vote | None:
    answer = stored(comic).get("ai")
    if not isinstance(answer, dict):
        return None
    kind = answer.get("kind")
    try:
        confidence = float(answer.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    if kind not in KINDS:
        return Vote("ai", None, WEAK, AI_ANSWER)
    return Vote("ai", kind, STRONG if confidence >= AI_STRONG else WEAK, AI_ANSWER)


def file_votes(comic: Comic, path: Path) -> list[Vote]:
    """What the file itself says (weak): its pages' text layer, its type, its folder, its name."""
    from .books import file_ext
    from .scanner import artbook_name
    from .text_pdf import REASON_PAPER, REASON_STORE, TEXT_PAGE_CHARS, book_sign

    out: list[Vote] = []
    folder = hint_folder(comic.library, path)
    if folder is not None:
        out.append(Vote("folder", folder, WEAK, FOLDER))
    ext = file_ext(path.name)
    if ext == ".pdf" and comic.pdf_page_chars is not None:
        if sign := book_sign(comic, path.name):
            out.append(Vote("file", KIND_BOOK, WEAK,
                            {REASON_STORE: FILE_STORE, REASON_PAPER: FILE_PAPER}.get(sign, FILE_TEXT)))
        elif comic.pdf_page_chars < TEXT_PAGE_CHARS:
            out.append(Vote("file", KIND_COMIC, WEAK, FILE_SCANNED))
    elif ext in COMIC_ARCHIVE_EXTS:
        out.append(Vote("file", KIND_COMIC, WEAK, FILE_ARCHIVE))
        if grey_volume(comic):
            out.append(Vote("file", KIND_MANGA, WEAK, FILE_GREY))
    elif ext != ".pdf":
        out.append(Vote("file", KIND_BOOK, WEAK, FILE_EBOOK))
    if artbook_name(path.stem):
        out.append(Vote("name", KIND_ARTBOOK, WEAK, NAME_ARTBOOK))
    else:
        out += magazine_votes(comic, path)
    return out


def wants_look(library: Library, path: Path, count: int) -> bool:
    """The scanner: whether three inside pages of this archive are looked at (``FILE_GREY``): a Dump file outside the
    hint folders named as a volume ("v03") and as long as a manga volume. Everything else costs no read."""
    from .books import file_ext
    from .filename_parser import parse_filename
    from .scanner import artbook_name

    return (library.is_dump and GREY_PAGES[0] <= count <= GREY_PAGES[1]
            and file_ext(path.name) in AMBIGUOUS_EXTS & COMIC_ARCHIVE_EXTS and hint_folder(library, path) is None
            and not artbook_name(path.stem) and parse_filename(path.name).number_kind == "vol")


def inside_look(container, names: list[str], fetched: dict[str, bytes]) -> dict | None:
    """{"colour": per cent of coloured pixels of the most coloured of these pages}; None unless every page was read.
    ``fetched``: pages read already (a solid archive's come with its cover, in one pass)."""
    from .archive import ArchiveError
    from .images import file_look

    most = 0.0
    for name in names:
        try:
            seen = file_look(fetched.get(name) or container.read(name))
        except (ArchiveError, OSError):  # the page is unknown; the reader reports an unreadable one
            seen = None
        if seen is None:
            return None
        most = max(most, seen[1])
    return {"colour": round(100 * most, 1)}


def grey_volume(comic: Comic) -> bool:
    seen = stored(comic).get("look")
    colour = seen.get("colour") if isinstance(seen, dict) else None
    return (colour is not None and colour <= GREY_COLOUR and comic.number_kind == "vol"
            and GREY_PAGES[0] <= (comic.page_count or 0) <= GREY_PAGES[1])


def release_tag_vote(db: Session, comic: Comic) -> Vote | None:
    """The tag at the end of the name stands on manga in the user's library (services/release_tags.py). Weak: only
    asked for, and only counting, next to grey pages."""
    from .release_tags import manga_share

    share = manga_share(db, comic)
    return None if share is None else Vote("tag", KIND_MANGA, WEAK, RELEASE_TAG, share._asdict())


def _grey_confirmed(db: Session, comic: Comic, found: list[Vote]) -> list[Vote]:
    """Grey pages count in full together with another sign of a manga that does not decide alone: the release tag, the
    AI unsure, a ComicVine series of the name only. Not where a strong vote speaks already, a comic's included."""
    if not any(v.reason == FILE_GREY for v in found):
        return found
    if (tag := release_tag_vote(db, comic)) is not None:
        found = [*found, tag]
    if any(v.strength == STRONG and v.kind is not None for v in found) \
            or not any(v.source in ("ai", "comicvine", "tag") and v.kind == KIND_MANGA for v in found):
        return found
    return [replace(v, strength=STRONG) if v.reason == FILE_GREY else v for v in found]


def magazine_votes(comic: Comic, path: Path) -> list[Vote]:
    """What says "a periodical" without asking anyone. A known title in the name is strong (services/magazines.py).
    The others are hints, one of them never enough: a name like "<something> nr 3", an ISSN in a file without an ISBN
    (a book of a numbered series has both), the tag of a magazine-only download site, a publisher of periodicals; two
    different ones together are strong."""
    from . import magazines
    from .data_lists import shipped
    from .filename_parser import series_key
    from .text_pdf import pictures_only

    pictures = pictures_only(comic)
    guess = magazines.detect(comic, pictures=pictures)
    if magazines.by_title(guess) or (guess is not None and guess.always):
        return [Vote("name", KIND_MAGAZINE, STRONG, MAGAZINE_TITLE)]
    out = []
    if guess is not None or magazines.issue_name(path.name, pictures=pictures):
        out.append(Vote("name", KIND_MAGAZINE, WEAK, NAME_MAGAZINE))
    if (stored(comic).get("issn") or comic.issn) and not comic.isbn:
        out.append(Vote("issn", KIND_MAGAZINE, WEAK, ISSN))
    said = "".join(ch for text in (comic.original_name, comic.file_name, comic.title, comic.series_name)
                   for ch in (text or "").lower() + " " if ch.isalnum() or ch == " ")
    if any(site in said for site in magazines.MAGAZINE_SITES):
        out.append(Vote("site", KIND_MAGAZINE, WEAK, MAGAZINE_SITE))
    if comic.publisher_name and series_key(comic.publisher_name) in {
            series_key(p) for p in shipped("magazine_titles").publishers}:
        out.append(Vote("publisher", KIND_MAGAZINE, WEAK, MAGAZINE_PUBLISHER))
    return [replace(v, strength=STRONG) for v in out] if len(out) > 1 else out


def _weigh(comic: Comic, found: list[Vote], own: list[Vote]) -> list[Vote]:
    """Whose word counts more when a known magazine title and another strong source disagree. A title every file of
    which is a magazine: the others are only shown (a bookazine may have an ISBN and a book's record). Any other title
    or hint: the catalogue and ComicVine win, and the title is only shown."""
    if not any(v.kind == KIND_MAGAZINE and v.strength == STRONG for v in own):
        return found + own
    from . import magazines

    others = [v for v in found if v.strength == STRONG and v.kind not in (None, KIND_MAGAZINE)]
    guess = magazines.detect(comic) if others else None
    if guess is not None and guess.always:
        return [replace(v, strength=WEAK) if v in others else v for v in found] + own
    if any(v.source in ("isbn", "comicvine") for v in others):
        own = [replace(v, strength=WEAK) if v.kind == KIND_MAGAZINE else v for v in own]
    return found + own


def votes(db: Session, comic: Comic, path: Path | None = None, *, isbn: str | None = None) -> list[Vote]:
    """Every vote of a Dump file, strong sources first. ``isbn``: the ISBN to judge by (the scanner's, found
    before it is stored), else the file's. Database only. [] for a file outside the Dump."""
    if comic.library is None or not comic.library.is_dump:
        return []
    from .books import file_ext

    path = path or Path(comic.path)
    own = file_votes(comic, path)
    record = isbn_vote(db, isbn or comic.isbn, file_ext(path.name))
    if record is not None and record.kind == KIND_BOOK and any(v.kind == KIND_ARTBOOK for v in own):
        record = replace(record, strength=WEAK)  # a catalogue has no word for an artbook: a book is what it says of one
    found = [v for v in (comicvine_vote(db, comic), record, ai_vote(comic)) if v is not None]
    return _grey_confirmed(db, comic, _weigh(comic, found, own))


def decide(db: Session, comic: Comic, path: Path | None = None, *, isbn: str | None = None) -> Decision:
    """The votes' decision where they may decide (``applies``), else no decision (the rules before 1.4)."""
    path = path or Path(comic.path)
    if not applies(comic, path):
        return Decision()
    return combine(votes(db, comic, path, isbn=isbn))


def denies(db: Session, comic: Comic, kinds: tuple[str, ...]) -> set[str]:
    """The kinds of ``kinds`` a strong vote says the file is not: a library series of the same name there is another
    work (``organizer.series_lead``). Only a source that can tell the two apart counts. The AI can. A catalogue knows a
    manga, but files many under "comics", and has no word for an artbook. ComicVine knows a manga by its publisher, and
    calls the rest comics: grey pages of a manga's length say more. The pages themselves never argue with a series."""
    if not applies(comic):
        return set()
    out: set[str] = set()
    for vote in votes(db, comic):
        if vote.strength != STRONG or vote.kind is None:
            continue
        others = {k for k in kinds if k != vote.kind}
        if vote.source == "ai":
            out |= others
        elif vote.source in ("comicvine", "isbn") and vote.kind == KIND_MANGA:
            out |= others & {KIND_COMIC}
        elif vote.source == "comicvine" and not grey_volume(comic):
            out |= others & {KIND_MANGA}
    return out


def contested(db: Session, comic: Comic) -> bool:
    """A file the votes call a comic or manga, or argue about: the file type alone (an EPUB outside the hint
    folders) no longer makes it an evident book (``organizer.evident_book``)."""
    decision = decide(db, comic)
    return decision.conflict or family(decision.kind) == KIND_COMIC


def owner_chose(item: OrganizeItem | None) -> bool:
    """The user picked the library or the format on the card: their choice wins and the votes are not shown."""
    if item is None:
        return False
    try:
        edited = set(json.loads(item.edited_json or "[]"))
    except ValueError:
        return False
    return bool(edited & {"library_id", "format"})


def card(db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """The Dump card's evidence: {"votes": [...], "decision": {...}} while the votes may decide and the user has
    not chosen the library or the format; None otherwise. The card shows chips only when a source beyond the file
    type said something (frontend ``kindEvidence.ts``). Database only."""
    if item is None or owner_chose(item) or not applies(comic):
        return None
    found = votes(db, comic)
    decision = combine(found)
    out = {"votes": [v.as_dict() for v in found], "decision": decision.as_dict()}
    if decision.kind is not None:
        # the proposal goes where the votes say (not elsewhere by a sibling's lead or a stale proposal): only then
        # the card claims the certainty
        library = db.get(Library, item.library_id) if item.library_id else None
        out["decision"]["followed"] = library is not None and family(library.kind) == family(decision.kind)
    return out
