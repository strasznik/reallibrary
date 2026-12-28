from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import event
from sqlalchemy.orm import Mapped, Session, defer, lazyload, load_only, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# Library kinds — decides default reading direction, naming template, file types and metadata sources.
KIND_COMIC = "comic"
KIND_MANGA = "manga"
KIND_ARTBOOK = "artbook"
KIND_BOOK = "book"  # e-books: EPUB, PDF, MOBI/AZW, FB2, DJVU, ... (no ComicVine, metadata from the file)
# audiobooks. Their items are rows of ``audiobooks`` (a folder of tracks or one M4B/MP3 file),
# never ``comics`` rows: no comic scan, job, Dump frame or file move ever sees them (services/audiobooks.py)
KIND_AUDIOBOOK = "audiobook"
# training videos (video courses). Items are rows of ``video_courses`` (a course folder of
# chapter folders and lesson videos, or one loose video), never ``comics`` rows (services/videos.py)
KIND_VIDEO = "video"
# magazines (issues of periodicals). Items are ``comics`` rows (PDF / EPUB / CBZ readers), named
# as title + issue number + cover date, one series per title, specials without a number (services/magazines.py)
KIND_MAGAZINE = "magazine"
# podcasts (an optional kind: no library of it unless the user adds one). Items are rows of ``podcasts``: ONE folder
# = one podcast, its audio and video files = the episodes (services/podcasts.py); never ``comics`` rows
KIND_PODCAST = "podcast"
# saved web pages, a read-later section (an optional kind, asked by the setup wizard). Items are rows of ``articles``:
# ONE folder = one article (Markdown + local pictures + the MHTML copy), never ``comics`` rows (services/articles.py).
# Always a managed library: the app writes every article it saves into it
KIND_ARTICLE = "article"
# EXPERIMENTAL "Watch later": YouTube videos the user saves are downloaded with yt-dlp (an optional kind, off unless
# the administrator adds it; a deliberate exception to "no content downloads", see docs/DEVELOPMENT.md). Items are rows
# of ``watch_videos``: ONE folder = one video (the file, its subtitles, its thumbnail and ``watch.json``), never
# ``comics`` rows (services/watch_later.py). Always a managed library: the app writes every video into it
KIND_WATCH = "watch_later"
LIBRARY_KINDS = (KIND_COMIC, KIND_MANGA, KIND_ARTBOOK, KIND_BOOK, KIND_AUDIOBOOK, KIND_VIDEO, KIND_MAGAZINE,
                 KIND_PODCAST, KIND_ARTICLE, KIND_WATCH)

# Publication formats.
FMT_ISSUE = "issue"
FMT_ONE_SHOT = "one_shot"
# 1.7: a yearly extra-sized issue of a series. Its own numbering (Annual #1, or the year), outside the issue numbering
# of the series it sits in; a series of annuals ("X Annual") counts its own gaps (services/missing.py, coverage.py)
FMT_ANNUAL = "annual"
FMT_TPB = "tpb"
FMT_OMNIBUS = "omnibus"
# 0.28: bigger than an omnibus, a whole story arc in one archive. Only a .cbz/.cbr whose name says "story arc"
# (formats.is_story_arc_name); a .txt of the same name next to it lists the issues inside (services/story_arc.py)
FMT_STORY_ARC = "story_arc"
FMT_MANGA = "manga"  # a tankobon volume: like a TPB, but it collects chapters, not issues (no indicia OCR)
FMT_ARTBOOK = "artbook"
FMT_BOOK = "book"
FMT_ATTACHMENT = "attachment"  # a file that goes with a book (extras ZIP, maps PDF, audio): never read as pages
FMT_UNKNOWN = "unknown"
FORMATS = (FMT_ISSUE, FMT_ONE_SHOT, FMT_ANNUAL, FMT_TPB, FMT_OMNIBUS, FMT_STORY_ARC, FMT_MANGA, FMT_ARTBOOK, FMT_BOOK, FMT_ATTACHMENT, FMT_UNKNOWN)
# What a user may pick in the editors: "attachment" follows the file type (book_files.py), never an edit
EDITABLE_FORMATS = tuple(f for f in FORMATS if f != FMT_ATTACHMENT)
# Role of a file in a book (Books library): the book itself (""), another format of the same book, or an
# attachment of it. Formats and attachments point at the book's own row (Comic.book_id) and have no series.
ROLE_FORMAT = "format"
ROLE_ATTACHMENT = "attachment"
# Western collected editions: they contain single issues (coverage map, indicia OCR).
COLLECTED_FORMATS = (FMT_TPB, FMT_OMNIBUS, FMT_STORY_ARC)
LOCK_OWNER, LOCK_RULE = "owner", "rule"  # 0.45: Series.year_locked_by
LOCK_MERGE = "merge"  # 0.45: Series.name_locked_by, the pin a "Merge series" set (undone with the last merge)
# Numbered "Vol." books that never split into runs by year (TPB v01 2012, v02 2015 are one series).
VOLUME_FORMATS = (FMT_TPB, FMT_OMNIBUS, FMT_STORY_ARC, FMT_MANGA)
# The formats a library of each kind offers (editors, bulk edit, Dump) and accepts (0.28): Books and
# Artbooks hold books only; a story arc is a Comics thing; "artbook" is no format of its own any more.
KIND_FORMATS = {
    KIND_COMIC: (FMT_ISSUE, FMT_ONE_SHOT, FMT_ANNUAL, FMT_TPB, FMT_OMNIBUS, FMT_STORY_ARC, FMT_MANGA, FMT_UNKNOWN),
    KIND_MANGA: (FMT_ISSUE, FMT_ONE_SHOT, FMT_TPB, FMT_OMNIBUS, FMT_MANGA, FMT_UNKNOWN),
    KIND_ARTBOOK: (FMT_BOOK,),
    KIND_BOOK: (FMT_BOOK,),
    KIND_AUDIOBOOK: (),  # no comic or book file ever goes into an audiobook library
    KIND_VIDEO: (),  # nor into a video library
    KIND_PODCAST: (),  # nor into a podcast library
    # an issue: "issue" for a PDF or a comic archive, "book" for an e-book file (EPUB, MOBI: read as an e-book); a
    # special is an issue with ``Comic.special``
    KIND_MAGAZINE: (FMT_ISSUE, FMT_BOOK),
}


def formats_for_kind(kind: str | None) -> tuple[str, ...]:
    """What may be picked for a comic of a library of ``kind`` (None or the Dump: every editable format)."""
    return KIND_FORMATS.get(kind or "", EDITABLE_FORMATS)


# Kinds that ComicVine does not catalogue.
NO_COMICVINE_KINDS = (KIND_ARTBOOK, KIND_BOOK, KIND_AUDIOBOOK, KIND_VIDEO, KIND_MAGAZINE, KIND_PODCAST,
                      KIND_ARTICLE, KIND_WATCH)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # the app version whose "What's new" this user has seen (services/whats_new.py); a new account gets the running
    # version, so only a later update shows the dialog
    last_seen_version: Mapped[str | None] = mapped_column(String(32))
    limited_libraries: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class LibraryGrant(Base):
    """An empty allow-list is distinct from full access. A reused library id never inherits a grant."""
    __tablename__ = "library_grants"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), primary_key=True)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    user_agent: Mapped[str | None] = mapped_column(String(255))

    user: Mapped[User] = relationship()


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)  # JSON-encoded


LIBRARY_MANAGED, LIBRARY_IN_PLACE = "managed", "in_place"
LIBRARY_MODES = (LIBRARY_MANAGED, LIBRARY_IN_PLACE)
CHANGE_DETECTION = ("auto", "events", "scheduled", "manual")


class Library(Base):
    """A watched root folder. Exactly one library is the Dump (inbox) — files there
    wait for the user to accept a proposed place in a regular library."""

    __tablename__ = "libraries"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default=KIND_COMIC)  # comic | manga | artbook | book
    is_dump: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # Off: hidden from everyone (sidebar, lists, Home, OPDS), not scanned or watched, not a Dump target.
    # The rows and files stay as they are; switching it back on shows everything again. The Dump is always on.
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # How the app treats the folder (services/write_guard.py): "managed" (the default, every library made before the
    # mode existed): the app files, renames, tidies and trashes files there and writes sidecars and own notes next to
    # them; "in_place": the files stay exactly as they are - nothing is written, moved or deleted under the folder
    # (extras live in the data folder, "remove" hides the item in the app).
    mode: Mapped[str] = mapped_column(String(16), default=LIBRARY_MANAGED, server_default=LIBRARY_MANAGED)
    # How changes made outside the app are noticed in an in-place library (services/change_detect.py): "auto" (events
    # where the file system delivers them, else the scheduled stat-only check), "events", "scheduled", "manual".
    # Managed libraries ignore it (the watcher, as before).
    change_detection: Mapped[str] = mapped_column(String(16), default="auto", server_default="auto")
    # the last scheduled stat-only check of an in-place library (UTC), so a restart does not check again at once
    checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    # which folder held the library's files when they were last seen (services/library_disk.py)
    folder_ino: Mapped[str | None] = mapped_column(String(24))

    @property
    def in_place(self) -> bool:
        return (self.mode or LIBRARY_MANAGED) == LIBRARY_IN_PLACE


class Publisher(Base):
    __tablename__ = "publishers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    cv_id: Mapped[int | None] = mapped_column(Integer)


class Series(Base):
    """Comics grouped by normalized name — "Spider-Man Vol1" and "Spider man Vol2"
    land in the same series."""

    __tablename__ = "series"
    __table_args__ = (UniqueConstraint("library_id", "key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255))
    publisher_id: Mapped[int | None] = mapped_column(ForeignKey("publishers.id", ondelete="SET NULL"))
    year: Mapped[int | None] = mapped_column(Integer)
    cv_volume_id: Mapped[int | None] = mapped_column(Integer)
    # how many issues ComicVine lists for the volume (known after a match) -> "complete run" shelf
    cv_issue_count: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    # 0.53: who wrote ``description``: "owner" (the series editor), "comicvine" / "ai:<provider>" (the bulk job
    # ``series_describe``), "none" (that job's AI did not know the series: not asked again); NULL = before 0.53
    description_source: Mapped[str | None] = mapped_column(String(32))
    # Set when the user renamed the series by hand — scans keep that name.
    name_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.45: who pinned it: LOCK_OWNER (renamed by hand) or LOCK_MERGE (a merge into it; the undo of the last
    # active merge unpins it, never a pin the user set before or since)
    name_locked_by: Mapped[str | None] = mapped_column(String(8))
    # 0.46: the last "Recalculate coverage" run (services/coverage_recalc.py): {"at", "job_id", "ocr", "ai", ...}
    coverage_recalc_json: Mapped[str | None] = mapped_column(Text)
    # 0.44: the start year the user set (Dump "Start year", an AI run split he applied): no ComicVine link, file
    # or merge moves ``year`` away from it, and automatic paths keep the series' comics in it
    year_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.45: who set ``year_locked``: LOCK_OWNER (start year, applied AI split, Split by runs) or LOCK_RULE (the run
    # rule made the series of its own on accept). A rule lock does not stop "Join runs" from offering a join.
    year_locked_by: Mapped[str | None] = mapped_column(String(8))
    # last ComicVine check for new volumes (manga, services/releases.py): {checked, volume_id, newer, error?}
    releases_json: Mapped[str | None] = mapped_column(Text)
    # the universe set by hand ("Ultimate Universe"); empty = guessed from the publisher (library.front_line)
    universe: Mapped[str | None] = mapped_column(String(120))
    # 0.79 (books may also belong to a universe): a book series' universe as the book AI proposed it
    # (services/book_universes.py): a proposal only, never the universe itself; shown to admins on the series page
    universe_ai: Mapped[str | None] = mapped_column(String(120))
    # 0.56 (books part 1): a book cycle's total number of volumes ("Wiedźmin" 8) and who set it: "owner"
    # (locked: nothing else writes over it), "ai", or an outside source ("isbn", ...; services/book_cycles.py)
    book_total: Mapped[int | None] = mapped_column(Integer)
    book_total_source: Mapped[str | None] = mapped_column(String(16))
    # 0.66 (the run info says when its issues came out): what a run of collected editions collects,
    # kept as information only (never its start year, which is its first edition's year): {"issues_from": 1995,
    # "name": "Star Wardens (1995)", "collects": "...", "source": "ai_split"} from an applied AI split
    run_info_json: Mapped[str | None] = mapped_column(Text)
    # the start year of the run this series is (a series is a run: its issues and every edition that reprints
    # them; services/run_match.py) and where it comes from: "list" (a collected list names it), "comicvine" (the
    # volume's start year), "owner" (the user chose the run) or "cover" (the first cover date held: the run may have
    # begun the year before). Separate from ``year``, which is what the series shows and is never changed by it
    run_start: Mapped[int | None] = mapped_column(Integer)
    run_source: Mapped[str | None] = mapped_column(String(12))
    # a creative run (services/creative_runs.py): one writer's run the publisher numbered as several volumes, kept
    # as one series once confirmed: {"volumes": [2011, 2014], "writer": "Ann Writer", "source": "comicvine" | "ai" |
    # "owner", "evidence": ...}; its single issues carry their volume's start year in ``Comic.volume``
    creative_json: Mapped[str | None] = mapped_column(Text)
    # the character or title the user shows this series under in the library's Titles view; empty = worked out from its
    # name, titles and collected lists (services/title_groups.py)
    title_group: Mapped[str | None] = mapped_column(String(255))
    # 0.76 ("set this cover as the series cover"): the comic or book (its own row) whose current cover is the
    # series cover; NULL = automatic (the first in series order). Only used while that comic is still a listed item of
    # this series (``series_cover.chosen``): trashed, missing, moved away = the automatic cover again. Deleting the
    # comic clears it (SET NULL; ids come back, so the reference must not outlive its comic). ``use_alter``: series
    # and comics point at each other
    cover_comic_id: Mapped[int | None] = mapped_column(
        ForeignKey("comics.id", ondelete="SET NULL", use_alter=True, name="fk_series_cover_comic"), index=True)

    library: Mapped[Library] = relationship()
    publisher: Mapped[Publisher | None] = relationship()
    comics: Mapped[list["Comic"]] = relationship(back_populates="series", foreign_keys="Comic.series_id")


comic_tags = Table(
    "comic_tags",
    Base.metadata,
    Column("comic_id", ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True),
    # its own index: "the items of this tag" (a tag's page, a merge, the delete of a tag) reads no other tag's links
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
    # who put the tag on the item: "manual" (the user) or "auto" (an automatic source); only automatic tags count
    # towards universe_tags.MAX_AUTO_TAGS (services/tag_links.py). The ORM inserts links without it (the default
    # applies), so the paths that know the source stamp it (tag_links.mark)
    Column("source", String(8), nullable=False, default="manual", server_default="manual"),
)


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("kind", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # character | team | arc | concept | location | genre | tag
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255), index=True)
    # ComicVine id of the character/team/arc/... (story arcs use it to list the whole arc)
    cv_id: Mapped[int | None] = mapped_column(Integer)


class Comic(Base):
    __tablename__ = "comics"
    __table_args__ = (
        # only the rows that have a book: nearly every row has none, and SQLite took an index over all of them for
        # "book_id IS NULL" (what every list asks) before the one that finds the few rows of a series
        Index("ix_comics_book_id", "book_id", sqlite_where=text("book_id IS NOT NULL")),
        # services/authors.py looks through the people of every item: here it reads their names without the rows
        Index("ix_comics_people", "book_id", "missing", "library_id", "creators_json",
              sqlite_where=text("creators_json <> '{}'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    file_name: Mapped[str] = mapped_column(String(512))
    file_ext: Mapped[str] = mapped_column(String(8))
    # The name the file arrived with, kept when the app renamed it (template, "(2)" suffix) so the
    # rename is never for good: "Restore original name" puts it back. Empty = never renamed by the app.
    original_name: Mapped[str | None] = mapped_column(String(512))
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    file_mtime: Mapped[float] = mapped_column(Float, default=0)
    # KOReader's partial MD5 of the file (services/kosync.py): how e-paper readers name a book when they sync
    ko_hash: Mapped[str | None] = mapped_column(String(32), index=True)
    # the file's own date as it came in (first import, an upload keeps the browser's date): later rewrites by the
    # app (ComicInfo.xml, CBZ conversion) change file_mtime, never this; null = unknown (rewritten before 0.10)
    original_mtime: Mapped[float | None] = mapped_column(Float)
    quick_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    # SHA-256 of the current bytes; None = not computed yet (or the file changed since). The hashes the file had
    # before (as it entered the library, before a ComicInfo.xml write, a conversion or a replace) are kept in
    # ``comic_hashes`` (services/hashes.py).
    full_hash: Mapped[str | None] = mapped_column(String(64))
    # "Same pages" fingerprint of a comic archive (services/hashes.py): SHA-256 over the size and CRC-32 of every
    # page image in reading order, read from the archive's directory (no decompression); metadata members
    # (ComicInfo.xml, ...) do not count. None = not computed yet, "" = none for this file (PDF, CBT, e-book,
    # attachment, an archive without CRCs).
    content_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    # the archive's other members (not pages) as {name: "size:crc32"}: which metadata files differ between two
    # copies with the same pages, without opening either file again
    content_extras_json: Mapped[str | None] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    missing: Mapped[bool] = mapped_column(Boolean, default=False)
    # In the trash: the row (id, progress, metadata) stays so a restore brings the comic back under
    # the same id and links; it is deleted only when the trash item is deleted for good.
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    # 0.39: a read failure kept per file (services/unreadable.py): why (a reason code), first seen, last tried and
    # the file it was ("size:mtime"); automatic reads skip the file until it changes or the user retries it
    read_reason: Mapped[str | None] = mapped_column(String(24))
    read_failed_at: Mapped[datetime | None] = mapped_column(DateTime)
    read_tried_at: Mapped[datetime | None] = mapped_column(DateTime)
    read_stamp: Mapped[str | None] = mapped_column(String(48))
    read_where: Mapped[str | None] = mapped_column(String(16))  # which reader failed: the one a retry runs again
    read_message: Mapped[str | None] = mapped_column(Text)  # its message (``error`` is the scanner's only)
    # the pages of the file that are damaged while the others can be read (services/unreadable.py): {"file": "size:mtime",
    # "pages": [indexes], "first_seen", "last_tried"}; nothing skips the file for it
    damaged_pages: Mapped[str | None] = mapped_column(Text)
    # 0.40: the scanner could not read the file because of this machine (no room on the thumbnails disk, too many
    # open files, no memory, the file moved away meanwhile), not because of the file: no ``error``, nothing listed,
    # and the next scan reads it again even though its size and mtime did not change
    read_pending: Mapped[bool] = mapped_column(Boolean, default=False)

    # Pages (image entry names inside the archive, natural order; PDFs: empty)
    pages_json: Mapped[str] = mapped_column(Text, default="[]")
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    cover_page: Mapped[int] = mapped_column(Integer, default=0)
    cover_hash: Mapped[str | None] = mapped_column(String(32))
    # pixel size of the cover page: a cheap file-quality signal when choosing between copies
    cover_width: Mapped[int | None] = mapped_column(Integer)
    cover_height: Mapped[int | None] = mapped_column(Integer)
    # page previews built for this file ("Allow spoilers"): {"mtime", "pages": [..]} (services/previews.py)
    preview_json: Mapped[str | None] = mapped_column(Text)

    # Descriptive metadata
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="SET NULL"), index=True)
    series_name: Mapped[str] = mapped_column(String(255), default="")
    title: Mapped[str | None] = mapped_column(String(512))
    number: Mapped[str | None] = mapped_column(String(32))
    number_value: Mapped[float | None] = mapped_column(Float)
    # issue | vol | chapter | none — how the number was written in the source
    number_kind: Mapped[str] = mapped_column(String(16), default="none")
    # the last number of a file that holds a range ("c001-010": number 1, number_last 10; services/number_range.py)
    number_last: Mapped[str | None] = mapped_column(String(32))
    volume: Mapped[int | None] = mapped_column(Integer)
    year: Mapped[int | None] = mapped_column(Integer, index=True)
    month: Mapped[int | None] = mapped_column(Integer)
    publisher_name: Mapped[str | None] = mapped_column(String(255))
    format: Mapped[str] = mapped_column(String(16), default="unknown", index=True)
    summary: Mapped[str | None] = mapped_column(Text)
    creators_json: Mapped[str] = mapped_column(Text, default="{}")
    reading_direction: Mapped[str] = mapped_column(String(3), default="ltr")
    # ltr | rtl | None: what the file itself says (its ComicInfo, a webtoon; services/reading_direction.py)
    file_direction: Mapped[str | None] = mapped_column(String(3))
    # ISO 639-1 code (en, pl, ja, …) and where it came from (comicinfo, filename, ocr, manual, …)
    language: Mapped[str | None] = mapped_column(String(8))
    language_source: Mapped[str | None] = mapped_column(String(16))
    # Fields the user edited by hand — never overwritten by scans or ComicVine.
    locked_fields_json: Mapped[str] = mapped_column(Text, default="[]")
    # a book's names that only a guess of its file name gave ("title", "creators"; services/book_readings.py): the AI, a
    # catalogue or better metadata may replace them (``library.unsure_fields``). None: none
    unsure_fields_json: Mapped[str | None] = mapped_column(Text)
    # the name of the edition line this file belongs to when it differs from its series ("Example Hero by Ann
    # Writer" filed in the run "Example Hero (2011)"): shown on its card; the comic stays in that run's series
    # whatever a later scan reads as its series name (library._assign_series)
    edition_line: Mapped[str | None] = mapped_column(String(512))
    # 1.3: the automatic tags of a new item were decided (``library.apply_default_tags`` on its first filing into a
    # library). Items of an older version are marked by the migration: their tags change only by the user's hand or
    # the "Tidy tags" run, never by a scan.
    tags_defaulted: Mapped[bool] = mapped_column(Boolean, default=False)

    # ComicVine linkage
    cv_issue_id: Mapped[int | None] = mapped_column(Integer, index=True)
    cv_volume_id: Mapped[int | None] = mapped_column(Integer)
    cv_url: Mapped[str | None] = mapped_column(String(512))
    # 0.45: the AI filled it alone because ComicVine could not be asked (a pause after a block, a rejected key). Not "ComicVine
    # found nothing". 0.46: the job ``cv_pending_fill`` (services/cv_pending.py) asks ComicVine for it later (empty
    # fields only) while ComicVine is used automatically; ``web_recheck`` rows are fill_after_ban's.
    cv_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.46: filled by the AI alone while ComicVine was blocked (cv_pending when 0.46 came in):
    # one AI + web search question for its empty fields (job fill_after_ban, services/fill_after_ban.py) instead of
    # the ComicVine pass; cleared with cv_pending after the answer
    web_recheck: Mapped[bool] = mapped_column(Boolean, default=False)
    # pending | matched | volume | unmatched | error | skipped
    meta_status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    meta_source: Mapped[str] = mapped_column(String(32), default="filename")
    # 0.43: median size of up to 5 sampled inside pages (image headers, job page_sizes; 0 = not readable, null =
    # not read yet): rule 2 of the best version (services/quality.py)
    page_width: Mapped[int | None] = mapped_column(Integer)
    page_height: Mapped[int | None] = mapped_column(Integer)
    # 0.43: fields the AI filled from a web search and the pages it cited: {"fields": [...], "sources": [{url, title}]}
    web_sources_json: Mapped[str | None] = mapped_column(Text)
    meta_checked_at: Mapped[datetime | None] = mapped_column(DateTime)

    # Collected editions (TPB / omnibus): which issues are inside
    # na | pending | found | failed | manual
    collected_status: Mapped[str] = mapped_column(String(16), default="na", index=True)
    collected_json: Mapped[str] = mapped_column(Text, default="[]")
    collected_raw: Mapped[str | None] = mapped_column(Text)
    collected_source: Mapped[str | None] = mapped_column(String(32))
    # 0.46: the pages an AI web search cited for the list ("Recalculate coverage"): [{"url", "title"}]
    collected_sources_json: Mapped[str | None] = mapped_column(Text)
    # 0.28: the modification time of a story arc's .txt list when it was read (services/story_arc.py)
    companion_mtime: Mapped[float | None] = mapped_column(Float)

    # Books: one book can be several files (services/book_files.py). The book's own row has book_id NULL;
    # its other formats (role "format") and attachments (role "attachment", with an optional label) point at
    # it. A file of an attachment-only type (ZIP, MP3, ...) keeps the role "attachment" while it is loose.
    # suggested_book_id: an attachment the app thinks belongs to that book, waiting for the user's yes.
    book_id: Mapped[int | None] = mapped_column(Integer)
    file_role: Mapped[str] = mapped_column(String(12), default="")
    attachment_label: Mapped[str | None] = mapped_column(String(120))
    suggested_book_id: Mapped[int | None] = mapped_column(Integer, index=True)
    # the book's file name from this file's sidecar, kept until that file is scanned (a rescan after a database
    # loss meets the files in any order)
    book_ref: Mapped[str | None] = mapped_column(String(512))
    # what a link of this file changed on its book, or the book it was while it is away, to take that back when the file
    # is unlinked or returns (services/book_files.py)
    book_undo_json: Mapped[str | None] = mapped_column(Text)
    # 0.30: the book's ISBN (digits, check digit verified) from its metadata or its file name
    isbn: Mapped[str | None] = mapped_column(String(13))
    # 0.31: ISBNs read from the file (services/isbn.py): always the ISBN-13; where the primary one came from
    # (filename | epub | pdf | mobi | fb2 | comicinfo | indicia | ai | manual), other ISBNs found (JSON list), and
    # whether a 0.31 reading of the file looked for them (the Admin -> Updates task counts the rest)
    isbn_source: Mapped[str | None] = mapped_column(String(16))
    isbn_alternates: Mapped[str | None] = mapped_column(String(255))
    isbn_checked: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.31: a ZIP in the Dump holding comics or books (services/unzip.py): pending | failed | extracted | None;
    # the note is the reason of a failure or the folder it was unpacked into
    unpack_status: Mapped[str | None] = mapped_column(String(12))
    unpack_note: Mapped[str | None] = mapped_column(Text)
    # 0.29: a special of its series (annual, one-shot, holiday special, #0, #1/2) the user marked by hand: listed
    # in its own section, outside the issue numbering (gaps, coverage, runs, "next", same-issue duplicates). Kept in
    # the sidecar ("special"); the comic stays in the series the user put it in (library.assign_series)
    special: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.53: a book's type, one of the admin's list (setting ``book_types``;
    # services/book_types.py). Kept on the book's own row (formats and attachments have none of their own); a
    # user's choice locks "book_type", the AI picks only from the list and only for an empty, unlocked one
    book_type: Mapped[str | None] = mapped_column(String(64))
    # 0.53: the AI was asked for this book's type and tags (ai_fill or the ``book_classify`` pass): not again
    book_classified: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.56: the book's author links (``book_authors``) must be made again from ``creators_json`` (set by the
    # attribute events at the end of this file; services/book_authors.sync clears it). Bookkeeping only
    authors_dirty: Mapped[bool] = mapped_column(Boolean, default=False)
    # 0.56: metadata by ISBN from online catalogues (services/isbn_lookup.py). ``isbn_lookup``: None = not
    # looked up for the current ISBN yet, "found" / "none" (no catalogue knows it); ``isbn_meta_json``: which source
    # filled which field ({"isbn", "at", "sources": {source: outcome}, "fields": {field: source}, "cover": source});
    # ``print_pages``: the printed edition's page count a catalogue gives (``page_count`` stays the file's own);
    # ``cover_source``: where the shown cover comes from: "file", "placeholder" (the file has none), an online source
    # ("openlibrary", "google") or None (scanned before 0.56: the file's, or a placeholder)
    isbn_lookup: Mapped[str | None] = mapped_column(String(8))
    isbn_meta_json: Mapped[str | None] = mapped_column(Text)
    # a magazine issue's ISSN ("NNNN-NNNC", check digit verified) read from its file
    # (services/issn.py), ``issn_checked`` = the file was read for it. A magazine's ``isbn_lookup`` / ``isbn_meta_json``
    # hold the state of its ISSN lookup in the National Library ({"issn": ..., ...} instead of {"isbn": ...})
    issn: Mapped[str | None] = mapped_column(String(9))
    issn_checked: Mapped[bool] = mapped_column(Boolean, default=False)
    print_pages: Mapped[int | None] = mapped_column(Integer)
    cover_source: Mapped[str | None] = mapped_column(String(16))
    # 0.59 (one book can be in the same format in up to 3 different qualities): quality versions of a book's file
    # (services/book_versions.py, measured by services/book_quality.py). ``quality_label``: the automatic label
    # (scan, scan_hd, digital, retail, converted, ocr, sd, hd, 4k; None = not measured or nothing to tell);
    # ``quality_basis``: what it was measured from (JSON); ``quality_stamp``: size:mtime of the file it was measured
    # on (measured again when the file changes); ``quality_owner``: the user's label (low, medium, high or an
    # automatic name), wins over the automatic one; ``version_default``: the user's default version of its format
    quality_label: Mapped[str | None] = mapped_column(String(16))
    quality_basis: Mapped[str | None] = mapped_column(Text)
    quality_stamp: Mapped[str | None] = mapped_column(String(48))
    quality_owner: Mapped[str | None] = mapped_column(String(16))
    version_default: Mapped[bool] = mapped_column(Boolean, default=False)
    # Characters of text in a reflowable e-book (EPUB, MOBI/AZW3, FB2), counted when the file is read
    # (services/book_pages.py): its pages are estimated from it (1800 characters a page); ``page_count`` stays the
    # EPUB's chapter count (the reader's index). None = not counted yet, 0 = counted, nothing usable (DRM, pictures)
    text_chars: Mapped[int | None] = mapped_column(Integer)
    # a book's edition ("Wydanie II", "Wydanie 2", "Edycja polska") taken out of its title and
    # series name (``books.clean_book_title``, a shop slug's "wydanie-2"; services/book_titles.py); two books with
    # different editions are never one book (``book_duplicates.other_edition``)
    edition: Mapped[str | None] = mapped_column(String(64))
    # 1.3: a Dump PDF outside the hint folders, sampled when it is read (services/text_pdf.py): the median characters
    # of text and image objects on a few pages spread over the file. None = not sampled (any other file)
    pdf_page_chars: Mapped[int | None] = mapped_column(Integer)
    pdf_page_images: Mapped[int | None] = mapped_column(Integer)
    # 1.4: what the network sources said about a Dump file's kind (services/kind_evidence.py, dump_kind_check.py):
    # {"comicvine": {kind, strong, volume}, "ai": {kind, confidence}, "isbn_checked": isbn}; what the scanner saw in the
    # file: "issn", "look" (per cent: a PDF's {picture, white, colour}, an archive's {colour}), "comicinfo_manga" (its
    # ComicInfo.xml says "Manga: Yes"); and "read_as_manga": the app itself made it read right to left, the format it had
    # before ("" = the same), so a withdrawn proposal can be undone (library.forget_manga). None = nothing yet
    kind_votes_json: Mapped[str | None] = mapped_column(Text)
    # 1.4: the job dump_kind_check has looked at this Dump file with the sources the settings allowed then
    kind_checked: Mapped[bool] = mapped_column(Boolean, default=False)

    library: Mapped[Library] = relationship(lazy="joined")
    series: Mapped[Series | None] = relationship(back_populates="comics", foreign_keys="Comic.series_id")
    tags: Mapped[list[Tag]] = relationship(secondary=comic_tags, lazy="selectin")


# The few rows the scheduler looks for every minute or hour: an index of these rows alone, so a look that finds nothing
# reads nothing. ``migrations._indexes`` makes them on an older database. SQLite takes such an index only for a query with
# the same conditions; ``id`` makes the first one cover its query, so it is taken whatever the statistics (ANALYZE) say,
# also those of a moment when every book was marked
Index("ix_comics_authors_dirty", Comic.authors_dirty, Comic.id,  # book_authors.sync
      sqlite_where=Comic.authors_dirty.is_(True))
Index("ix_comics_cv_pending", Comic.cv_pending, sqlite_where=Comic.cv_pending.is_(True))  # cv_pending.waiting_query
Index("ix_comics_isbn_lookup", Comic.isbn_lookup, sqlite_where=Comic.isbn.is_not(None))  # isbn_lookup.waiting_ids

# The items a start looks at again (``migrations``): a series name whose key may have changed (``migrations._keyed_anew``)
# or whose spaces are untidy, no original date yet. SQLite keeps the index whatever version of the app writes, so no start
# reads the table for them and none has to remember what the one before did. Another condition = another name of the index
LOOKED_AT_AT_START = ("(series_name GLOB '*[^ -~]*' OR instr(series_name, '++') > 0 OR instr(series_name, '#') > 0"
                      " OR instr(series_name, '  ') > 0 OR series_name <> trim(series_name) OR original_mtime IS NULL)")
Index("ix_comics_start", Comic.series_name, Comic.series_id, Comic.original_mtime, sqlite_where=text(LOOKED_AT_AT_START))


# 0.36: what lists of comics read (api.common.comic_summary, series cards, Home shelves, reading order, "next",
# missing numbers). A whole row carries the page list, descriptions, OCR text and previews (most of its bytes) and
# its tags (one more query): in a large library loading them took most of /home and /series. List queries load these
# columns only (``list_load``); detail pages keep whole rows (a deferred column read per comic would be one query
# each). tests/test_v0_36_speed.py fails when a list endpoint reads a column left out here.
SUMMARY_COLS = (
    Comic.id, Comic.library_id, Comic.series_id, Comic.series_name, Comic.title, Comic.number, Comic.number_kind,
    Comic.number_value, Comic.number_last, Comic.volume, Comic.year, Comic.month, Comic.format, Comic.page_count,
    Comic.publisher_name,
    Comic.cover_page, Comic.file_mtime, Comic.added_at, Comic.meta_status, Comic.collected_status,
    Comic.reading_direction, Comic.language, Comic.file_name, Comic.file_ext, Comic.file_size, Comic.error,
    Comic.special, Comic.creators_json, Comic.cv_volume_id, Comic.missing, Comic.trashed, Comic.book_id,
    Comic.read_reason, Comic.read_stamp, Comic.damaged_pages, Comic.cover_source,  # 0.56: cover_source is part of the cover address
    Comic.text_chars,  # an e-book's estimated pages (services/book_pages.py)
    Comic.collected_json,  # 1.3: a collected edition's card names the issues it reprints (coverage.reprints)
    Comic.edition_line,  # the edition line of a comic filed in its run under the run's name (its card shows it)
    Comic.locked_fields_json,  # a locked volume year is part of an issue's numbering (api.common.run_of)
    Comic.original_name,  # whether a collected edition is a fan's is read from it too (services/fan_made.py)
)
# the big text columns no page of a series shows
DETAIL_DEFER = (Comic.pages_json, Comic.collected_raw, Comic.content_extras_json)


def list_load(*extra) -> tuple:
    """Loader options for a list of comics: ``SUMMARY_COLS`` (+ ``extra`` columns) and no tags up front (loaded
    on access, one query per comic: a list that shows tags must load them itself)."""
    return (load_only(*SUMMARY_COLS, *extra), lazyload(Comic.tags))


def series_page_load() -> tuple:
    """Loader options for the comics of one series page: whole rows without ``DETAIL_DEFER`` (tags stay: the
    page's front line reads them)."""
    return tuple(defer(c) for c in DETAIL_DEFER)


class ComicHash(Base):
    """A hash a comic's file had at some point: the file as it entered the library (``import``), before the app
    rewrote it (``before_write``: ComicInfo.xml, ``converted``: CBR/CB7 -> CBZ), a version that was replaced
    (``replaced``), the new file of a replace (``replace``), a version changed outside the app (``changed``), or
    a current hash taken over by the upgrade backfill (``backfill``). A Dump file matching any of them is the
    same comic, even though the library copy's bytes changed since. Rows go with the comic (ON DELETE CASCADE).
    """

    __tablename__ = "comic_hashes"
    __table_args__ = (UniqueConstraint("comic_id", "kind", "hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    # sha256: the whole file | pages: Comic.content_hash of that version
    kind: Mapped[str] = mapped_column(String(8))
    hash: Mapped[str] = mapped_column(String(64), index=True)
    origin: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentsText(Base):
    """The page texts the collected-issues reader saw in a comic (services/contents_text.py), so that a better reader
    goes over them again without opening the file. Rows go with the comic (ON DELETE CASCADE)."""

    __tablename__ = "contents_texts"

    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True)
    reader: Mapped[int] = mapped_column(Integer, index=True)  # collected_text.VERSION of the last reading
    whole: Mapped[bool] = mapped_column(Boolean, default=True)  # False: only the passage an older version kept
    data: Mapped[bytes | None] = mapped_column(LargeBinary)  # zlib of a JSON list, one text per page or part
    read_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OwnPlace(Base):
    """Where the user's own notes and files of one entity are (services/own_files.py): kind
    "video" (a course), "series" or "comic" (an item) + its id -> the folder (the own folder, ``.../My notes`` or
    ``.../Moje`` by the install language, or a level of it). A remembered place only: the files are the truth (a
    lost database finds them at the computed place)."""

    __tablename__ = "own_places"
    __table_args__ = (UniqueConstraint("kind", "entity_id", name="uq_own_place"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    entity_id: Mapped[int] = mapped_column(Integer)
    path: Mapped[str] = mapped_column(String(1024))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 0.90: folders of other entities' notes re-homed here (a series merge meeting a series that has notes too):
    # joined into this place by the next ``settle`` (a JSON list of paths; None = nothing waits)
    pending_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # an orphan's entity as it was: {"name", "path": its file or folder (a series: its first file)}
    gone_json: Mapped[str | None] = mapped_column(Text)


class VariantCover(Base):
    """0.29: a variant cover (an image file) of a series, optionally of one of its comics (services/variants.py).
    The file lives in the series folder's "Variant covers" subfolder, is never scanned as a comic and moves with
    the series; deleting it moves it to the trash (``trashed``, a TrashItem with ``variant_id``)."""

    __tablename__ = "variant_covers"

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(Integer, index=True)  # no FK: a trashed variant outlives an empty series
    comic_id: Mapped[int | None] = mapped_column(Integer, index=True)  # the issue it is a cover of; None = series
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    file_name: Mapped[str] = mapped_column(String(512))
    label: Mapped[str | None] = mapped_column(String(200))
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    file_mtime: Mapped[float] = mapped_column(Float, default=0)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # "dump" = imported from a Dump series' Covers folder (only those are linked to a comic by
    # their file name later, dump_extras.link_covers); None = added by hand
    origin: Mapped[str | None] = mapped_column(String(16))


class ReadProgress(Base):
    __tablename__ = "read_progress"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True, index=True)
    page: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    # e-books: where inside the chapter (`page` = spine index) the reader was — an EPUB CFI
    location: Mapped[str | None] = mapped_column(Text)
    # e-books: how far through the whole book (0..1); the common ground with e-paper readers (KOSync)
    percentage: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    # queued | running | done | failed | interrupted (app restarted while it ran)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)
    # {"failed": [{"id": ..., "error": ...}], ...} — items to retry selectively
    result_json: Mapped[str | None] = mapped_column(Text)
    retry_of: Mapped[int | None] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # 0.43: main-lane tier (jobs.tier_for): 1 file changes, 2 the user's own requests, 3 background work
    priority: Mapped[int | None] = mapped_column(Integer, default=3)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class DuplicateGroup(Base):
    __tablename__ = "duplicate_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    # identical | same_pages | same_issue | similar_cover | other_series | book_isbn | book_title | book_edition
    reason: Mapped[str] = mapped_column(String(16))
    # pending | resolved | ignored
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    signature: Mapped[str] = mapped_column(String(512), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    members: Mapped[list["DuplicateMember"]] = relationship(
        back_populates="group", cascade="all, delete-orphan", lazy="selectin"
    )


class DuplicateMember(Base):
    __tablename__ = "duplicate_members"

    group_id: Mapped[int] = mapped_column(ForeignKey("duplicate_groups.id", ondelete="CASCADE"), primary_key=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True)

    group: Mapped[DuplicateGroup] = relationship(back_populates="members")
    comic: Mapped[Comic] = relationship(lazy="joined")


class OrganizeItem(Base):
    """A proposed move of a file from Dump into Comics/Manga."""

    __tablename__ = "organize_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), unique=True)
    # target library (never the dump); None = not decided yet
    library_id: Mapped[int | None] = mapped_column(ForeignKey("libraries.id", ondelete="SET NULL"))
    publisher: Mapped[str] = mapped_column(String(255), default="")
    series: Mapped[str] = mapped_column(String(255), default="")
    number: Mapped[str | None] = mapped_column(String(32))
    year: Mapped[int | None] = mapped_column(Integer)
    format: Mapped[str] = mapped_column(String(16), default="unknown")
    dest_path: Mapped[str] = mapped_column(String(1024), default="")
    title: Mapped[str | None] = mapped_column(String(512))
    # fields the user changed in the proposal — re-analysis keeps them
    edited_json: Mapped[str] = mapped_column(Text, default="[]")
    # proposed | queued | applied | error | trashed (indexed: the Dump's sibling lookups filter by it)
    status: Mapped[str] = mapped_column(String(16), default="proposed", index=True)
    # 0.32: series_key of the proposed series (organizer._key_of), kept by a flush hook (organizer): the Dump finds a
    # file's siblings in SQL instead of reading every proposal (dozens of proposals a minute in a large Dump)
    series_key: Mapped[str | None] = mapped_column(String(255), index=True)
    # 0.44: the start year of the series run this file belongs to, set by the user (Dump frame "Start year") or an
    # AI run split he applied; None = automatic (``_pick_run``). A boundary: frames and series never mix years
    run_year: Mapped[int | None] = mapped_column(Integer)
    # 0.66: an applied AI split's information about the run of collected editions this file belongs to (the series'
    # ``run_info_json`` on accept): when its issues came out, the AI's run name and what it collects
    run_info_json: Mapped[str | None] = mapped_column(Text)
    # the run matcher's answer for this file (services/run_match.py): {"decision": {action, series_id, run,
    # strength, reasons, candidates}, "choice": {"series_id"} | {"run"}}; the choice is the user's pick among the
    # candidates of an uncertain answer
    match_json: Mapped[str | None] = mapped_column(Text)
    # 0.55 (a book taken out of the Dump can get its type right there, before the accept):
    # the book's type from the user's list (services/book_types.py) picked in the Dump ("book_type" in
    # ``edited_json``: the user's, locked on accept) or proposed by the frame AI (marker "book_type_ai"); no proposal
    # pass ever sets it. None = no pick (the AI may classify the book later)
    book_type: Mapped[str | None] = mapped_column(String(64))
    # 0.56: the book's author(s) typed in the Dump ("author" in ``edited_json``; several separated by ";"), set as
    # the user's on accept into Books. None = the file's own authors
    author: Mapped[str | None] = mapped_column(String(512))
    # when the job dump_book_types last
    # asked the AI about this file's book type (services/dump_book_types.py): a run skips files asked since it started
    book_type_asked_at: Mapped[datetime | None] = mapped_column(DateTime)
    # images waiting in the "Covers" folder of this file's Dump series folder (services/dump_extras.py):
    # they become the series' variant covers on accept. None = no such folder (or not a comic/manga file)
    covers: Mapped[int | None] = mapped_column(Integer)
    # 0.79: a book's universe typed in the Dump ("universe" in ``edited_json``: the user's; else followed from
    # the frame), written to the book series on accept (services/book_universes.apply_dump). None = none given
    universe: Mapped[str | None] = mapped_column(String(120))
    message: Mapped[str | None] = mapped_column(Text)
    # the user's last edit of the card (written by organizer.update_item only): the latest edit leads its series
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    comic: Mapped[Comic] = relationship(lazy="joined")


def _keep_series_keys(session, _context, _instances) -> None:
    """0.32: every proposal written carries the series key of its proposed series (``organizer.item_series_key``),
    whatever path changed it (propose, an edit, a frame edit, a sibling following a lead)."""
    from .services.organizer import item_series_key

    for obj in [*session.new, *session.dirty]:
        if isinstance(obj, OrganizeItem):
            key = item_series_key(session, obj)
            if obj.series_key != key:
                obj.series_key = key


event.listen(Session, "before_flush", _keep_series_keys)


def _series_own_id(_mapper, connection, series) -> None:
    """A new series never gets the id of one that is gone (``services/series_ids.py``)."""
    from .services import series_ids

    if series.id is None:
        series.id = series_ids.next_id(connection)
    else:
        series_ids.given(connection, series.id)


event.listen(Series, "before_insert", _series_own_id)


def _let_go(session, _context, _instances) -> None:
    """Rows being deleted (or the library whose rows the database deletes with it) let go of what is kept under their
    ids elsewhere (services/left_behind.py): ids come back, a new row must not find the old one's notes and files."""
    if session.deleted:
        gone = [o for o in session.deleted if isinstance(o, (Comic, Series, VideoCourse, Article, WatchVideo, Audiobook,
                                                             Podcast, Library))]
        if gone:
            from .services.left_behind import let_go

            let_go(session, gone)


def _own_series_moved(target, value, oldvalue, _initiator):
    """0.90: where comics leave a series to (services/own_files.py ``rehome_empty_series``: an emptied series' notes
    follow its comics)."""
    if isinstance(oldvalue, int) and value != oldvalue:
        from sqlalchemy.orm import object_session

        from .services.own_files import note_series_change

        note_series_change(object_session(target), oldvalue, value)
    return value


event.listen(Session, "before_flush", _let_go)


class DumpAction(Base):
    """A user's Dump edit or trash waiting for the Dump to be free (services/dump_actions.py): applied in id
    order by the request itself when it gets DUMP_LOCK quickly, else by the ``dump_actions`` job."""

    __tablename__ = "dump_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # edit | trash
    comic_id: Mapped[int] = mapped_column(Integer, index=True)
    item_id: Mapped[int | None] = mapped_column(Integer)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CvCache(Base):
    __tablename__ = "cv_cache"

    key: Mapped[str] = mapped_column(String(1024), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class IsbnCache(Base):
    """0.56: answers of the online book catalogues by ISBN (services/isbn_lookup.py), one row per source and ISBN
    (``key`` = "<source>:<isbn13>"): the normalised record, or ``{"none": true}`` when the catalogue does not know the
    ISBN. Errors are never stored. Kept apart from ``cv_cache`` (a row there regroups the whole Dump)."""

    __tablename__ = "isbn_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TrashItem(Base):
    """A file the user removed. It waits in the trash folder until it expires
    (setting ``trash_retention_days``) or the trash is emptied — then it is deleted
    for good. Restoring moves it back and re-imports it."""

    __tablename__ = "trash_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    # the comic row kept for restore (None for files replaced by a newer version, or legacy items)
    comic_id: Mapped[int | None] = mapped_column(ForeignKey("comics.id", ondelete="SET NULL"))
    # 0.29: a variant cover (VariantCover.id) instead of a comic
    variant_id: Mapped[int | None] = mapped_column(Integer)
    # an audiobook (Audiobook.id; trash_path is its folder or its single file) instead of a comic
    audiobook_id: Mapped[int | None] = mapped_column(Integer)
    # a video course (VideoCourse.id) or one attachment of it (snapshot "attachment": true)
    video_id: Mapped[int | None] = mapped_column(Integer)
    # a podcast (Podcast.id: its folder) or one episode file of it (snapshot "episode_file": true)
    podcast_id: Mapped[int | None] = mapped_column(Integer)
    # a saved article (Article.id: its folder)
    article_id: Mapped[int | None] = mapped_column(Integer)
    # a "Watch later" video (WatchVideo.id: its folder)
    watch_id: Mapped[int | None] = mapped_column(Integer)
    original_path: Mapped[str] = mapped_column(String(1024))
    trash_path: Mapped[str] = mapped_column(String(1024))
    file_name: Mapped[str] = mapped_column(String(512))
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    library_name: Mapped[str] = mapped_column(String(128), default="")
    # manual | duplicate | dump
    reason: Mapped[str] = mapped_column(String(16), default="manual")
    # what the comic was (series, number, ...) and per-user reading progress, for restore
    snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    progress_json: Mapped[str] = mapped_column(Text, default="[]")
    trashed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    # an item of an in-place library "removed" in the app: only hidden (the file stays where it is, trash_path is
    # its own place). Restored in the database only; never deleted for good, never emptied or purged (the scan
    # would bring the file back as a new item)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


KEY_SCOPE_OPDS, KEY_SCOPE_MCP = "opds", "mcp"


class ApiKey(Base):
    """Per-device key for OPDS clients (Panels, Chunky, KOReader…): used as the
    password with HTTP Basic auth, or in the URL. Only a hash is stored. 1.7: also the keys of AI clients
    (``scope`` "mcp", sent as ``Authorization: Bearer``; api/mcp.py)."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    # only these file types in the catalog it opens (".epub" for an e-paper reader); empty = everything
    formats: Mapped[str | None] = mapped_column(String(64))
    # MD5 of the key: KOReader sync clients (CrossPoint) send the MD5 of the password, the key here (api/kosync.py)
    sync_md5: Mapped[str | None] = mapped_column(String(32), index=True)
    # 0.70: a short password the user chose instead of a generated key; accepted only from a private (LAN)
    # address (services/client_ip.py) and only with the user name (OPDS Basic auth, KOSync/CrossPoint headers)
    lan_only: Mapped[bool] = mapped_column(Boolean, default=False)
    # what the key opens: "opds" (reading apps: OPDS, KOSync / CrossPoint Sync, now reading; NULL in rows made before
    # the column = "opds") or "mcp" (an AI client, api/mcp.py). A key never opens the other one's endpoints.
    scope: Mapped[str | None] = mapped_column(String(8), default=KEY_SCOPE_OPDS)
    # an "mcp" key may change the database through the write tools (metadata, tags, lists, reading state); off:
    # read-only tools only. Chosen when the key is made, never changed later (a new key is made instead)
    allow_write: Mapped[bool] = mapped_column(Boolean, default=False)

    user: Mapped[User] = relationship()


class TagSuggestion(Base):
    """A tag the app thinks a comic should have (e.g. "Deadpool" for "Spider-Man/Deadpool").
    Waits for the user's decision; dismissed suggestions are not proposed again."""

    __tablename__ = "tag_suggestions"
    __table_args__ = (UniqueConstraint("tag_key", "comic_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tag_name: Mapped[str] = mapped_column(String(255))
    tag_key: Mapped[str] = mapped_column(String(255), index=True)
    tag_kind: Mapped[str] = mapped_column(String(16), default="tag")
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    # where the name was found: series | title
    source: Mapped[str] = mapped_column(String(16), default="series")
    # pending | accepted | dismissed
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    comic: Mapped[Comic] = relationship()


class IgnoredTag(Base):
    """A tag an admin deleted from the whole library (Tags page): automatic sources (ComicInfo.xml, sidecars,
    ComicVine, default tags from series names, tag suggestions) do not add it again. Removing the row allows
    it again; a tag added by hand is always allowed (services/tags.py)."""

    __tablename__ = "ignored_tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(255), unique=True)  # tags.tag_key(name): case-folded name
    name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Proposal(Base):
    """A value a bulk job found for a comic (writers from ComicVine, a description from ComicVine or the AI).
    Nothing reaches the comic until an admin reviews the list and applies it (services/proposals.py)."""

    __tablename__ = "proposals"

    id: Mapped[int] = mapped_column(primary_key=True)
    # the job that found it ("job-<id>"), to tell runs apart
    batch: Mapped[str | None] = mapped_column(String(32))
    # creators | description
    kind: Mapped[str] = mapped_column(String(16), index=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    # creators: {"writer": [...], "penciller": [...]}; description: {"text": "..."}
    payload_json: Mapped[str] = mapped_column(Text)
    # comicvine | ai:<provider id>
    source: Mapped[str] = mapped_column(String(64))
    # pending | applied | rejected
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)

    comic: Mapped[Comic] = relationship()


class ReadingPlan(Base):
    """A reading order for one universe, proposed by the AI from what the library holds (services/reading_plans.py):
    steps (one or more comics each, or a book the library lacks) joined by arrows, shown as a map with covers."""

    __tablename__ = "reading_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    # the universe as the series pages name it ("Marvel Universe", a manga's own title)
    universe: Mapped[str] = mapped_column(String(200), index=True)
    kind: Mapped[str] = mapped_column(String(16), default=KIND_COMIC)  # comic | manga
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str | None] = mapped_column(Text)
    # what the user asked for ("start for a newcomer", "only Spider-Man"); empty = the whole universe
    focus: Mapped[str | None] = mapped_column(String(300))
    # {"nodes": [{"key", "label", "note", "phase", "comic_ids": [...]}], "edges": [{"from", "to", "optional"}]}
    plan_json: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(64))  # ai:<provider id>
    language: Mapped[str] = mapped_column(String(8), default="en")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # last "Recalculate" (the AI drew the order again from the library as it is then; same plan id)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)
    # what that recalculation changed: {"added": n, "removed": n, "moved": n, "steps_before": n, "steps_after": n}
    last_diff_json: Mapped[str | None] = mapped_column(Text)
    # 0.50: a plan for a character ("Deadpool") or an event ("Venomverse") instead of a universe: the scope,
    # the comic ids the user chose from the candidates, and every candidate seen when it was (re)generated (the
    # plan's "N new matching comics" are the candidates of now that were not seen then)
    scope_kind: Mapped[str | None] = mapped_column(String(16))  # None / "universe" | "character" | "event"
    scope_name: Mapped[str | None] = mapped_column(String(200))
    item_ids_json: Mapped[str | None] = mapped_column(Text)
    seen_ids_json: Mapped[str | None] = mapped_column(Text)
    # an administrator's lock: no recalculation and no delete until it is taken off
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    # "published": no AI drew it: a character's comics by when their stories were first published, worked out from the
    # library whenever it is opened (services/publication_order.py). ``plan_json`` holds steps only while it is locked;
    # ``corrections_json`` what the user changed: {"out": [ids], "in": [ids], "moves": [{"id", "anchor", "side"}]}
    mode: Mapped[str | None] = mapped_column(String(16))
    corrections_json: Mapped[str | None] = mapped_column(Text)


class StoryDate(Base):
    """When the stories in a comic were first published and who wrote them, as far as the library itself does not say
    (services/story_dates.py): one row by the user, one by the AI. What the library says (a single issue's own date,
    dated issues an edition collects) is worked out when it is needed and never stored. A year of None: the AI was asked
    and did not know, or the user set the writer alone."""

    __tablename__ = "story_dates"

    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(8), primary_key=True)  # user | ai
    year: Mapped[int | None] = mapped_column(Integer)
    month: Mapped[int | None] = mapped_column(Integer)
    year_to: Mapped[int | None] = mapped_column(Integer)
    month_to: Mapped[int | None] = mapped_column(Integer)
    writer: Mapped[str | None] = mapped_column(String(255))
    # ai: what it was asked about (title, contents, ...); another one now: it may be asked again
    mark: Mapped[str | None] = mapped_column(String(40))
    provider: Mapped[str | None] = mapped_column(String(64))
    by: Mapped[str | None] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class PlanTieIns(Base):
    """0.50 (shown already in the preview): the AI + web answer naming a character's essential books or an
    event's tie-ins in reading order (job ``plan_tie_ins``), mapped to the library (services/reading_plans.py), kept
    so the plan preview shows it and the plan is drawn from it without a second web search."""

    __tablename__ = "plan_tie_ins"

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16), default=KIND_COMIC)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | ready | failed
    payload_json: Mapped[str | None] = mapped_column(Text)  # {"books": [{label, ids, missing, optional}], "web"}
    error: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[str | None] = mapped_column(String(64))
    job_id: Mapped[int | None] = mapped_column(Integer)
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KoSyncProgress(Base):
    """What a KOReader sync client (e.g. CrossPoint on an Xteink X4, KOReader) last sent for a document: kept as sent
    (its XPath goes back to the reader as it is), mirrored into ReadProgress as a percentage (api/kosync.py)."""

    __tablename__ = "kosync_progress"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    document: Mapped[str] = mapped_column(String(64), primary_key=True)
    comic_id: Mapped[int | None] = mapped_column(ForeignKey("comics.id", ondelete="SET NULL"))
    progress: Mapped[str | None] = mapped_column(Text)
    percentage: Mapped[float] = mapped_column(Float, default=0)
    device: Mapped[str | None] = mapped_column(String(100))
    device_id: Mapped[str | None] = mapped_column(String(100))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --- 0.70: CrossPoint Sync (crosspoint-sync's /api/v1 under /kosync; api/crosspoint.py) -------------------

class SyncDeviceProgress(Base):
    """One row per (user, document, device): what each reader last sent (stock KOSync keeps one per document,
    ``KoSyncProgress``, still written as the newest). ``position_json`` = CrossPoint's CompactPosition; ``seq`` = the
    server-wide change number of ``GET /api/v1/progress/changes``."""

    __tablename__ = "sync_device_progress"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    document: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    device: Mapped[str | None] = mapped_column(String(100))
    device_id: Mapped[str | None] = mapped_column(String(100))
    progress: Mapped[str | None] = mapped_column(Text)
    percentage: Mapped[float] = mapped_column(Float, default=0)
    position_json: Mapped[str | None] = mapped_column(Text)
    timestamp: Mapped[int] = mapped_column(Integer, default=0)  # unix seconds (when it was read)
    seq: Mapped[int] = mapped_column(Integer, default=0, index=True)


class SyncDocument(Base):
    """Metadata a reader sent for a document (title, authors, file name, ...) and the library book it matched."""

    __tablename__ = "sync_documents"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    document: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str | None] = mapped_column(String(512))
    authors: Mapped[str | None] = mapped_column(String(512))
    filename: Mapped[str | None] = mapped_column(String(512))
    language: Mapped[str | None] = mapped_column(String(35))
    filesize: Mapped[int | None] = mapped_column(Integer)
    comic_id: Mapped[int | None] = mapped_column(ForeignKey("comics.id", ondelete="SET NULL"))
    updated_at: Mapped[int] = mapped_column(Integer, default=0)


class SyncItem(Base):
    """A bookmark or a clipping of a document (kind "bookmark" | "clipping"), by the reader's own id; delta sync with
    tombstones (``deleted``) and server-clock ``updated_at``, ``revision`` = a server-wide change number. The item as
    sent is kept in ``data_json``; live clippings are mirrored into ``highlights`` (source "crosspoint")."""

    __tablename__ = "sync_items"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    document: Mapped[str] = mapped_column(String(64), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    data_json: Mapped[str] = mapped_column(Text, default="{}")
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[int] = mapped_column(Integer, default=0, index=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, index=True)


class SyncStats(Base):
    """A reader's reading-stats snapshot (kind "global", document ""; or "book" per document; "session" per session
    id in ``document``): snapshots replace, never accumulate; summed across devices on read."""

    __tablename__ = "sync_stats"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    document: Mapped[str] = mapped_column(String(64), primary_key=True, default="")
    device: Mapped[str | None] = mapped_column(String(100))
    data_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[int] = mapped_column(Integer, default=0)


# 0.56 ("shelves"): the reading statuses a user picks by hand (services/shelves.py). "read" is never stored here:
# it is ReadProgress.completed. "reading" here = picked by hand (a paper copy, no progress); progress makes a book
# "reading" by itself. The newer of this row and the progress decides (``shelves.effective``).
SHELF_WANT, SHELF_READING, SHELF_READ, SHELF_DROPPED = "want", "reading", "read", "dropped"
SHELF_STATUSES = (SHELF_WANT, SHELF_READING, SHELF_READ, SHELF_DROPPED)


class ReadingStatus(Base):
    __tablename__ = "reading_statuses"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True, index=True)
    status: Mapped[str] = mapped_column(String(16))  # want | reading | dropped
    set_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Shelf(Base):
    """0.56: a shelf a user made ("Na wakacje"); per user, never shared."""

    __tablename__ = "shelves"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ShelfItem(Base):
    __tablename__ = "shelf_items"

    shelf_id: Mapped[int] = mapped_column(ForeignKey("shelves.id", ondelete="CASCADE"), primary_key=True)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True, index=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SavedView(Base):
    """A library page the user saved under a name (services/saved_views.py): the layout (series or covers) and its
    filters (formats, search text, sort, reading status, language) as URL parameters. Per user, never shared; it holds
    no items, so it is no shelf: opening it runs the same query again."""

    __tablename__ = "saved_views"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    position: Mapped[int] = mapped_column(Integer, default=0)
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ReadingGoal(Base):
    """0.56: "24 books in 2027", per user and year (books = the Books libraries)."""

    __tablename__ = "reading_goals"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    books: Mapped[int] = mapped_column(Integer, default=0)


class ReadingDay(Base):
    """0.56: what a user read on one (local) day in one comic or book, from the progress they saved
    (services/reading_log.py). ReadProgress and kosync_progress keep only the last position, so this log is the only
    reading history: it starts with 0.56. ``pages`` = pages gone forward in a page-based file; ``share`` = the part of
    an e-book gone forward (0..1, from its percentage); ``hours`` = a bit per local hour in which progress was saved."""

    __tablename__ = "reading_days"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD in the server's local time (TZ)
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True, index=True)
    pages: Mapped[int] = mapped_column(Integer, default=0)
    share: Mapped[float] = mapped_column(Float, default=0)
    hours: Mapped[int] = mapped_column(Integer, default=0)


class ReadingPast(Base):
    """What is left of the reading of comics and books whose rows are gone for good (services/reading_stats.keep): the sums
    of a user's (local) day per kind of library, so the year's goal and numbers stay. Never what was read."""

    __tablename__ = "reading_past"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # as in ReadingDay
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # Library.kind
    finished: Mapped[int] = mapped_column(Integer, default=0)
    pages: Mapped[int] = mapped_column(Integer, default=0)
    estimated: Mapped[float] = mapped_column(Float, default=0)  # standard pages of e-books whose length was known
    share: Mapped[float] = mapped_column(Float, default=0)  # of e-books of unknown length
    hours: Mapped[int] = mapped_column(Integer, default=0)  # as in ReadingDay


class AiUsage(Base):
    """One AI call (services/ai_usage.py): who answered, the tokens the provider reported and what it cost at
    the price known then. Tokens are null when the response carried no usage (never estimated); the price
    used is stored with the row, so a later price change does not rewrite history."""

    __tablename__ = "ai_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)  # UTC
    provider_id: Mapped[str] = mapped_column(String(64), index=True)
    provider_kind: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(128), default="")
    # the job type (ai_fill, fill_descriptions, ...) or "manual:<action>" for a button in the UI
    job: Mapped[str | None] = mapped_column(String(48))
    comic_id: Mapped[int | None] = mapped_column(Integer)  # no foreign key: the history outlives the comic
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str | None] = mapped_column(String(200))
    input_tokens: Mapped[int | None] = mapped_column(Integer)  # all prompt tokens, cached ones included
    output_tokens: Mapped[int | None] = mapped_column(Integer)  # reasoning tokens included (billed as output)
    cached_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    cost: Mapped[float | None] = mapped_column(Float)  # null: no price set for the provider, or no token counts
    currency: Mapped[str | None] = mapped_column(String(8))
    price_json: Mapped[str | None] = mapped_column(Text)  # the price per 1M tokens used for ``cost``
    web_searches: Mapped[int | None] = mapped_column(Integer)  # 0.43: web searches the provider ran for the call



class AiFrameSuggestion(Base):
    """0.37: the AI's proposal for a whole Dump frame (one call per frame, services/ai_frames.py): frame-level
    series and publisher, per-file number, year, format. Kept until the frame changes (``fingerprint`` of the
    members' proposals) or the user decides; nothing reaches a Dump proposal until the user accepts it."""

    __tablename__ = "ai_frame_suggestions"

    id: Mapped[int] = mapped_column(primary_key=True)
    frame_key: Mapped[str] = mapped_column(String(1024), index=True)  # organizer.dump_group_keys value
    item_ids_json: Mapped[str] = mapped_column(Text)  # the OrganizeItem ids of the frame, sorted
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    # pending (the job runs) | ready | failed | accepted | rejected
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    payload_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[str | None] = mapped_column(String(64))  # "ai:<provider id>"
    job_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class RunCheck(Base):
    """0.50 (confirm such an AI answer before it becomes a series): the AI + web answer to "are
    these collected editions one series run, and if not, which runs?" for a Dump frame (``kind`` "frame") or a
    library series (``kind`` "series"), kept with a ``fingerprint`` of what was asked (services/run_check.py). A
    proposal only: nothing changes until the user splits."""

    __tablename__ = "run_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), index=True)  # frame | series
    series_id: Mapped[int | None] = mapped_column(Integer, index=True)
    frame_key: Mapped[str | None] = mapped_column(String(1024))
    item_ids_json: Mapped[str | None] = mapped_column(Text)  # frame: the OrganizeItem ids, sorted
    comic_ids_json: Mapped[str | None] = mapped_column(Text)  # the comic ids asked about, sorted
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending | ready | failed
    verdict: Mapped[str | None] = mapped_column(String(16))  # one | several | unsure
    payload_json: Mapped[str | None] = mapped_column(Text)  # {"runs", "web", "notes", "reason"}
    suggestion_id: Mapped[int | None] = mapped_column(Integer)  # frame split: the AiFrameSuggestion carrying it
    decided: Mapped[str | None] = mapped_column(String(16))  # split | dismissed (series)
    by: Mapped[str | None] = mapped_column(String(64))  # the user who asked (None: the background job)
    source: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiFailure(Base):
    """A question of an automatic AI job that got no usable answer: refused, or nothing in it could be used
    (services/ai_failures.py). ``until``: the job leaves the item alone until then."""

    __tablename__ = "ai_failures"

    job: Mapped[str] = mapped_column(String(32), primary_key=True)
    item: Mapped[str] = mapped_column(String(64), primary_key=True)  # a row id or a frame's fingerprint
    times: Mapped[int] = mapped_column(Integer, default=0)
    mark: Mapped[str] = mapped_column(String(32), default="")  # the item's data and the providers then
    error: Mapped[str | None] = mapped_column(String(300))
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    until: Mapped[datetime | None] = mapped_column(DateTime)


class DumpPublisherAnswer(Base):
    """0.43: who publishes a Dump frame that had no publisher (services/dump_publishers.py), per target library,
    series key, language and run. Found by a free source (a library series of the same key, the ComicVine cache) or
    asked of the AI in the background (job ``dump_publishers``). ``publisher`` None: the AI was not sure; the
    frame is not asked again until its series (the key) changes. New files of the frame take the answer when
    they are proposed (organizer.propose); the user's own publisher always wins."""

    __tablename__ = "dump_publisher_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)  # dump_publishers.fingerprint
    library_id: Mapped[int | None] = mapped_column(Integer)
    series_key: Mapped[str] = mapped_column(String(255), default="")
    language: Mapped[str] = mapped_column(String(16), default="")
    run_year: Mapped[int | None] = mapped_column(Integer)  # the run's start year; None: one numbering, or not known
    series: Mapped[str | None] = mapped_column(String(255))  # the name asked about (for reading the table)
    publisher: Mapped[str | None] = mapped_column(String(255))
    source: Mapped[str] = mapped_column(String(64))  # "ai:<provider id>" | "library" | "comicvine"
    # 0.43: the pages a web search cited for the answer ([{url, title}]); null: no web search
    sources_json: Mapped[str | None] = mapped_column(Text)
    # 0.45: a null answer given without a web search: "no_web" (no provider could search), "budget" (today's
    # searches used up); such a frame is asked once more when a search is possible. None: final
    unsure_reason: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TagMergeProposal(Base):
    """0.37: near-duplicate tags the AI grouped ("Spider-Man", "Spiderman"): merge ``members`` into ``target``.
    Waits for the user (Admin -> Updates); only "Merge" changes comics (services/tag_merge.py)."""

    __tablename__ = "tag_merge_proposals"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch: Mapped[str | None] = mapped_column(String(32))  # "job-<id>"
    # the one kind of tags it is about (``Tag.kind``); the default also in the database: 1.15 writes no kind
    kind: Mapped[str] = mapped_column(String(16), default="tag", server_default="tag")
    target: Mapped[str] = mapped_column(String(255))
    members_json: Mapped[str] = mapped_column(Text)  # tag names of that kind merged into the target
    notes: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[str | None] = mapped_column(String(64))
    # pending | applied | rejected | undone | withdrawn (mixed kinds: tag_merge.sort_proposals)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class TagMerge(Base):
    """0.37: one merge of tags as it was done, so it can be undone: which comics had which member tag
    (``TagMergeEntry``), whether they had the target already, the names put on the alias list."""

    __tablename__ = "tag_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_id: Mapped[int | None] = mapped_column(Integer)
    target: Mapped[str] = mapped_column(String(255))
    target_kind: Mapped[str] = mapped_column(String(16))
    target_created: Mapped[bool] = mapped_column(Boolean, default=False)  # the target tag row came with the merge
    members_json: Mapped[str] = mapped_column(Text)
    aliases_json: Mapped[str] = mapped_column(Text, default="[]")  # alias keys this merge added
    comics: Mapped[int] = mapped_column(Integer, default=0)
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class TagMergeEntry(Base):
    """A member tag one comic had before a merge (``TagMerge``); ``had_target``: the comic carried the target
    already, so an undo leaves the target on it."""

    __tablename__ = "tag_merge_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    merge_id: Mapped[int] = mapped_column(ForeignKey("tag_merges.id", ondelete="CASCADE"), index=True)
    comic_id: Mapped[int] = mapped_column(Integer, index=True)  # no foreign key: a comic deleted since is skipped
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))
    cv_id: Mapped[int | None] = mapped_column(Integer)
    had_target: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str | None] = mapped_column(String(8))  # the member link's source (services/tag_links.py)

class TagCleanupRun(Base):
    """1.3: one "Tidy tags" run (services/universe_cleanup.py) as it was done, so it can be undone: its options and
    counts, the tag merges it made (``merge_ids_json``: ``TagMerge`` rows, undone with it) and each other change
    (``TagCleanupChange``)."""

    __tablename__ = "tag_cleanup_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    by: Mapped[str | None] = mapped_column(String(64))
    options_json: Mapped[str] = mapped_column(Text, default="{}")
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    merge_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class TagCleanupChange(Base):
    """One change of a ``TagCleanupRun`` besides its merges: a tag ``removed`` from or ``added`` to a comic (a move
    to the genres is both), or a tag suggestion ``dismissed`` (``suggestion_id``)."""

    __tablename__ = "tag_cleanup_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("tag_cleanup_runs.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(16))  # removed | added | dismissed
    comic_id: Mapped[int | None] = mapped_column(Integer)  # no foreign key: a comic deleted since is skipped
    kind: Mapped[str | None] = mapped_column(String(16))
    name: Mapped[str | None] = mapped_column(String(255))
    cv_id: Mapped[int | None] = mapped_column(Integer)
    suggestion_id: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str | None] = mapped_column(String(8))  # a removed tag link's source (services/tag_links.py)


class SeriesMerge(Base):
    """0.42: one "Merge series" as it was done, so it can be undone once: the source series as it was (``source_json``,
    recreated under its old id and key), the comics moved with their old series names (``comics_json``: [[id, name]]),
    the variant covers moved, and whether the target was pinned before."""

    __tablename__ = "series_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(Integer, index=True)
    source_id: Mapped[int] = mapped_column(Integer)
    target_id: Mapped[int] = mapped_column(Integer, index=True)
    source_json: Mapped[str] = mapped_column(Text)
    comics_json: Mapped[str] = mapped_column(Text, default="[]")
    variants_json: Mapped[str] = mapped_column(Text, default="[]")
    target_was_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    comics: Mapped[int] = mapped_column(Integer, default=0)
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class SeriesFix(Base):
    """One accepted group of the series consistency report (services/series_report.py), so it can be undone: the
    comics moved with the series, series name and line name each had (``comics_json``: [[id, series id, name,
    line]]), the source series as they were (``series_json``: {id: fields}, recreated when the move emptied them),
    the target and the series the accept created."""

    __tablename__ = "series_fixes"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(Integer, index=True)
    action: Mapped[str] = mapped_column(String(12))  # merge | move | new | back
    summary: Mapped[str] = mapped_column(String(512), default="")
    target_id: Mapped[int | None] = mapped_column(Integer)
    created_series_id: Mapped[int | None] = mapped_column(Integer)
    comics_json: Mapped[str] = mapped_column(Text, default="[]")
    series_json: Mapped[str] = mapped_column(Text, default="{}")
    comics: Mapped[int] = mapped_column(Integer, default=0)
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class SeriesRename(Base):
    """0.67 ("Omnibus" is no part of a series name): one "X Omnibus" -> "X" rename clicked in Tidy series
    names, so it can be undone once: the old name and key, the new key (the series is found under "X" afterwards) and
    the comics whose series name changed with it (``comics_json``: [[id, old name]])."""

    __tablename__ = "series_renames"

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(Integer, index=True)
    library_id: Mapped[int] = mapped_column(Integer)
    old_name: Mapped[str] = mapped_column(String(255))
    old_key: Mapped[str] = mapped_column(String(255))
    new_name: Mapped[str] = mapped_column(String(255))
    new_key: Mapped[str] = mapped_column(String(255))
    comics_json: Mapped[str] = mapped_column(Text, default="[]")
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class BookRename(Base):
    """One book (e.g. a shop-slug or ". eBook. Pdf" name) renamed by services/book_titles.py (the
    one-time pass, the AI's answer or the user's click in Admin -> Tools -> Book names), so it can be undone once: the
    book's old title, series name and edition, its series' old name and key (a series renamed in place) or None (the
    book moved to another series), and the other formats that followed (``others_json``: [[id, old title, old edition]],
    and, where its series followed too, its old series name, number, number value and number kind)."""

    __tablename__ = "book_renames"

    id: Mapped[int] = mapped_column(primary_key=True)
    comic_id: Mapped[int] = mapped_column(Integer, index=True)
    series_id: Mapped[int | None] = mapped_column(Integer)
    old_title: Mapped[str | None] = mapped_column(String(512))
    old_series_name: Mapped[str | None] = mapped_column(String(512))
    old_edition: Mapped[str | None] = mapped_column(String(64))
    old_series_row_name: Mapped[str | None] = mapped_column(String(255))
    old_series_key: Mapped[str | None] = mapped_column(String(255))
    new_title: Mapped[str | None] = mapped_column(String(512))
    new_series_name: Mapped[str | None] = mapped_column(String(512))
    new_series_key: Mapped[str | None] = mapped_column(String(255))
    old_locks_json: Mapped[str | None] = mapped_column(Text)
    # the number the rename replaced (a cycle's volume number), and what the series the book left
    # alone was (``series_row.whole``; older versions: some of its fields) and gave the one it went to
    # (``series_row.GIVEN``), so an undo gives them back
    old_number: Mapped[str | None] = mapped_column(String(32))
    old_number_value: Mapped[float | None] = mapped_column(Float)
    old_number_kind: Mapped[str | None] = mapped_column(String(16))
    old_series_json: Mapped[str | None] = mapped_column(Text)
    others_json: Mapped[str] = mapped_column(Text, default="[]")
    source: Mapped[str | None] = mapped_column(String(32))
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class PublisherFix(Base):
    """One change of book publisher names ("EXAMPLE PRESS S.A., ul. ... = Example Press") made by
    services/publisher_names.py (the pass's same-name group, a merge or a locked name the user approved), so it can be
    undone: ``changes_json`` = {"comics": [[id, old name]], "items": [[id, old name]], "series": [[id, old publisher
    name]], "aliases": {key: old value or null}}; ``name`` = the name written (None: only contact data, emptied)."""

    __tablename__ = "publisher_fixes"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(255), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # same | prefix | suffix | similar | locked
    name: Mapped[str | None] = mapped_column(String(255))
    changes_json: Mapped[str] = mapped_column(Text, default="{}")
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class CorrectionRun(Base):
    """One "Apply" of the corrections review (services/corrections.py): the applied rows are its ``Correction``s, so the
    whole run can be undone. ``notes_json``: what was not written or not put back, and why ([{"label", "reason",
    "undo"}])."""

    __tablename__ = "correction_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    by: Mapped[str | None] = mapped_column(String(64))
    notes_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Correction(Base):
    """One proposed, refused or applied correction of stored values (services/corrections.py). ``old_json`` /
    ``new_json``: the fields with their values, keys sorted (compared as text). No foreign key to the corrected row: a
    row deleted since is left out. Ids are never reused (a page applies "every ticked one up to this id")."""

    __tablename__ = "corrections"
    __table_args__ = (Index("ix_corrections_status_kind", "status", "kind"), {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str] = mapped_column(String(16))  # comic | series | audiobook | course
    entity_id: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(512), default="")
    old_json: Mapped[str] = mapped_column(Text)
    new_json: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    sure: Mapped[bool] = mapped_column(Boolean, default=True)  # ticked when the list opens
    locked_json: Mapped[str] = mapped_column(Text, default="[]")  # its fields the user had locked when it was listed
    status: Mapped[str] = mapped_column(String(8), default="open")  # open | left | applied | undone
    # "Leave it", or undone: the same new value is not offered again until the user asks for it
    refused: Mapped[bool] = mapped_column(Boolean, default=False)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("correction_runs.id", ondelete="CASCADE"), index=True)
    undo_json: Mapped[str | None] = mapped_column(Text)  # what the undo needs besides the old values
    by: Mapped[str | None] = mapped_column(String(64))  # who applied or refused it
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class FileRename(Base):
    """One book file renamed (file names on disk follow the cleaned names) by Tidy up folders
    (services/book_file_names.py), so it can be undone: the name before and after. ``book_id`` = the book's own row
    (the files of one book renamed in one ``batch`` are undone together). An undo puts the old name back and locks the
    file name (locked field ``file_name``: tidy never renames that file again)."""

    __tablename__ = "file_renames"

    id: Mapped[int] = mapped_column(primary_key=True)
    comic_id: Mapped[int] = mapped_column(Integer, index=True)
    book_id: Mapped[int] = mapped_column(Integer, index=True)
    old_name: Mapped[str] = mapped_column(String(512))
    new_name: Mapped[str] = mapped_column(String(512))
    batch: Mapped[str] = mapped_column(String(32), default="")
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


# --- 0.56 (books part 1): authors as entities (services/book_authors.py) ------------------------------------
# A person is one ``Author`` row; every spelling of the name seen on a book is an ``AuthorAlias`` by its
# ``authors.author_key`` (one key -> one author). ``BookAuthor`` links a book's own row (Books library) to its
# authors, made from ``Comic.creators_json`` through the aliases. The table is shared-capable (comics could link
# to it later); in 0.56 only books link.

class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))  # the display name (the canonical spelling)
    # the user set the display name (rename / "use this spelling"): never changed automatically
    name_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    bio: Mapped[str | None] = mapped_column(Text)
    # "owner", "ai:<provider id>", "none" (the AI did not know the person: not asked again in the background)
    bio_source: Mapped[str | None] = mapped_column(String(32))
    bio_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuthorAlias(Base):
    __tablename__ = "author_aliases"

    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(255), unique=True)  # authors.author_key of the spelling
    spelling: Mapped[str] = mapped_column(String(255))  # as first seen ("Sapkowski, Andrzej")
    # "auto" (same key, or the one unambiguous initials match), "merge" (a user's merge), "owner" (separated by a user)
    source: Mapped[str] = mapped_column(String(8), default="auto")


class BookAuthor(Base):
    __tablename__ = "book_authors"

    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), primary_key=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id", ondelete="CASCADE"), primary_key=True,
                                           index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    spelling: Mapped[str] = mapped_column(String(255), default="")  # the name as the book writes it


class AuthorMerge(Base):
    """One user merge of an author into another (the "Authors to merge" list): enough to undo it."""

    __tablename__ = "author_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(Integer, index=True)
    source_id: Mapped[int] = mapped_column(Integer)
    # the source as it was: {name, name_locked, bio, bio_source, aliases: [{key, spelling, source}]}; "bio_given": the
    # target had no biography and got this one, "target_bio_source": what it had instead
    source_json: Mapped[str] = mapped_column(Text)
    by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class AuthorPair(Base):
    """The user's "Different people" for two spellings (alias keys, sorted): never linked or proposed together."""

    __tablename__ = "author_pairs"

    key_a: Mapped[str] = mapped_column(String(255), primary_key=True)
    key_b: Mapped[str] = mapped_column(String(255), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


def _authors_dirty(target, value, old, _initiator):
    """0.56: a change that can change a book's author links marks the row (``book_authors.sync`` relinks it). Only
    book rows (format "book", or one becoming or leaving it): comics never link, so their writes stay as they were."""
    from sqlalchemy.orm.base import NO_VALUE

    if value == old and old is not NO_VALUE:
        return
    if target.format == "book" or value == "book" or old == "book":
        target.authors_dirty = True


for _attr in (Comic.creators_json, Comic.library_id, Comic.book_id, Comic.file_role, Comic.missing, Comic.trashed,
              Comic.format):
    event.listen(_attr, "set", _authors_dirty)


def _new_number(target, value, _old, _initiator):
    """Another number (typed, matched, filled) takes the file's range away: "Ch. 1-10" set to 5 is chapter 5."""
    if target.number_last is not None and target.number not in (None, value):
        target.number_last = None


event.listen(Comic.number, "set", _new_number)


def _guess_replaced(field: str):
    def replaced(target, value, old, _initiator):
        """Whoever writes another title or other authors knew more than the guess of the file name: the mark goes (the
        scan sets it after its own values)."""
        if target.unsure_fields_json and value != old:
            from .services.library import settle

            settle(target, field)
    return replaced


for _attr, _field in ((Comic.title, "title"), (Comic.creators_json, "creators")):
    event.listen(_attr, "set", _guess_replaced(_field))


class ReaderPrefs(Base):
    """0.56 (send to reader): a user's own e-reader delivery settings. ``kindle_email`` = their Send to Kindle
    address (services/send_reader.py); never put into job params, job messages or the log."""

    __tablename__ = "reader_prefs"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kindle_email: Mapped[str | None] = mapped_column(String(254))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class NoticeDismissal(Base):
    """A notice of the admins' page top (reader cache disk, thumbnails disk, updates, AI sign-in) a user hid:
    ``signature_json`` is what the notice said then; it shows again when it says something new
    (services/notices.py). One row per user and notice, on the server so it holds on every device."""

    __tablename__ = "notice_dismissals"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    notice: Mapped[str] = mapped_column(String(32), primary_key=True)
    signature_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class BookVersionChoice(Base):
    """0.59: the quality version of a book's format a user chose to read ("Read this version"): the reader opens it
    for that user next time (services/book_versions.read_target). One row per user, book and format family."""

    __tablename__ = "book_version_choices"
    __table_args__ = (UniqueConstraint("user_id", "book_id", "family"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    family: Mapped[str] = mapped_column(String(16))
    comic_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Highlight(Base):
    """0.56: a highlight or note a user imported from KOReader or a Kindle (services/highlights.py). Belongs to the
    user; ``comic_id`` = the book's own row (a format file's highlight goes to its book), NULL while no library book
    matches (kept with the book's title/author as the file named it, matched again on the next import).
    ``fingerprint`` (per user) makes a re-import update instead of adding: the book + the folded text."""

    __tablename__ = "highlights"
    __table_args__ = (UniqueConstraint("user_id", "fingerprint"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    comic_id: Mapped[int | None] = mapped_column(ForeignKey("comics.id", ondelete="SET NULL"), index=True)
    book_title: Mapped[str] = mapped_column(String(512), default="")
    book_author: Mapped[str | None] = mapped_column(String(512))
    text: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str | None] = mapped_column(Text)
    chapter: Mapped[str | None] = mapped_column(String(512))
    page: Mapped[str | None] = mapped_column(String(32))
    location: Mapped[str | None] = mapped_column(String(64))  # Kindle "1234-1240"; KOReader's xpointer is kept apart
    position: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime | None] = mapped_column(DateTime)  # when it was highlighted (UTC), if the file says
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    source: Mapped[str] = mapped_column(String(16))  # koreader | kindle
    fingerprint: Mapped[str] = mapped_column(String(40))


def tidy_name(value):
    """0.50: a series name without leading or trailing spaces and without runs of spaces ("Venom  War"
    -> "Venom War"). ``series_key`` ignores spaces already, so this only changes how the name is shown; None and
    non-text values pass through."""
    if not isinstance(value, str):
        return value
    return " ".join(value.split())


def _tidy_on_set(_target, value, _old, _initiator):
    return tidy_name(value)


# 0.50: every way a series name is written (Dump frame editor, comic and bulk edits, series edit, rename,
# merge, a drop on a series, AI answers, ComicVine names, the file name parser) goes through these attributes
for _attr in (Comic.series_name, OrganizeItem.series, Series.name):
    event.listen(_attr, "set", _tidy_on_set, retval=True)


# 0.34: the session events that tell the Dump grouping cache what changed (services/dump_cache.py)
from .services import dump_cache as _dump_cache  # noqa: E402,F401
# 0.36: the same for the Home page cache (services/home_cache.py)
from .services import home_cache as _home_cache  # noqa: E402,F401


class Audiobook(Base):
    """One audiobook of an audiobook library or of the Dump's "Audiobooks" folder: a folder of
    tracks (``is_folder``; MP3/M4A/M4B/OGG/Opus/FLAC, natural order or an M3U inside) or one file (an M4B with its
    chapters, an MP3). Kept apart from ``comics`` on purpose (services/audiobooks.py)."""

    __tablename__ = "audiobooks"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    is_folder: Mapped[bool] = mapped_column(Boolean, default=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    author: Mapped[str | None] = mapped_column(String(512))
    narrator: Mapped[str | None] = mapped_column(String(512))
    year: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    # fields the user typed (title, author, narrator, year, description, series, series_index): never overwritten by a
    # rescan or a proposal
    locked_fields_json: Mapped[str] = mapped_column(Text, default="[]")
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    track_count: Mapped[int] = mapped_column(Integer, default=0)
    total_size: Mapped[int] = mapped_column(Integer, default=0)
    # what the files were at the last read (names, sizes, dates): a rescan reads nothing while it matches
    stamp: Mapped[str] = mapped_column(String(64), default="")
    # [{"title", "start" (seconds from the start of the book), "track" (index), "offset" (seconds in the track)}]
    chapters_json: Mapped[str] = mapped_column(Text, default="[]")
    cover_source: Mapped[str] = mapped_column(String(16), default="placeholder")  # folder | embedded | placeholder
    missing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    # empty track files (a copy that never came) left out of the book, shown on its page
    skipped_json: Mapped[str] = mapped_column(Text, default="[]")
    # a cover looked for online (services/audiobook_covers.py): {"state": found|miss|no_auto|..,
    # "at", "source", "file", "sha1", "url", "rejected": [urls]}; the picture itself is a file next to the audiobook
    web_cover_json: Mapped[str | None] = mapped_column(Text)
    # a merged audiobook (services/audiobook_merge.py): its parts as the last read found them,
    # [{"dir", "title"}] in playing order; None = not merged. The folder's PARTS_FILE is the source, this is a copy
    # for lists (no disk access)
    parts_json: Mapped[str | None] = mapped_column(Text)
    # the series ("Wiedźmin") and the volume in it (1.0), proposed in the Dump from the folders
    # (services/audiobook_series.py) or typed (locked like the title); None = not in a series
    series: Mapped[str | None] = mapped_column(String(512))
    series_index: Mapped[float | None] = mapped_column(Float)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    library: Mapped[Library] = relationship()
    tracks: Mapped[list["AudioTrack"]] = relationship(order_by="AudioTrack.idx", cascade="all, delete-orphan",
                                                      passive_deletes=True)


class AudioTrack(Base):
    """One playable file of an audiobook, in playing order (``idx`` from 0); ``rel_path`` from the audiobook's folder
    (its own name for a single-file audiobook)."""

    __tablename__ = "audio_tracks"

    id: Mapped[int] = mapped_column(primary_key=True)
    audiobook_id: Mapped[int] = mapped_column(ForeignKey("audiobooks.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    rel_path: Mapped[str] = mapped_column(String(1024))
    title: Mapped[str] = mapped_column(String(512), default="")
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    size: Mapped[int] = mapped_column(Integer, default=0)
    mtime: Mapped[float] = mapped_column(Float, default=0.0)


class AudioProgress(Base):
    """Where a user is in an audiobook: track index + seconds into it. Saved by the web player (also offline: the
    browser queues it with ``at`` and the newer position wins, like ``ReadProgress``)."""

    __tablename__ = "audio_progress"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    audiobook_id: Mapped[int] = mapped_column(ForeignKey("audiobooks.id", ondelete="CASCADE"), primary_key=True)
    track: Mapped[int] = mapped_column(Integer, default=0)
    position: Mapped[float] = mapped_column(Float, default=0.0)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


class AudioLink(Base):
    """A book of a Books library and an audiobook that tell the same work (services/audiobook_links.py).
    ``status``: linked (shown on both pages) | suggested (by name or by the AI, waiting for the user) | rejected
    (the user said no or unlinked: never suggested again). ``source``: owner | name | ai."""

    __tablename__ = "audio_links"
    __table_args__ = (UniqueConstraint("book_id", "audiobook_id", name="uq_audio_link"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    audiobook_id: Mapped[int] = mapped_column(ForeignKey("audiobooks.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="suggested", index=True)
    source: Mapped[str] = mapped_column(String(16), default="name")
    confidence: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class VideoCourse(Base):
    """One training video course of a video library or of the Dump's "Videos" folder: a FOLDER
    (``is_folder``; chapters = its subfolders with videos, lessons = the videos in natural order, attachments = every
    other file) or one loose video file (a one-lesson course). Kept apart from ``comics`` (services/videos.py)."""

    __tablename__ = "video_courses"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    is_folder: Mapped[bool] = mapped_column(Boolean, default=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    author: Mapped[str | None] = mapped_column(String(512))
    description: Mapped[str | None] = mapped_column(Text)
    # fields the user typed (title, author, description, category): never overwritten by a rescan. A course with any
    # lock is always exactly one course, whatever its folders are called (services/video_anchors.py)
    locked_fields_json: Mapped[str] = mapped_column(Text, default="[]")
    # ONE category of the user's list (setting ``video_categories``, services/video_categories.py);
    # the user's choice locks "category" (the AI's proposal only fills the Edit dialog, never the row)
    category: Mapped[str | None] = mapped_column(String(64))
    # the AI's category PROPOSAL (services/video_category_ai.py): {"state", "category",
    # "confidence", "reason", "at", "source"}; never applied by the job, only by the user's accept or the Dump accept
    category_ai_json: Mapped[str | None] = mapped_column(Text)
    # how the lessons of a chapter are ordered: None = automatic (by name when the names carry lesson
    # numbers, else by file date: services/videos.order_lessons), "name" / "date" / "manual" = the user's choice (kept
    # across rescans); "manual" follows ``lesson_order_json`` (lesson rel_paths in order; new files at their chapter's end)
    lesson_order: Mapped[str | None] = mapped_column(String(16))
    lesson_order_json: Mapped[str | None] = mapped_column(Text)
    # the user's own lesson titles: {lesson rel_path: title} (locks "lesson_titles"; services/videos.rename_lesson)
    lesson_titles_json: Mapped[str | None] = mapped_column(Text)
    # the version of the reading rules this row was read with (services/videos.READ_RULES): an older one is read again
    read_rules: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # the language subtitles of this course are made in (services/video_subtitles.py; ISO 639-1,
    # None = the Whisper setting's default, which may be automatic detection); the user's choice locks "subtitle_language"
    subtitle_language: Mapped[str | None] = mapped_column(String(8))
    # subtitle streams found inside the lesson files by a subtitle job's probe (never by a scan or a
    # page view): {rel_path: {"size", "mtime", "text": [langs], "bitmap": n}} (services/video_subtitles.note_embedded)
    embedded_subs_json: Mapped[str | None] = mapped_column(Text)
    # the course cover: None = as in the settings (``video_covers``), "frame" = a frame of the first
    # lesson, "name" = the placeholder from the title (the user's choice locks "cover_mode"); a picture in the course
    # folder wins over both (services/video_thumbs.py)
    cover_mode: Mapped[str | None] = mapped_column(String(16))
    # frame thumbnails stored for this course: {"lessons": {lesson key: "ok" | "failed"}, "cover": lesson key | null}
    thumbs_json: Mapped[str | None] = mapped_column(Text)
    lesson_count: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)  # of the lessons whose length is known
    total_size: Mapped[int] = mapped_column(Integer, default=0)
    # what the files were at the last read (names, sizes, dates of lessons, subtitles, attachments, cover)
    stamp: Mapped[str] = mapped_column(String(64), default="")
    # [{"title", "folder" (relative to the course, "" = the course folder itself)}]; a lesson's ``chapter`` indexes it
    chapters_json: Mapped[str] = mapped_column(Text, default="[]")
    # [{"rel_path", "size", "mtime", "chapter" (index or null = the course's)}]
    attachments_json: Mapped[str] = mapped_column(Text, default="[]")
    cover_source: Mapped[str] = mapped_column(String(16), default="placeholder")  # folder | placeholder
    missing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    library: Mapped[Library] = relationship()
    lessons: Mapped[list["VideoLesson"]] = relationship(order_by="VideoLesson.idx", cascade="all, delete-orphan",
                                                        passive_deletes=True)


class VideoLesson(Base):
    """One video of a course, in playing order (``idx`` from 0 over the whole course); ``rel_path`` from the course
    folder (its own name for a one-file course); subtitles next to it in ``subtitles_json``
    ([{"rel_path", "lang"}])."""

    __tablename__ = "video_lessons"

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("video_courses.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    chapter: Mapped[int] = mapped_column(Integer, default=0)
    rel_path: Mapped[str] = mapped_column(String(1024))
    title: Mapped[str] = mapped_column(String(512), default="")
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)  # 0 = not known (read from MP4/WebM/AVI headers)
    size: Mapped[int] = mapped_column(Integer, default=0)
    mtime: Mapped[float] = mapped_column(Float, default=0.0)
    subtitles_json: Mapped[str] = mapped_column(Text, default="[]")


class VideoSubtitleFile(Base):
    """A subtitle file the app made with the local Whisper server (services/video_subtitles.py),
    by its path in the course (``rel_path``, like a lesson's) and the SHA-1 of what was written. Only a file that still
    has this content counts as the app's own: "overwrite existing" replaces nothing else (the user's subtitle files,
    or a generated file the user edited, are never touched). The file itself carries no mark (no ".whisper"
    in its name)."""

    __tablename__ = "video_subtitle_files"
    __table_args__ = (UniqueConstraint("course_id", "rel_path", name="uq_video_subtitle_file"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("video_courses.id", ondelete="CASCADE"), index=True)
    rel_path: Mapped[str] = mapped_column(String(1024))
    lang: Mapped[str] = mapped_column(String(8), default="")
    sha1: Mapped[str] = mapped_column(String(40))
    size: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str | None] = mapped_column(String(100))
    # "whisper" (transcribed) or "embedded" (a text subtitle stream of the video file, extracted);
    # "youtube" (the author's subtitles from YouTube) / "youtube_auto" (YouTube's automatic captions, labelled "YT auto")
    # / "youtube_translated" (YouTube's machine translation, labelled "YT translation")
    # (services/video_youtube.py)
    source: Mapped[str] = mapped_column(String(16), default="whisper")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 0.90: the file's modification time as written (ns): the course page tells the app's own files by size + this
    # (a stat), the SHA-1 is read only where overwriting depends on it; None = written by an older version
    mtime_ns: Mapped[int | None] = mapped_column(BigInteger)


class VideoYoutubeMatch(Base):
    """The YouTube video of one lesson, as the user confirmed it (services/video_youtube.py): found
    by its id in the file name ("name"), picked from a search ("search") or pasted as a link ("link"). By the lesson's
    path in the course (``rel_path``, like ``VideoSubtitleFile``), so a rescan keeps it. ``video_id`` "" = the user
    said this lesson has no YouTube video (nothing is proposed for it again until the user changes it)."""

    __tablename__ = "video_youtube_matches"
    __table_args__ = (UniqueConstraint("course_id", "rel_path", name="uq_video_youtube_match"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("video_courses.id", ondelete="CASCADE"), index=True)
    rel_path: Mapped[str] = mapped_column(String(1024))
    video_id: Mapped[str] = mapped_column(String(16), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    channel: Mapped[str] = mapped_column(String(200), default="")
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(16), default="search")
    by: Mapped[str] = mapped_column(String(64), default="")
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class VideoProgress(Base):
    """Where a user is in one lesson (by its path in the course, so a rescan that renumbers lessons keeps it):
    seconds into it, finished or not. The newest row of a course is where "Continue" starts."""

    __tablename__ = "video_progress"
    __table_args__ = (UniqueConstraint("user_id", "course_id", "rel_path", name="uq_video_progress"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("video_courses.id", ondelete="CASCADE"), index=True)
    rel_path: Mapped[str] = mapped_column(String(1024))
    position: Mapped[float] = mapped_column(Float, default=0.0)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class VideoLink(Base):
    """A book of a Books library and a video course on the same subject (services/video_links.py); statuses and
    sources as ``AudioLink``."""

    __tablename__ = "video_links"
    __table_args__ = (UniqueConstraint("book_id", "course_id", name="uq_video_link"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("video_courses.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="suggested", index=True)
    source: Mapped[str] = mapped_column(String(16), default="name")
    confidence: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class Podcast(Base):
    """One podcast of a podcast library or of the Dump's "Podcasts" folder: ONE folder, its audio and video files are
    the episodes (services/podcasts.py). An audio and a video file of the same name are one episode with both."""

    __tablename__ = "podcasts"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(1024), unique=True)  # the podcast folder (absolute)
    title: Mapped[str] = mapped_column(String(512), default="")
    author: Mapped[str | None] = mapped_column(String(512))  # the host
    description: Mapped[str | None] = mapped_column(Text)
    # fields the user typed (title, author, description): never overwritten by a rescan
    locked_fields_json: Mapped[str] = mapped_column(Text, default="[]")
    episode_count: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)  # of the episodes whose length is known
    total_size: Mapped[int] = mapped_column(Integer, default=0)
    # how the episodes were put in order by the last read: "date" | "number" | "name" | "file_date"
    order_rule: Mapped[str] = mapped_column(String(16), default="name")
    # what the files were at the last read (names, sizes, dates of the episodes and the cover picture)
    stamp: Mapped[str] = mapped_column(String(64), default="")
    cover_source: Mapped[str] = mapped_column(String(16), default="placeholder")  # folder | embedded | placeholder
    missing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    library: Mapped[Library] = relationship()
    episodes: Mapped[list["PodcastEpisode"]] = relationship(order_by="PodcastEpisode.idx",
                                                            cascade="all, delete-orphan", passive_deletes=True)


class PodcastEpisode(Base):
    """One episode, in time order (``idx`` from 0 = the oldest). ``key``: the file name without its extension (the
    episode's identity: progress and an extracted audio file follow it); its audio and/or video file by name inside
    the podcast folder (relative: nothing to rewrite when a library moves)."""

    __tablename__ = "podcast_episodes"

    id: Mapped[int] = mapped_column(primary_key=True)
    podcast_id: Mapped[int] = mapped_column(ForeignKey("podcasts.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=0)
    key: Mapped[str] = mapped_column(String(512))
    title: Mapped[str] = mapped_column(String(512), default="")
    number: Mapped[int | None] = mapped_column(Integer)  # from the name or the tags
    date: Mapped[str | None] = mapped_column(String(10))  # YYYY-MM-DD from the name or the tags
    file_date: Mapped[str | None] = mapped_column(String(10))  # the file's own date, when the name tells none
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    audio_rel: Mapped[str | None] = mapped_column(String(1024))
    audio_size: Mapped[int] = mapped_column(Integer, default=0)
    audio_mtime: Mapped[float] = mapped_column(Float, default=0.0)
    audio_duration: Mapped[float] = mapped_column(Float, default=0.0)
    video_rel: Mapped[str | None] = mapped_column(String(1024))
    video_size: Mapped[int] = mapped_column(Integer, default=0)
    video_mtime: Mapped[float] = mapped_column(Float, default=0.0)
    video_duration: Mapped[float] = mapped_column(Float, default=0.0)


class PodcastProgress(Base):
    """Where a user is in one episode (by its ``key``, so a rescan or an extracted audio file keeps it; the audio
    and the video of an episode share it): seconds into it, listened or not."""

    __tablename__ = "podcast_progress"
    __table_args__ = (UniqueConstraint("user_id", "podcast_id", "key", name="uq_podcast_progress"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    podcast_id: Mapped[int] = mapped_column(ForeignKey("podcasts.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(512))
    position: Mapped[float] = mapped_column(Float, default=0.0)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class PodcastView(Base):
    """A user's episode order for one podcast: newest first (the default, no row) or oldest first."""

    __tablename__ = "podcast_views"
    __table_args__ = (UniqueConstraint("user_id", "podcast_id", name="uq_podcast_view"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    podcast_id: Mapped[int] = mapped_column(ForeignKey("podcasts.id", ondelete="CASCADE"), index=True)
    oldest_first: Mapped[bool] = mapped_column(Boolean, default=False)


class PodcastExtract(Base):
    """An audio file the app made from an episode's video ("Extract the audio", services/podcasts.py), by names
    relative to the podcast folder. ``verified``: ffprobe found one audio stream as long as the video (within
    ``podcasts.LENGTH_TOLERANCE``); only then, and while the audio file is still the one written (size and date),
    "Delete the video, keep the audio" is offered."""

    __tablename__ = "podcast_extracts"
    __table_args__ = (UniqueConstraint("podcast_id", "audio_rel", name="uq_podcast_extract"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    podcast_id: Mapped[int] = mapped_column(ForeignKey("podcasts.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(512))
    video_rel: Mapped[str] = mapped_column(String(1024))
    video_size: Mapped[int] = mapped_column(BigInteger, default=0)
    video_duration: Mapped[float] = mapped_column(Float, default=0.0)
    audio_rel: Mapped[str] = mapped_column(String(1024))
    audio_size: Mapped[int] = mapped_column(BigInteger, default=0)
    audio_mtime_ns: Mapped[int] = mapped_column(BigInteger, default=0)
    audio_duration: Mapped[float] = mapped_column(Float, default=0.0)
    codec: Mapped[str] = mapped_column(String(32), default="")  # the video's audio codec
    copied: Mapped[bool] = mapped_column(Boolean, default=True)  # stream copied (False: encoded to AAC)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Article(Base):
    """A saved web page or a Markdown/MHTML file dropped into the Articles inbox (services/articles.py): ONE folder in the
    Articles library holding ``article.md`` (the readable text with local pictures), ``images/``, ``article.json``
    (the record the database is rebuilt from) and the original (``original.mhtml``, or the dropped file under its own
    name). Shared by every user; the read state is per user (``article_states``)."""

    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(String(1024), unique=True)  # the article folder (absolute)
    # a stable id of its own (``article.json``), also the EPUB's identifier: a rebuilt EPUB keeps its bytes
    uid: Mapped[str] = mapped_column(String(36), default="")
    title: Mapped[str] = mapped_column(String(512), default="")
    url: Mapped[str | None] = mapped_column(String(2048))
    # the address without its fragment, tracking parameters and "www.": the same page saved twice is found by it
    url_key: Mapped[str | None] = mapped_column(String(2048), index=True)
    site: Mapped[str | None] = mapped_column(String(255), index=True)  # the host, without "www."
    byline: Mapped[str | None] = mapped_column(String(512))
    excerpt: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(16))
    # when it was saved (UTC): an import's time, a dropped file's own date (front matter, MHTML Date, mtime)
    saved_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)  # when the page says it was published
    source: Mapped[str] = mapped_column(String(16), default="url")  # url | bookmarklet | file-md | file-mhtml
    original_name: Mapped[str | None] = mapped_column(String(512))  # the original's file name in the folder
    has_mhtml: Mapped[bool] = mapped_column(Boolean, default=False)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    image_count: Mapped[int] = mapped_column(Integer, default=0)
    images_skipped: Mapped[int] = mapped_column(Integer, default=0)  # pictures left out (refused, too big, not found)
    remote_images: Mapped[int] = mapped_column(Integer, default=0)  # pictures the text links by a web address
    total_size: Mapped[int] = mapped_column(BigInteger, default=0)
    # what the folder's files were at the last read (names, sizes, dates): a scan reads only a changed folder
    stamp: Mapped[str] = mapped_column(String(64), default="")
    content_stamp: Mapped[str] = mapped_column(String(64), default="")  # SHA-256 of article.md
    # the EPUB made for e-readers (<data>/articles/epub/): its name, the text it was made from and KOReader's partial
    # MD5 of it (KOSync / CrossPoint "Binary" matching)
    epub_name: Mapped[str | None] = mapped_column(String(255))
    epub_stamp: Mapped[str | None] = mapped_column(String(64))
    ko_hash: Mapped[str | None] = mapped_column(String(32), index=True)
    saved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    locked_fields_json: Mapped[str] = mapped_column(Text, default="[]")  # fields the user typed (title)
    missing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    library: Mapped[Library] = relationship()


class ArticleState(Base):
    """One user's state of an article: read or not, and how far the reader got (0..1, also from KOSync)."""

    __tablename__ = "article_states"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    percentage: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class WatchVideo(Base):
    """EXPERIMENTAL "Watch later" (services/watch_later.py): one YouTube video the user saved, downloaded with yt-dlp
    into ONE folder of the Watch later library (the video file, its subtitles, its thumbnail, ``watch.json`` = the record
    a scan rebuilds the row from, ``summary.md`` when the AI summarised it, the users' notes in ``My notes/``). The row
    exists from the save on: ``status`` queued -> downloading -> ready, or failed / stopped (``error``; no folder
    then, ``path`` is None). Shared by every user; the watched state and position are per user (``watch_states``)."""

    __tablename__ = "watch_videos"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    path: Mapped[str | None] = mapped_column(String(1024), unique=True)  # the video's folder (absolute); None before
    uid: Mapped[str] = mapped_column(String(36), default="")  # a stable id of its own (``watch.json``)
    video_id: Mapped[str] = mapped_column(String(16), index=True)  # YouTube's 11-character id
    url: Mapped[str] = mapped_column(String(2048), default="")  # the watch address built from the id
    title: Mapped[str] = mapped_column(String(512), default="")
    channel: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)  # the description YouTube shows (the list shows its start)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    upload_date: Mapped[str | None] = mapped_column(String(10))  # "YYYY-MM-DD" as YouTube says it
    language: Mapped[str | None] = mapped_column(String(16))  # the video's own language (ISO 639-1)
    quality: Mapped[int] = mapped_column(Integer, default=1080)  # the highest resolution asked for (smaller side)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    vcodec: Mapped[str | None] = mapped_column(String(32))
    acodec: Mapped[str | None] = mapped_column(String(32))
    file_name: Mapped[str | None] = mapped_column(String(255))  # the video file in the folder
    file_size: Mapped[int] = mapped_column(BigInteger, default=0)
    total_size: Mapped[int] = mapped_column(BigInteger, default=0)
    # [{"lang", "source" (youtube | youtube_auto), "file"}]: the subtitle files in the folder
    subtitles_json: Mapped[str] = mapped_column(Text, default="[]")
    thumb_name: Mapped[str | None] = mapped_column(String(255))  # the thumbnail in the folder
    # the AI summary (only on the user's click; also ``summary.md`` in the folder): the text, the prompt used, its
    # language and when it was made
    summary_md: Mapped[str | None] = mapped_column(Text)
    summary_prompt: Mapped[str | None] = mapped_column(Text)
    summary_lang: Mapped[str | None] = mapped_column(String(8))
    summary_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(Integer)  # the download job of the last try
    saved_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    saved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # what the folder's own files were at the last read (sizes, dates): a scan reads only a changed folder
    stamp: Mapped[str] = mapped_column(String(64), default="")
    missing: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    trashed: Mapped[bool] = mapped_column(Boolean, default=False)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    library: Mapped[Library] = relationship()


class WatchState(Base):
    """One user's state of a Watch later video: where the player is, and watched or not (only on the user's answer)."""

    __tablename__ = "watch_states"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    watch_id: Mapped[int] = mapped_column(ForeignKey("watch_videos.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[float] = mapped_column(Float, default=0.0)
    watched_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


# what the read-later queue and the favourites hold (services/queue.py). ONE of the four target
# columns is set; each is a foreign key with ON DELETE CASCADE, so an id handed out again (ids come back) never inherits
# another item's place in a list
LIST_SERIES, LIST_COMIC, LIST_AUDIOBOOK, LIST_VIDEO = "series", "comic", "audiobook", "video"
LIST_KINDS = (LIST_SERIES, LIST_COMIC, LIST_AUDIOBOOK, LIST_VIDEO)
LIST_COLUMNS = {LIST_SERIES: "series_id", LIST_COMIC: "comic_id", LIST_AUDIOBOOK: "audiobook_id",
                LIST_VIDEO: "course_id"}


class _ListTarget:
    """The target columns shared by ``QueueItem`` and ``Favorite``: a series (comics, manga, a book cycle), one
    comic/manga issue or volume or one book (``comics`` row; a book's own row, never another format of it), an
    audiobook or a video course."""

    kind: Mapped[str] = mapped_column(String(16))
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"), index=True)
    comic_id: Mapped[int | None] = mapped_column(ForeignKey("comics.id", ondelete="CASCADE"), index=True)
    audiobook_id: Mapped[int | None] = mapped_column(ForeignKey("audiobooks.id", ondelete="CASCADE"), index=True)
    course_id: Mapped[int | None] = mapped_column(ForeignKey("video_courses.id", ondelete="CASCADE"), index=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def target_id(self) -> int:
        return getattr(self, LIST_COLUMNS[self.kind]) or 0


class QueueItem(_ListTarget, Base):
    """A user's ordered read-later queue ("Kolejka"). ``position`` orders it (lowest = next);
    items leave by themselves when finished (services/queue.py ``settle``). For a book the queue IS the "Want to read"
    status: the two are kept in step (services/shelves.set_status, services/queue.add/remove)."""

    __tablename__ = "queue_items"
    __table_args__ = (UniqueConstraint("user_id", "series_id"), UniqueConstraint("user_id", "comic_id"),
                      UniqueConstraint("user_id", "audiobook_id"), UniqueConstraint("user_id", "course_id"))

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class Favorite(_ListTarget, Base):
    """A user's favourites ("Ulubione"): unordered, listed newest first."""

    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("user_id", "series_id"), UniqueConstraint("user_id", "comic_id"),
                      UniqueConstraint("user_id", "audiobook_id"), UniqueConstraint("user_id", "course_id"))

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class LibraryMove(Base):
    """Moving a library to another folder or disk (services/library_move.py). ``mode`` "copy": the app copies the
    files itself (measure, copy with verification, switch, the old copy removed only on the user's yes); "manual":
    the user moved the files and the app checks the new folder before the switch. The library keeps its path, and
    stays usable there, until the switch. One row per attempt; finished rows stay as a record."""

    __tablename__ = "library_moves"

    id: Mapped[int] = mapped_column(primary_key=True)
    library_id: Mapped[int] = mapped_column(ForeignKey("libraries.id", ondelete="CASCADE"), index=True)
    mode: Mapped[str] = mapped_column(String(8))  # copy | manual
    # measuring | planned | copying | checking | checked | switched | done | cancelled (library_move.STATUSES)
    status: Mapped[str] = mapped_column(String(12), index=True)
    source: Mapped[str] = mapped_column(String(4096))
    target: Mapped[str] = mapped_column(String(4096))
    # written into the target's marker file: a folder holding part of THIS move (never another install's)
    token: Mapped[str] = mapped_column(String(32))
    created_target: Mapped[bool] = mapped_column(Boolean, default=False)  # the move created the target folder
    content_check: Mapped[bool] = mapped_column(Boolean, default=False)  # manual mode: compare contents too
    job_id: Mapped[int | None] = mapped_column(Integer)  # the last job working on it
    by: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str | None] = mapped_column(Text)  # why it stopped last (disk full, files that failed, ...)
    plan_json: Mapped[str | None] = mapped_column(Text)  # the measurement: sizes, free space, warnings, problems
    result_json: Mapped[str | None] = mapped_column(Text)  # the last check, cancel or old-copy removal report
    # the library folder this move measured (device, inode, mount point or not, the device of the folder above it):
    # every comparison, copy pass and the switch check that the folder is still that one (an unmounted disk leaves
    # an empty folder of another device behind), and "Remove the old copy" does the same for the old folder
    source_json: Mapped[str | None] = mapped_column(Text)
    # a stop that asks the user to look at the library's folder (it changed, many files vanished at once, files the
    # library lists vanished) and whether the user confirmed what the stop showed (library_move._guard_stop)
    guard_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    switched_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class LibraryMoveFile(Base):
    """One entry (file, symbolic link or folder) of a library move, by its path relative to the library folder:
    what it is in the source as last seen (``kind``, ``size``, ``mtime_ns``, permissions), where the copy stands
    (``state``), and two separate records (services/library_move.py, "the verification model"):

    * the copy this move wrote into the target: ``created`` (only those are ever replaced or removed by the move),
      ``copy_kind``, ``copy_size`` and ``copy_mtime_ns`` (read back from the target after the write: what the target
      really stored, so a file system with coarse dates is compared exactly) and ``sha256`` (of the bytes written,
      read back; a link: of its text);
    * the source when that hash was taken: ``hash_size``, ``hash_mtime_ns``, ``hash_ctime_ns`` and ``hash_ino``
      (``hashed_at_ns``: wall clock when the read began). A row is verified only while the source as last seen
      (``size``, ``mtime_ns``, ``ctime_ns``, ``ino``) is still exactly that: the status change time cannot be set back
      by a tool that restores dates, and a file replaced by another one has another inode.

    ``at_switch``: verified at the switch (only those are ever removed from the old folder)."""

    __tablename__ = "library_move_files"
    __table_args__ = (UniqueConstraint("move_id", "rel", name="uq_library_move_file"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    move_id: Mapped[int] = mapped_column(ForeignKey("library_moves.id", ondelete="CASCADE"), index=True)
    rel: Mapped[str] = mapped_column(String(4096))
    kind: Mapped[str] = mapped_column(String(8), default="file")  # file | link | dir
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, default=0)
    ctime_ns: Mapped[int | None] = mapped_column(BigInteger)  # the source's status change time as last seen
    # the source's inode as last seen, as a signed 64-bit number (library_move._i64: one above 2**63 wraps around)
    ino: Mapped[int | None] = mapped_column(BigInteger)
    mode: Mapped[int] = mapped_column(Integer, default=0)
    # pending | done | failed | gone (left the source, no copy of it in the target) | kept (left the source after
    # this move copied it: the copy stays in the target) | damaged (a kept copy that changed in the target: never
    # deleted, switched only with the user's confirmation); manual mode: ok | missing | different
    state: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    sha256: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    created: Mapped[bool] = mapped_column(Boolean, default=False)
    at_switch: Mapped[bool] = mapped_column(Boolean, default=False)
    copy_kind: Mapped[str | None] = mapped_column(String(8))
    copy_size: Mapped[int | None] = mapped_column(BigInteger)
    copy_mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    hash_size: Mapped[int | None] = mapped_column(BigInteger)
    hash_mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    hash_ctime_ns: Mapped[int | None] = mapped_column(BigInteger)
    hash_ino: Mapped[int | None] = mapped_column(BigInteger)
    hashed_at_ns: Mapped[int | None] = mapped_column(BigInteger)
    # gone or kept with the user's confirmation (a stop that showed exactly this file among those that went): no
    # longer counted by the mass-vanish rule, which counts every file this move saw go, over every comparison
    vanish_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    # the placeholder a copy reserves its final name with on a file system without RENAME_NOREPLACE and hard links:
    # its device, inode and status change time, recorded right after it was created and before it was written
    # (library_move._own_placeholder: an empty one left by a crash is then provably the move's own); cleared once
    # renamed over
    placeholder_dev: Mapped[int | None] = mapped_column(BigInteger)
    placeholder_ino: Mapped[int | None] = mapped_column(BigInteger)
    placeholder_ctime_ns: Mapped[int | None] = mapped_column(BigInteger)  # its status change time when it was created


event.listen(Comic.series_id, "set", _own_series_moved, retval=True)  # 0.90 (above: _own_series_moved)
from .services import write_guard as _write_guard  # noqa: E402,F401
