"""Duplicate detection.

* identical      — same bytes (quick hash, confirmed with a full hash; the full
                   read happens only for these few candidates — HDD friendly)
* same_pages     — the same page images, other metadata (``Comic.content_hash``,
                   services/hashes.py: one copy got a ComicInfo.xml written into it,
                   was converted to CBZ, or was retagged by another tool); database only
* same_issue     — same series + format + number (+ ComicVine issue / year), one file type (an EPUB and a MOBI of one
                   title are two formats of a book; a file of covers is no copy of the issue: ``copies``)
* similar_cover  — near-identical cover (dHash) and page count in one series
* other_series   — the same between two series (services/series_copies.py; shown, never ticked)
* book_isbn / book_title / book_edition — 0.56: books (services/book_duplicates.py): the same ISBN, the same title
                   and author, or other editions of one title (shown, never ticked)

Groups wait for the user's decision; a decided group is never made again for the same files. A file deleted for good
takes its place in the groups with it (``_follow_deleted``: its id can come back for another file).
"""

import logging
import re
import threading
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, lazyload, load_only

from ..models import FMT_ATTACHMENT, KIND_MAGAZINE, VOLUME_FORMATS, Comic, DuplicateGroup, DuplicateMember, utcnow
from . import series_copies
from .fan_made import fan_made
from .images import full_hash, hamming
from .number_range import last_value

log = logging.getLogger(__name__)


COVER_NEAR = 5  # bits (of 64) two scans of one cover may differ by
PAGES_NEAR, PAGES_NEAR_MIN = 0.02, 2  # real pages: two scans of one book differ by a few covers and scanner's pages


def pages_allowed(pages: int) -> float:
    """How many pages a file about as long as one of ``pages`` pages may differ by."""
    return max(PAGES_NEAR_MIN, PAGES_NEAR * pages)


def look_alike(a: Comic, b: Comic) -> bool:
    """Two files whose covers are nearly the same can be one comic: about as long, one format, and nothing says they
    are two. Another number (issues of one series often share a cover template), a special next to a numbered issue, a
    fan-made collection (it often borrows a printed one's cover), another language (one volume in two languages has
    the same art)."""
    if a.number_value is not None and b.number_value is not None and a.number_value != b.number_value:
        return False
    if last_value(a) != last_value(b):
        return False  # chapters 1-10 in one file next to chapter 1: the same first page, another content
    if bool(a.special) != bool(b.special) or fan_made(a) != fan_made(b) or a.format != b.format:
        return False
    if a.language and b.language and a.language != b.language:
        return False
    return _pages_alike(a, b)


def _pages_alike(a: Comic, b: Comic) -> bool:
    """"Similar cover" needs the two files to be about as long. Real pages: ``pages_allowed``. E-books
    (``book_pages``): an EPUB's ``page_count`` is its chapters and a MOBI's is 1, so they compare by their estimated
    pages (within ``EST_PAGES_CLOSE``, at least 2), never chapters or estimates against real pages. Without an
    estimate on both sides: two EPUBs by their chapters (as before), two MOBI / FB2 files have nothing to compare
    (the check is skipped). An e-book is only ever alike a file of its own format family
    (``book_duplicates.family``): another format of the book is no copy of it."""
    from . import book_pages

    ka, kb = book_pages.comparable_pages(a), book_pages.comparable_pages(b)
    if _other_format(a, b):
        return False  # an EPUB next to a MOBI or a PDF: two formats of a book, never two copies
    if ka and kb:
        if ka[0] != kb[0]:
            return False
        longer = max(ka[1], kb[1])
        close = pages_allowed(longer) if ka[0] == book_pages.PAGES else max(2, EST_PAGES_CLOSE * longer)
        return abs(ka[1] - kb[1]) <= close
    if book_pages.kind_of(a) != book_pages.kind_of(b):
        return False
    if book_pages.kind_of(a) == book_pages.NONE:
        return True  # two MOBI / FB2 files without an estimate: no length to compare, the cover decides
    return abs(a.page_count - b.page_count) <= 2  # two EPUBs by chapters, two unread files (0 pages)


def _signature(reason: str, ids: list[int]) -> str:
    return reason + ":" + ",".join(str(i) for i in sorted(ids))


def _follow_deleted(db: Session) -> None:
    """A deleted row leaves its groups, but its id stays in their signatures, and the next new file can get that very
    id: the group would then answer for a file it never saw. A group that lost a member is signed for the files it
    still has (a decision on them stays), or, with fewer than two, for none."""
    groups = list(db.scalars(select(DuplicateGroup)))
    taken = {g.signature for g in groups}
    for group in groups:
        ids = [m.comic_id for m in group.members]
        if len(ids) >= group.signature.count(",") + 1:
            continue  # every file it was made of is still a row
        signature = _signature(group.reason, ids)
        group.signature = signature if len(ids) > 1 and signature not in taken else f"{group.reason}:gone:{group.id}"
        taken.add(group.signature)
    db.flush()


# what the rules compare; the rest of a row (its page list, texts and tags: most of its bytes) is not kept in memory for
# every item of the library, and is read for the few items a rule asks it of
_COMPARED = (
    Comic.quick_hash, Comic.full_hash, Comic.content_hash, Comic.cover_hash, Comic.series_id, Comic.series_name,
    Comic.library_id, Comic.format, Comic.file_ext, Comic.file_name, Comic.original_name, Comic.file_role, Comic.book_id,
    Comic.title, Comic.number, Comic.number_value, Comic.number_last, Comic.special, Comic.cv_issue_id, Comic.volume,
    Comic.year, Comic.month, Comic.language, Comic.page_count, Comic.text_chars, Comic.creators_json, Comic.isbn,
    Comic.isbn_alternates, Comic.edition, Comic.edition_line, Comic.missing, Comic.trashed)


def detect(db: Session, progress: Callable[[str], None] | None = None) -> int:
    # one book's other formats and attachments are not copies of it (book_files.py)
    comics = list(db.scalars(select(Comic).where(Comic.missing.is_(False), Comic.error.is_(None),
                                                 Comic.book_id.is_(None), Comic.format != FMT_ATTACHMENT)
                             .options(load_only(*_COMPARED), lazyload(Comic.tags))))
    groups: list[tuple[str, list[int]]] = []
    grouped_pairs: set[frozenset[int]] = set()

    # 1. identical files
    by_quick: dict[str, list[Comic]] = defaultdict(list)
    for c in comics:
        if c.quick_hash:
            by_quick[c.quick_hash].append(c)
    for candidates in by_quick.values():
        if len(candidates) < 2:
            continue
        by_full: dict[str, list[int]] = defaultdict(list)
        for c in candidates:
            if not c.full_hash:
                if progress:
                    progress(f"Comparing contents: {c.file_name}")
                try:
                    c.full_hash = full_hash(Path(c.path))
                except OSError:
                    continue
            by_full[c.full_hash].append(c.id)
        for ids in by_full.values():
            if len(ids) > 1:
                groups.append(("identical", ids))
                grouped_pairs.update(frozenset((a, b)) for a in ids for b in ids if a != b)
    db.commit()

    # 2. the same pages with other metadata (content hash: stored, no file access); a book's other formats and
    # attachments are already left out above, and e-books have no content hash
    by_content: dict[str, list[int]] = defaultdict(list)
    for c in comics:
        if c.content_hash:
            by_content[c.content_hash].append(c.id)
    for ids in by_content.values():
        if len(ids) > 1 and not all(frozenset((a, b)) in grouped_pairs for a in ids for b in ids if a != b):
            groups.append(("same_pages", ids))
            grouped_pairs.update(frozenset((a, b)) for a in ids for b in ids if a != b)

    # 3. same issue in the same series
    magazine_issue = _magazine_issues(comics)
    by_issue: dict[tuple, list[Comic]] = defaultdict(list)
    for c in comics:
        if c.series_id is None or c.number_value is None:
            continue
        discriminator = ("cv", c.cv_issue_id) if c.cv_issue_id else ("y", c.volume or c.year)
        # the same volume in two languages is two books (a series keeps every language the user has)
        # a special (Annual #1, #0) is no copy of the numbered issue of the same number (0.29)
        # a file with a range of chapters or volumes is a copy only of a file with the same range
        by_issue[(c.series_id, c.format, magazine_issue.get(c.id) or (c.number_value, last_value(c)), discriminator,
                  c.language, bool(c.special))].append(c)
    one_book = None
    for bucket in by_issue.values():
        # 0.66: one number of one series can still be two books (two runs mixed in one series: "v02 - Cold Orbit"
        # and "v02 - The Last Lantern Burns"): only copies of one book make a group (``same_book``)
        for members in same_book_sets(bucket):
            ids = [c.id for c in members]
            if len(ids) > 1:  # 0.66: copies of one Books book are the book reasons' (a version is linked, no duplicate)
                one_book = one_book or _one_book(db, comics)
                if all(one_book(a, b) for a in members for b in members if a is not b):
                    continue
            if len(ids) > 1 and not all(frozenset((a, b)) in grouped_pairs for a in ids for b in ids if a != b):
                groups.append(("same_issue", ids))
                grouped_pairs.update(frozenset((a, b)) for a in ids for b in ids if a != b)

    # 4. similar covers within a series
    by_series: dict[int, list[Comic]] = defaultdict(list)
    for c in comics:
        if c.series_id is not None and c.cover_hash:
            by_series[c.series_id].append(c)
    for members in by_series.values():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if frozenset((a.id, b.id)) in grouped_pairs:
                    continue
                distance = hamming(a.cover_hash, b.cover_hash)
                if distance <= COVER_NEAR and look_alike(a, b):
                    issues = magazine_issue.get(a.id), magazine_issue.get(b.id)
                    if all(issues) and issues[0] != issues[1] and (distance or a.page_count != b.page_count):
                        continue  # two issues of a magazine with one layout; one picture is one issue with a wrong year
                    one_book = one_book or _one_book(db, comics)
                    if one_book(a, b):
                        continue  # 0.66: formats / versions of one book: the book reasons decide
                    groups.append(("similar_cover", [a.id, b.id]))
                    grouped_pairs.add(frozenset((a.id, b.id)))

    # 5. 0.56: books by ISBN, by title and author, other editions (services/book_duplicates.py)
    from .book_duplicates import find as find_books

    groups.extend(find_books(comics, grouped_pairs))
    # 6. nearly the same cover in two series (what is left)
    groups.extend(series_copies.find(comics, grouped_pairs))
    # 0.66: the same book in the same format with other bytes: linked as quality versions, not a duplicate
    from .book_versions import link_same_books

    groups, _joined = link_same_books(db, groups)

    created = 0
    _follow_deleted(db)
    existing = set(db.scalars(select(DuplicateGroup.signature)))
    pending = {
        g: {m.comic_id for m in g.members}
        for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.status == "pending"))
    }
    for reason, ids in groups:
        sig = _signature(reason, ids)
        if sig in existing:
            continue
        # a third copy turned up: the new, larger group replaces the pending one it grew out of
        for old, members in list(pending.items()):
            if old.reason == reason and members < set(ids):
                db.delete(old)
                del pending[old]
        group = DuplicateGroup(reason=reason, signature=sig)
        group.members = [DuplicateMember(comic_id=i) for i in ids]
        db.add(group)
        existing.add(sig)
        created += 1
    _auto_close(db)
    db.commit()
    return created


def _magazine_issues(comics: list[Comic]) -> dict[int, tuple]:
    """comic id -> which issue of its magazine a file is (``magazine_order``: numbers may start again every year, "7-8"
    is no copy of "7"); only files of magazines whose name says it."""
    from . import magazine_order

    of_series: dict[int, list[Comic]] = defaultdict(list)
    for c in comics:
        if c.series_id is not None and c.library.kind == KIND_MAGAZINE:
            of_series[c.series_id].append(c)
    out = {}
    for issues in of_series.values():
        by = magazine_order.numbering(issues)
        out.update({c.id: book for c in issues if (book := magazine_order.book_of(c, by))})
    return out


def _one_book(db: Session, comics: list[Comic]):
    from .book_versions import one_book_checker

    return one_book_checker(db, comics)


def _still_copies(reason: str, comics: list[Comic]) -> bool:
    """Whether the rule that made a pending group still joins all its files. When it joins only some of them, this
    detection has made the smaller group already."""
    if reason == "same_issue":
        return len(same_book_sets(comics)) == 1
    if reason == "book_isbn":
        from .book_duplicates import joined_by_isbn

        return joined_by_isbn(comics)
    if reason == series_copies.REASON:
        return series_copies.still_two_series(comics)
    return True


def _auto_close(db: Session) -> None:
    """Pending groups that no longer have 2+ files are closed automatically; so is a group whose files are no copies
    of each other any more (``_still_copies``: made by an older rule, or the titles were fixed since)."""
    for group in db.scalars(select(DuplicateGroup).where(DuplicateGroup.status == "pending")):
        alive = [m for m in group.members if m.comic is not None and not m.comic.missing]
        if len(alive) < 2 or not _still_copies(group.reason, [m.comic for m in alive]):
            group.status = "resolved"
            group.resolved_at = utcnow()


# --- 0.66 (so that "Star Wardens v02 - Cold Orbit" and "v02 - The Last Lantern Burns" of another run are not
# offered as one book): the same series and number are not enough ---------------------------------------------------

# "v02 - ", "Vol. 2: ", "#2 - ", "2 - " before a book's own title
_TITLE_NUMBER = re.compile(r"^\s*(?:(?:v|vol|volume|tpb|book|#)\.?\s*)?\d+(?:\.\d+)?\s*(?:[-–—:.]\s*|$)", re.I)
EST_PAGES_CLOSE = 0.05  # two e-books are about as long: estimated pages within 5% (``_pages_alike``)
PAGES_FAR = 0.2  # a collected edition with a fifth more (or fewer) pages ...
PAGES_FAR_MIN = 16  # ... and at least this many: another book, when its cover is another artwork too
FEW_PAGES = 8  # a file of so few pages next to an issue at least FEW_PAGES_FACTOR times as long is no copy of it
FEW_PAGES_FACTOR = 3


def book_title(comic: Comic) -> str:
    """The comic's own title as a comparable key: the volume number before it, case, accents and punctuation
    removed ("v02 - Cold Orbit" -> "coldorbit"); "" when it holds nothing but a number or the series' name."""
    title = _TITLE_NUMBER.sub("", getattr(comic, "title", None) or "", count=1)
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", title.casefold()) if ch.isalnum())
    if not folded or folded.isdecimal():
        return ""
    series = getattr(comic, "series_name", None) or ""
    if folded == "".join(ch for ch in unicodedata.normalize("NFKD", series.casefold()) if ch.isalnum()):
        return ""
    return folded


def same_book(a: Comic, b: Comic) -> bool:
    """Two comics of one series and number are copies of one book (a scan, a variant cover) unless the files say
    they are two: both carry their own title and the titles differ (single issues: and their covers do not look
    alike), or (a collected edition) their covers are
    other artwork altogether (``replace.COVER_FAR``) and their page counts lie far apart. A variant cover alone
    (titles agree or are missing, pages alike) stays a copy. A fan-made collection is no copy of a printed book."""
    from .replace import COVER_FAR, COVER_SIMILAR

    if fan_made(a) != fan_made(b):
        return False

    ta, tb = book_title(a), book_title(b)
    ca, cb = getattr(a, "cover_hash", None), getattr(b, "cover_hash", None)
    pa, pb = getattr(a, "page_count", None), getattr(b, "page_count", None)
    if ta and tb and ta != tb:
        # a single issue's title is often retagged ("Part 1" / the story's name): two scans of one issue keep
        # their group while their covers look alike
        alike = ca and cb and hamming(ca, cb) <= COVER_SIMILAR
        if a.format in VOLUME_FORMATS or b.format in VOLUME_FORMATS or not alike:
            return False
    if a.format in VOLUME_FORMATS and b.format in VOLUME_FORMATS and ca and cb and pa and pb:
        far = abs(pa - pb) >= max(PAGES_FAR_MIN, PAGES_FAR * max(pa, pb))
        if far and hamming(ca, cb) >= COVER_FAR:
            return False
    return True


def _other_format(a: Comic, b: Comic) -> bool:
    """An e-book next to another file type of the same title (an EPUB beside the MOBI or the PDF): two formats of one
    book, which belong together (``book_files``) and never replace each other."""
    from . import book_pages
    from .book_duplicates import family

    return (book_pages.is_reflowable(a) or book_pages.is_reflowable(b)) and family(a) != family(b)


def _covers_only(a: Comic, b: Comic) -> bool:
    """A file of a few pages (variant covers, a preview: up to ``FEW_PAGES``) that cannot stand for the other one:
    the other is at least ``FEW_PAGES_FACTOR`` times as long, or is as small and shows another cover."""
    from . import book_pages
    from .replace import COVER_SIMILAR

    ka, kb = book_pages.comparable_pages(a), book_pages.comparable_pages(b)
    if not ka or not kb or ka[0] != book_pages.PAGES or kb[0] != book_pages.PAGES:
        return False
    fewer, more = sorted((ka[1], kb[1]))
    if fewer > FEW_PAGES:
        return False
    ca, cb = getattr(a, "cover_hash", None), getattr(b, "cover_hash", None)
    return more >= FEW_PAGES_FACTOR * fewer or bool(
        more <= FEW_PAGES and ca and cb and hamming(ca, cb) > COVER_SIMILAR)


def copies(a: Comic, b: Comic) -> bool:
    """One file of the two is enough: the same book (``same_book``) in the same format, both of them whole."""
    return not _other_format(a, b) and not _covers_only(a, b) and same_book(a, b)


def same_book_sets(members: list[Comic]) -> list[list[Comic]]:
    """``members`` (one series, format, number, ...) split into the sets of copies of one book: files linked by
    ``copies``, directly or through another copy. A file of a few pages next to a whole one (``_covers_only``) is not
    linked to it through a third of a length between the two."""
    parent = list(range(len(members)))
    pages = [getattr(m, "page_count", None) or 0 for m in members]
    few = [any(p > pages[i] and _covers_only(c, o) and same_book(c, o) for o, p in zip(members, pages))
           for i, c in enumerate(members)]

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(members):
        for j in range(i + 1, len(members)):
            if few[i] == few[j] and copies(a, members[j]):
                parent[root(j)] = root(i)
    sets: dict[int, list[Comic]] = defaultdict(list)
    for i, c in enumerate(members):
        sets[root(i)].append(c)
    return list(sets.values())


# --- deleting the files picked on several groups at once (Duplicates page, "Delete selected") -------------------

INLINE_TRASH_MAX = 20  # more files than this go to the trash_duplicates job


SAME_CONTENT = ("identical", "same_pages")  # the same bytes / page images: the same language whatever is recorded


def protected_reason(comic: Comic, others: list[Comic], group_reason: str | None = None,
                     children: dict[int, int] | None = None) -> str | None:
    """Why a duplicate must not be trashed next to the copies that stay (`others`), or None. The rules: one book
    = up to 3 formats + attachments (never a copy of each other), one file = one language (the same volume in
    another language is another book, but only when the pages differ). For a group of the same content
    (`SAME_CONTENT`: the same bytes or the same page images) the recorded language never protects a copy: the
    pages are the same, so a differing language is a wrong label (0.41: a library copy "en" and a Dump copy "ja"
    of one file must not answer "Another language"). Every other reason keeps the language rules.
    ``children``: ``book_duplicates.children_counts`` when a list has read them for all its copies."""
    if comic.format == FMT_ATTACHMENT:
        return "An attachment of a book"
    if comic.book_id is not None:
        from sqlalchemy.orm import object_session

        from .book_versions import VERSION_OF_BOOK, is_version

        db = object_session(comic)
        if db is not None and is_version(db, comic):  # 0.59: a declared quality version is never trashed from here
            return VERSION_OF_BOOK
        return "Another format of a book"
    if any(o.book_id == comic.id for o in others):
        return "Another format of a book"
    if comic.format == "book":  # 0.56: its formats and attachments would be left without their book
        from .book_duplicates import HAS_FILES, has_children

        if has_children(comic) if children is None else children.get(comic.id):
            return HAS_FILES
    if group_reason in SAME_CONTENT:  # the same pages: one book, whatever language is recorded
        return None
    # a copy in a known language goes only next to a kept copy in that same language (a kept copy of unknown
    # language could be any other book)
    if comic.language and comic.language not in {o.language for o in others if o.language}:
        return "Another language"
    # one copy of unknown language next to kept copies of a known one (or the other way round) may be the same
    # volume in another language: not trashed in bulk until the language is set
    # (a known-language copy next to unknown ones only is already "Another language" above)
    if not comic.language and any(o.language for o in others) \
            and not any(not o.language for o in others):
        return "Language not verified"
    return None


# --- 0.51: "Keep the best, trash the rest" over every group the page shows ------------------------------

def is_book_group(group: DuplicateGroup, members: list[Comic] | None = None) -> bool:
    """0.56: a group of a book reason, ranked by the book rules. Books in a group of the same bytes keep the ranking
    they had (a full tie keeps the library copy, which carries the reading progress)."""
    from .book_duplicates import is_book_reason

    return is_book_reason(group.reason)


def guard_reason(comic: Comic, others: list[Comic], group: DuplicateGroup,
                 children: dict[int, int] | None = None) -> str | None:
    """What the default pick and "Keep the best" leave alone: ``protected_reason``, and every copy of a group of
    other editions (0.56) or of two series (shown, never ticked; the user may still tick one by hand)."""
    from .book_duplicates import EDITION

    if group.reason == "book_edition":
        return EDITION
    if group.reason == series_copies.REASON:
        return series_copies.REASON_TEXT
    return protected_reason(comic, others, group.reason, children)


def marks(group: DuplicateGroup, members: list[Comic], children: dict[int, int] | None = None) -> dict[int, dict]:
    """The "best version" marks of the list: the comic rules (services/quality.py) or the book rules."""
    from . import quality
    from .book_duplicates import best_of

    return best_of(members, children) if is_book_group(group, members) else quality.best_of(members)


def ranked_members(group: DuplicateGroup, children: dict[int, int] | None = None) -> list[Comic]:
    """The group's live copies, best first: the 0.43/0.45 ranking (``quality.ranked``: pages, then resolution, source,
    file size, each rule layered against one reference, so the order never depends on the input order). Ties keep
    the input order, which is library copies first (a Dump copy is the newcomer), then the oldest row. The Duplicates
    list (its "Best quality" mark and default pick) and "Keep the best" use this one order."""
    from . import quality

    alive = [m.comic for m in group.members if m.comic is not None and not m.comic.missing]
    alive.sort(key=lambda c: (bool(c.library.is_dump) if c.library is not None else True, c.id))
    if is_book_group(group, alive):  # 0.56: format, files of the book, metadata, library copy, size
        from .book_duplicates import ranked

        return ranked(alive, children)
    return [c for c, _ in quality.ranked(alive)]


def keep_best_plan(group: DuplicateGroup, members: list[Comic] | None = None) -> dict:
    """What "Keep the best" does to one pending group: the best copy stays, and every other copy goes to the trash
    unless ``protected_reason`` keeps it (another format of a book, an attachment, another or an unverified
    language), checked against the copy that stays, exactly like the group's default pick and "Select all".
    ``tie``: no copy beats another (``quality.best_of``): the first one stays (a library copy before a Dump copy).
    ``keep`` / ``trash``: [{comic_id, file_size, reason}] (``reason``: why a copy stays; None for the best)."""
    from . import quality

    members = ranked_members(group) if members is None else members
    out = {"group_id": group.id, "reason": group.reason, "best_id": None, "tie": False, "keep": [], "trash": [],
           "size": 0}
    if group.status != "pending" or len(members) < 2:
        return out
    best = members[0]
    out["best_id"] = best.id
    out["tie"] = not marks(group, members).get(best.id, {}).get("best")
    out["keep"].append({"comic_id": best.id, "file_size": best.file_size or 0, "reason": None})
    for c in members[1:]:
        why = guard_reason(c, [best], group)
        (out["keep"] if why else out["trash"]).append({"comic_id": c.id, "file_size": c.file_size or 0,
                                                        "reason": why})
    out["size"] = sum(x["file_size"] for x in out["trash"])
    return out


def keep_best_plans(db: Session, group_ids: list[int]) -> list[dict]:
    """``keep_best_plan`` for each of ``group_ids`` still pending (in the order asked; unknown ids left out)."""
    wanted = list(dict.fromkeys(int(i) for i in group_ids))
    groups = {g.id: g for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.id.in_(wanted),
                                                                       DuplicateGroup.status == "pending"))}
    return [keep_best_plan(groups[i]) for i in wanted if i in groups]


def keep_best_picks(db: Session, chosen: list[dict]) -> tuple[list[dict], list[dict]]:
    """0.51: the user's yes on the preview ([{group_id, comic_ids}]: the copies it showed going, of the groups left
    ticked) against the plan as it is now: only a copy both the preview and today's plan send to the trash goes
    (a copy that became the best or protected meanwhile, or a group resolved meanwhile, stays). Returns the picks for
    ``trash_selected`` (never ``allow_remove_all``: the best copy always stays) and the dropped ones with the reason."""
    asked: dict[int, list[int]] = {}
    for g in chosen:
        if isinstance(g, dict) and g.get("group_id"):
            asked.setdefault(int(g["group_id"]), []).extend(int(i) for i in g.get("comic_ids") or [])
    plans = {p["group_id"]: p for p in keep_best_plans(db, list(asked))}
    picks, dropped = [], []
    for group_id, ids in asked.items():
        plan = plans.get(group_id)
        going = {x["comic_id"] for x in plan["trash"]} if plan else set()
        ok = [i for i in dict.fromkeys(ids) if i in going]
        why = "The group is no longer waiting for a decision" if plan is None else "Changed since the preview: it stays"
        dropped.extend({"group_id": group_id, "comic_id": i, "reason": why} for i in dict.fromkeys(ids) if i not in going)
        if ok:
            picks.append({"group_id": group_id, "comic_ids": ok})
    return picks, dropped


# 0.46: the "keep at least one copy" check and the move that follows are one step for every duplicates
# delete in the process (a request and a trash job may delete two copies of one group at the same moment, each
# under a different guard); held inside the guard, only around the check and one file's move
_KEEP_ONE = threading.Lock()


def _live_ids(db: Session, ids: list[int]) -> list[int]:
    """The ones of ``ids`` still live (not trashed, not missing), re-read from the database (populate_existing)."""
    if not ids:
        return []
    rows = db.scalars(select(Comic).where(Comic.id.in_(ids)).execution_options(populate_existing=True))
    return [c.id for c in rows if not c.trashed and not c.missing]


def _stays_open(db: Session, group: DuplicateGroup) -> bool:
    """A group of which only a part of the picked files went: with two or more left it waits on for a decision, for the
    files that are left (its members and signature; the next detection then knows it), else it is done."""
    left = set(_live_ids(db, [m.comic_id for m in group.members]))
    if len(left) < 2:
        return False
    signature = _signature(group.reason, list(left))
    twin = db.scalar(select(DuplicateGroup).where(DuplicateGroup.signature == signature, DuplicateGroup.id != group.id))
    if twin is not None and twin.status != "resolved":
        return False  # these files are a group of their own already: waiting, or "not duplicates"
    group.members = [m for m in group.members if m.comic_id in left]
    group.signature = signature if twin is None else f"{group.reason}:gone:{group.id}"
    return True


def trash_selected(db: Session, picks: list[dict], ctx=None, action: str = "trash selected") -> dict:
    """Moves the picked files of several pending groups to the trash, each like the group's own "Remove selected"
    (trash.move_to_trash with the Dump guard, reason "duplicate"; restorable from the trash). Re-checks every
    pick against the current state: a file outside its group, a protected one (protected_reason), or a group
    that would lose its last copy is skipped with a reason. A group with a trashed file is resolved, unless a picked
    file was refused and two or more are left (``_stays_open``).
    0.34: a pick with ``allow_remove_all`` (the user chose "Delete all" for that group) may take every copy;
    each file is still checked against the group's other files (another format of a book, an attachment,
    another language stay) and goes to the trash, restorable, like any other."""
    from ..locks import DUMP_LOCK_WAIT, BeingMoved, DumpBusy, FilesBusy
    from .trash import dump_trash_guard, move_to_trash

    picks = [p for p in picks if isinstance(p, dict)]
    total = sum(len(p.get("comic_ids") or []) for p in picks)
    if ctx is not None:
        ctx.update(progress=0, total=total)
    trashed, skipped, groups_done, done = 0, [], 0, 0
    for pick in picks:
        group_id = int(pick.get("group_id") or 0)
        wanted = list(dict.fromkeys(int(i) for i in pick.get("comic_ids") or []))
        group = db.get(DuplicateGroup, group_id)

        def skip(ids, reason):
            skipped.extend({"group_id": group_id, "comic_id": i, "reason": reason} for i in ids)

        if group is None or group.status != "pending":
            skip(wanted, "The group is no longer waiting for a decision")
            done += len(wanted)
            continue
        alive = {m.comic_id: m.comic for m in group.members if m.comic is not None and not m.comic.missing}
        outside = [i for i in wanted if i not in alive]
        skip(outside, "Not a file of this group (or already gone)")
        go = [i for i in wanted if i in alive]
        kept = [c for i, c in alive.items() if i not in go]
        remove_all = pick.get("allow_remove_all") is True and not kept
        if not kept and not remove_all:
            skip(go, "Keep at least one copy")
            done += len(wanted)
            continue
        safe = []
        for i in go:
            # every copy goes: compared with the group's other files instead of the ones that stay
            against = kept or [c for j, c in alive.items() if j != i]
            reason = protected_reason(alive[i], against, group.reason)
            if reason:
                skip([i], reason)
            else:
                safe.append(i)
        went: set[int] = set()
        for i in safe:
            comic = alive[i]
            done += 1
            if ctx is not None:
                ctx.update(progress=done, message=comic.file_name)
            try:
                # a Dump copy may be on its way to the library; a library file: FILES_LOCK (+ the Dump inline)
                with dump_trash_guard(db, comic, DUMP_LOCK_WAIT, inline=ctx is None), _KEEP_ONE:
                    if comic.trashed or comic.missing:
                        raise BeingMoved("Already in the trash or gone")
                    # still a live copy left next to it? Read from the database now (0.46): the rows loaded above
                    # may be stale, and another delete (a Dump copy under DUMP_LOCK, a library copy under
                    # FILES_LOCK) may have trashed them meanwhile; _KEEP_ONE makes check + move one step
                    if not remove_all and not _live_ids(db, [c.id for c in kept]):
                        raise BeingMoved("Keep at least one copy")
                    moved = move_to_trash(db, comic, reason="duplicate", commit=True)  # file by file
                log.info("Duplicates (%s): comic %s %s -> trash item %s, group %s", action, comic.id,
                         comic.file_name, moved.id, group_id)
                trashed += 1
                went.add(i)
            except (BeingMoved, DumpBusy, FilesBusy) as exc:
                db.rollback()
                skip([i], str(exc))
                if isinstance(exc, (DumpBusy, FilesBusy)) and ctx is not None:
                    ctx.fail_item(i, str(exc))  # 0.45: the Dump was busy (a scan): "Retry failed items" offers it
            except OSError as exc:
                db.rollback()
                skip([i], f"Cannot move the file: {exc}")
                if ctx is not None:
                    ctx.fail_item(i, str(exc))
        done += len(wanted) - len(safe)
        if went:
            group = db.get(DuplicateGroup, group_id)
            if len(went) == len(go) or not _stays_open(db, group):
                group.status = "resolved"
                group.resolved_at = utcnow()
                groups_done += 1
            db.commit()
    db.commit()
    return {"trashed": trashed, "groups": groups_done, "skipped": skipped}
