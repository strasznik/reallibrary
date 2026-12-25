"""Publisher names merged into one (e.g. "Marvel", "Marvel Comics", "Marvel UK/Panini UK" are Marvel).

``merge(target, sources)`` — the job ``merge_publishers``:
- every comic and Dump proposal naming a source gets the target's name; series point at the target's row and the
  source rows go;
- library files that sit in a source's publisher folder (folder template ``{publisher}/...``) move into the
  target's folder, with their sidecars; folders left empty go;
- the sources become aliases (setting ``publisher_aliases``): when ComicVine, the AI, ComicInfo.xml or a file name
  names one of them later, the comic gets the target's name (``canonical``, used by assign_series and the Dump).
- (e.g. "MARVEL" / "Marvel", "Boom! Studios" / "BOOM! Studios"): a source of the target's own key but
  another spelling is a source too. Only that exact spelling is merged (a third spelling stays unless ticked) and it
  is remembered by its exact text (setting ``SPELLINGS``), never as an alias of the key to itself.
"""

import html
import logging
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..models import KIND_BOOK, Comic, OrganizeItem, Publisher, Series
from .filename_parser import ascii_key, series_key
from .publisher_list import MAX_NAME, strip_legal
from .publisher_places import tidy

log = logging.getLogger(__name__)

ALIASES = "publisher_aliases"  # {series_key(alias): target name}


BOOK_ALIASES = "_publisher_aliases_books"  # {series_key(cleaned name): name} for book publishers only
SPELLINGS = "_publisher_spellings"  # {exact merged spelling: kept spelling of the same key}


def merged_spellings(db: Session) -> dict[str, str]:
    from ..settings_store import get_setting

    value = get_setting(db, SPELLINGS) or {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str) and v.strip()} \
        if isinstance(value, dict) else {}


def _merged(table: dict, name: str) -> str | None:
    """The name a merge or a pick leads to. One made up to 1.15 is stored under that version's key ("sowo" for
    "Słowo"): the merged name is often gone from the library, so no migration could write its new key."""
    return table.get(series_key(name)) or table.get(ascii_key(name))


def canonical(db: Session, name: str | None, *, book: bool = False, listed: bool = True,
              folders: tuple[str, ...] | list[str] = ()) -> str | None:
    """The publisher's name after the merges the user made and the shared publisher list ("Marvel Comics" -> "Marvel").
    E.g. "ZQBOOKS S.A., ul. Przykładowa 1, ... = Zqbooks": ``book=True`` (a book's publisher from its
    metadata, the AI, the ISBN catalogues, a Dump proposal) first cleans the name (``clean_name``: quotes, contact
    data, legal form), then takes the book publishers' spelling (``BOOK_ALIASES``, written by the publisher names
    pass and the user's approvals in Admin -> Tools -> Publisher names), else a clean book publisher of the same key
    (``Publisher`` rows). A name that is only contact data comes back as None.

    The order (the user's decisions first, then the shipped list):
    1. the user's merges and picks (``BOOK_ALIASES`` for books, ``ALIASES``, ``SPELLINGS``) - they win over the list;
    2. ``listed`` (default; False for a name the user locked: it is never changed by the list, only by their own
       merges): a placeholder, a self-publishing service or a shop is no publisher (None); a text naming two listed
       companies is the first one; a legal form at the end goes; a spelling of the list becomes its name
       (``publisher_list``), unless the user merged into or picked another spelling of that publisher, or the library
       already writes that publisher another way (one of the list's spellings): the existing name is kept until the
       admin applies the list's proposal in Admin -> Tools -> Publisher names, so the list never splits a publisher's
       comics into two folders. ``folders``: the folders a library file sits in (``library.assign_series``); when one
       of them is a spelling of that publisher, the list leaves the file's name as it is (a library pointed at an
       existing "<Publisher>/<Series>/" tree, a Dump volume filed with its series under the series' spelling). An
       imprint is a publisher of its own: never its parent."""
    if not name or not name.strip():
        return name
    from ..settings_store import get_setting

    name = name[:MAX_NAME]
    original = name
    if book:
        cleaned = clean_name(name)
        if not cleaned:
            return None
        name = cleaned
        books = get_setting(db, BOOK_ALIASES) or {}
        if isinstance(books, dict) and (merged := _merged(books, name)):
            return merged
    aliases = get_setting(db, ALIASES) or {}
    aliases = aliases if isinstance(aliases, dict) else {}
    out = _merged(aliases, name) or name
    # a spelling the user merged into another of the same key ("MARVEL" -> "Marvel")
    spellings = merged_spellings(db)
    out = spellings.get(out.strip(), out)
    if out != name:
        return out
    if listed:
        from . import publisher_list

        if publisher_list.is_non_publisher(original) or publisher_list.is_non_publisher(name):
            return None
        first = publisher_list.split(name)
        if first != name:  # two names in one ("Marvel Comics / Dynamite Entertainment"): one, through the same steps
            return canonical(db, first, book=book, listed=listed)
        name = publisher_list.strip_legal(name) or name
        entry = publisher_list.resolve(name)
        if entry is not None:
            return _listed_name(db, entry, aliases, spellings, books if book else {},
                                kept=name if _in_folder(entry, folders) else None)
    if book and out == name:
        key = series_key(name)
        for other in db.scalars(select(Publisher.name)):
            if other != name and series_key(other) == key and clean_name(other) == other and not shouty(other):
                return other
    return name


def _in_folder(entry, folders) -> bool:
    """One of the folders is a spelling of the list's publisher ("Viz" for Viz Media)."""
    from .publisher_list import publisher_key

    keys = {publisher_key(s) for s in entry.spellings}
    return any(f and publisher_key(f) in keys for f in folders)


def _listed_name(db: Session, entry, aliases: dict, spellings: dict, books, kept: str | None = None) -> str:
    """The name a publisher of the shared list gets on this install: the spelling the user merged into or picked
    (a merge target, a spelling merge, a book publisher pick of any of the entry's spellings), else ``kept`` (the
    name of a library file that sits in a folder of this publisher: the list never rewrites it), else the list's name
    when the library uses it or none of the entry's spellings, else the spelling the library's publishers already use (the one
    most series use; an admin merges it into the list's name in Admin -> Tools -> Publisher names)."""
    from .publisher_list import publisher_key

    keys = {publisher_key(s) for s in entry.spellings}
    for target in (*aliases.values(), *spellings.values(), *(books.values() if isinstance(books, dict) else ())):
        if isinstance(target, str) and target.strip() and publisher_key(target) in keys:
            return target
    if kept:
        return kept
    from sqlalchemy import func

    used: dict[str, int] = {}
    for pub_id, pub_name in db.execute(select(Publisher.id, Publisher.name)):
        if publisher_key(pub_name) in keys:
            used[pub_name] = db.scalar(select(func.count(Series.id)).where(Series.publisher_id == pub_id)) or 0
    if not used or entry.name in used:
        return entry.name
    return sorted(used.items(), key=lambda x: (-x[1], x[0]))[0][0]


def book_like(db: Session, comic: Comic) -> bool:
    """A comic whose publisher is a book publisher's (``canonical(book=True)``): a Books library's, or a
    Dump file proposed for a Books library (no proposal yet: an e-book file other than a PDF)."""
    from ..models import Library

    lib = comic.library
    if lib is None:
        return False
    if not lib.is_dump:
        return lib.kind == KIND_BOOK
    target = db.scalar(select(Library.kind).join(OrganizeItem, OrganizeItem.library_id == Library.id)
                       .where(OrganizeItem.comic_id == comic.id).limit(1))
    if target:
        return target == KIND_BOOK
    from .books import BOOK_EXTS

    return (comic.file_ext or "").lower() in BOOK_EXTS - {".pdf"}


# --- cleaning a publisher name on input ---------------------------------------------------------------

_QUOTES = re.compile(r'["“”„«»]')
# where contact data starts: a street (ul. / al.), a postcode, a phone, an e-mail, a web address
_CONTACT = re.compile(
    r"(?:^|(?<=[\s,;:(]))(?:(?:ul|al)\.(?=\s|\w)|\d{2}-\d{3}\b|(?:tel|fax)\.?\s*:?\s*\+?\(?\d|e-?mail\b|www\.|https?://"
    r"|[\w.+-]+@[\w-]+\.\w)", re.I)
_EDGE = " ,;:-–—/|"
# a copyright notice instead of a name ("Copyright © Example Press 2010", "(c) 2015 by Example Press"): the years and
# the sign go; "Copyright Clearance Center" is a name
_NOTICE = re.compile(r"^\s*(?:copyright\s*(?:©|\(c\)|(?=(?:19|20)\d\d\b))|©|\(c\)\s)\s*", re.I)
_NOTICE_YEARS = r"(?:19|20)\d\d(?:\s?[-–,]\s?(?:19|20)\d\d)*"
_NOTICE_HEAD = re.compile(rf"^{_NOTICE_YEARS}[\s,]+(?:by\s+)?|^by\s+", re.I)
_NOTICE_TAIL = re.compile(rf"[\s,]+{_NOTICE_YEARS}\.?\s*$")


def _no_notice(text: str) -> str:
    m = _NOTICE.match(text)
    if not m:
        return text
    rest = _NOTICE_TAIL.sub("", _NOTICE_HEAD.sub("", text[m.end():]))
    return rest if re.search(r"[^\W\d_]", rest) else text


def _brackets(text: str) -> str:
    """Brackets without their pair go ("Zqpress]"); a pair stays ("Helion (Sensus)")."""
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[int] = []
    drop: set[int] = set()
    for i, ch in enumerate(text):
        if ch in "([{":
            stack.append(i)
        elif ch in pairs:
            if stack and text[stack[-1]] == pairs[ch]:
                stack.pop()
            else:
                drop.add(i)
    drop.update(stack)
    out = "".join(ch for i, ch in enumerate(text) if i not in drop)
    return re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", "", out)


def clean_name(name: str | None) -> str | None:
    """A publisher name as a book's metadata or a catalogue gives it, cleaned: no quotes or stray
    brackets, nothing from the address or contact data on ("ZQBOOKS S.A., ul. Przykładowa 1, 00-000 MIASTO, tel.: ..."
    -> "ZQBOOKS"), no legal form at the end (S.A., sp. z o.o., Ltd, Inc., ...), single spaces. Only contact data:
    "" . "Wydawnictwo" / "Dom Wydawniczy" stay (they only count when names are matched: ``publisher_names``).
    E.g. "ZQBOOKS SA" -> "Zqbooks": a name in capitals that lost a legal form or contact data
    is calmed too ("ZQPRESS S.A., ul. ..." -> "Zqpress", ``calm``); one that came clean stays ("ZQBOOKS", "HELION")."""
    if name is None:
        return None
    for _ in range(3):  # 0.90: HTML entities of a catalogue ("Simon &amp; Schuster"), also escaped twice
        plain = html.unescape(name)
        if plain == name:
            break
        name = plain
    text = " ".join(_brackets(_QUOTES.sub(" ", _no_notice(name[:4 * MAX_NAME]))).split())[:MAX_NAME]
    contact = _CONTACT.search(text)
    if contact:
        text = text[:contact.start()]
    text = text.strip(_EDGE)
    whole = text
    text = tidy(text)  # places of publication, "imprint of", a second publisher (publisher_places)
    text = strip_legal(text)  # "Inc." alone, "Smith & Co." keep their word (publisher_list.LEGAL)
    if text and (contact is not None or text != " ".join(whole.split())) and all_caps(text):
        text = calm(text)
    return text


def all_caps(name: str) -> bool:
    letters = [ch for ch in name if ch.isalpha()]
    return bool(letters) and all(ch.isupper() for ch in letters)


_WORD_RE = re.compile(r"[^\W\d_]+")


def shouty(name: str) -> bool:
    """A word of 4+ letters in capitals ("HELION", "Wydawnictwo NASZA KSIĘGARNIA"); "W.A.B.", "MAG" are no shouting."""
    return any(len(w) >= 4 and w.isupper() for w in _WORD_RE.findall(name or ""))


def calm(name: str) -> str:
    """The shouted words written as names ("HELION" -> "Helion", "Dom Wydawniczy REBIS" -> "Dom Wydawniczy Rebis")."""
    return _WORD_RE.sub(lambda m: m.group(0).capitalize() if len(m.group(0)) >= 4 and m.group(0).isupper()
                        else m.group(0), name)


def _folder(name: str) -> str:
    from .organizer import safe_folder

    return safe_folder(name)


def _move_folder(db: Session, comic: Comic, new_top: str, moves: list) -> bool:
    """Moves a library comic from <library>/<publisher folder>/rest to <library>/<new_top>/rest. False: left.
    The move is added to ``moves`` (original, new place, stamp) for safe_move.commit_or_move_back."""
    from .. import iostats
    from . import safe_move

    src = Path(comic.path)
    try:
        rel = src.relative_to(comic.library.path)
    except ValueError:
        return False
    if len(rel.parts) < 2 or rel.parts[0] == new_top or not src.exists():
        return False
    dest = Path(comic.library.path, new_top, *rel.parts[1:])
    if safe_move.same_entry(src, dest):  # "MARVEL" and "Marvel" are one folder here (a disk that ignores case): the
        return False  # file stays; Tidy up spells a folder anew when all its files agree
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, dest, db=db)  # never over a file that took the name meanwhile
    safe_move.move_sidecar(src, dest)
    iostats.record("file_move")
    comic.path, comic.file_name = str(dest), dest.name
    moves.append((src, dest, before))
    _remove_empty(src.parent, Path(comic.library.path))
    return True


def _remove_empty(folder: Path, root: Path) -> None:
    from .folders import prune_empty

    prune_empty(folder, root)

def merge(db: Session, target: str, sources: list[str], progress=None) -> dict:
    """A source of the target's key in another spelling ("MARVEL" into "Marvel") is merged by its exact
    spelling (``spellings``): its comics, Dump proposals and Publisher row; other spellings of the key stay.
    A file that cannot be moved stays in its folder ("failed"), its comic gets the name all the same, and the merge
    goes on: "Tidy up folders" proposes the move again. A comic whose file is away now (its disk, the trash) gets the
    name and nothing else. Each comic is asked for again when its turn comes: a publisher the user set meanwhile stays."""
    from ..settings_store import get_setting, set_setting
    from .library import get_or_create_publisher, locked_fields, save_sidecar
    from .organizer import refresh_destination

    target = (target or "").strip()
    if not target:
        raise ValueError("Choose the name to keep")
    tkey = series_key(target)
    names = {s.strip() for s in sources if s and s.strip()} - {target}
    keys = {series_key(s) for s in names} - {tkey}
    spellings = {s for s in names if series_key(s) == tkey}
    if not keys and not spellings:
        raise ValueError("Choose at least one other publisher")

    def merged(name: str | None) -> bool:
        return bool(name) and (series_key(name) in keys or name.strip() in spellings)

    aliases = dict(get_setting(db, ALIASES) or {})
    for k, v in list(aliases.items()):  # an older merge into one of the sources now ends at the target
        if isinstance(v, str) and merged(v):
            aliases[k] = target
    aliases.update({k: target for k in keys})
    aliases.pop(tkey, None)  # never the key to itself: the target's own spellings are SPELLINGS
    set_setting(db, ALIASES, aliases)
    # the exact spellings merged: older ones that ended at a source end at the target; the target itself and
    # spellings of a key merged away now (its alias covers them) are no entry
    known = {k: (target if merged(v) else v) for k, v in merged_spellings(db).items()
             if k != target and series_key(k) not in keys}
    known.update({s: target for s in spellings})
    set_setting(db, SPELLINGS, known)

    target_folder = _folder(target)
    renamed = moved = failed = 0
    template = (get_setting(db, "folder_template") or "").strip()
    by_folder = template.startswith("{publisher}")
    # {comic: whether the user's lock was on its publisher before the merge, which the merge is meant to change}
    todo = {c.id: "publisher_name" in locked_fields(c)
            for c in db.scalars(select(Comic).where(Comic.publisher_name.is_not(None))) if merged(c.publisher_name)}
    from . import safe_move

    moves: list = []
    for i, (comic_id, was_locked) in enumerate(todo.items()):
        comic = db.get(Comic, comic_id, populate_existing=True)
        if comic is None:
            continue
        if progress:
            progress(i, len(todo), comic.file_name)
        if not merged(comic.publisher_name) or not was_locked and "publisher_name" in locked_fields(comic):
            continue
        old_folder = _folder(comic.publisher_name)
        comic.publisher_name = target
        renamed += 1
        if comic.missing:
            db.commit()
            continue
        lib = comic.library
        # 0.70: books by author; an in-place library: the names merge in the database only, no file moves
        if by_folder and lib is not None and not lib.is_dump and lib.kind != KIND_BOOK and not lib.in_place:
            try:
                rel_top = Path(comic.path).relative_to(lib.path).parts[0]
            except (ValueError, IndexError):
                rel_top = None
            try:
                if rel_top == old_folder != target_folder and _move_folder(db, comic, target_folder, moves):
                    moved += 1
            except OSError as exc:
                log.warning("Publisher merge: %s stays in its folder, it cannot be moved: %s", comic.path, exc)
                failed += 1
        # file by file: a stop halfway leaves every moved file where the database says; a failed commit puts the
        # file back (verified, never over another file)
        safe_move.commit_or_move_back(db, moves)
        for src, dest, _before in moves:  # 0.46: committed, so the file stays there
            audit.record("publisher merge", comic.id, dest.name, src, dest, publisher=target)
        moves.clear()
        save_sidecar(db, comic)  # after the commit: a failure here never leaves a moved file with its old path

    for item in db.scalars(select(OrganizeItem).where(OrganizeItem.publisher.is_not(None))):
        if merged(item.publisher):
            item.publisher = target
            refresh_destination(db, item)

    target_pub = db.scalar(select(Publisher).where(Publisher.name == target)) \
        or next((p for p in db.scalars(select(Publisher)) if p.name in spellings), None) \
        or get_or_create_publisher(db, target)
    if target_pub is not None and target_pub.name != target:
        target_pub.name = target  # "marvel" spelled as the user wants it
    gone = [p for p in db.scalars(select(Publisher)) if merged(p.name) and p.id != target_pub.id]
    for pub in gone:
        for series in db.scalars(select(Series).where(Series.publisher_id == pub.id)):
            series.publisher_id = target_pub.id
        db.delete(pub)
    db.commit()
    from .variants import follow_all

    follow_all(db)  # 0.29: variant covers follow their series into the kept publisher's folder
    log.info("Publishers %s merged into %s: %d comics, %d files moved", sorted(keys | spellings), target, renamed,
             moved)
    return {"comics": renamed, "moved": moved, "failed": failed, "publishers_removed": len(gone)}


def library_publisher_names(db: Session) -> list[dict]:
    """Every publisher name in use (comics, series, Dump proposals) with its comic count, for the merge dialog."""
    counts: dict[str, int] = {}
    for (name,) in db.execute(select(Comic.publisher_name).where(Comic.publisher_name.is_not(None),
                                                                 Comic.missing.is_(False))):
        counts[name] = counts.get(name, 0) + 1
    for name in db.scalars(select(Publisher.name)):
        counts.setdefault(name, 0)
    return sorted(({"name": n, "comics": c} for n, c in counts.items() if n and n.strip()),
                  key=lambda x: (-x["comics"], x["name"].lower()))



# 0.45: words a publisher's name may carry or not ("IDW" / "IDW Publishing", "Viz" / "Viz Media")
_SUFFIXES = ("comics", "comic", "publishing", "publications", "publication", "publishers", "publisher", "media",
             "entertainment", "press", "books", "inc", "llc", "ltd", "group")


def _bare(key: str) -> str:
    """A folded name without one trailing company word ("idwpublishing" -> "idw")."""
    for word in _SUFFIXES:
        if key.endswith(word) and len(key) > len(word) + 1:
            return key[: -len(word)]
    return key


def known_publishers(db: Session, limit: int | None = None) -> list[str]:
    """0.45: the publisher names the library's comics use (not the Dump), most used first."""
    from sqlalchemy import func

    from ..models import Library

    rows = db.execute(select(Comic.publisher_name, func.count(Comic.id))
                      .join(Library, Library.id == Comic.library_id)
                      .where(Comic.publisher_name.is_not(None), Comic.publisher_name != "", Comic.missing.is_(False),
                             Library.is_dump.is_(False))
                      .group_by(Comic.publisher_name).order_by(func.count(Comic.id).desc(), Comic.publisher_name)
                      .limit(limit)).all()
    return [name for name, _ in rows if name and name.strip()]


def match_existing(db: Session, name: str | None, known: list[str] | None = None) -> str | None:
    """0.45: a publisher name from an AI answer as the library writes it: the user's aliases (``canonical``), then
    a known name with the same folded spelling ("DC comics" -> "DC Comics"), then the one known name that differs
    only by a company word ("IDW Publishing" -> "IDW" when only "IDW" is known; the most used one when several
    are), else the name as given. ``known``: ``known_publishers`` (most used first)."""
    if not name or not name.strip():
        return name
    name = canonical(db, name)
    if not name:
        return None  # a placeholder, a self-publishing service or a shop (publisher_list)
    known = known_publishers(db) if known is None else known
    key = series_key(name)
    if not key:
        return name
    for other in known:
        if series_key(other) == key:
            return other
    bare = _bare(key)
    for other in known:  # most used first
        if _bare(series_key(other)) == bare:
            return other
    return name
