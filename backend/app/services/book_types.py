"""0.53: book types and the AI's tags for books (in the install language: services/book_tags.py).

**Book types.** A book's type comes from the admin's own list (the AI may fill it, but only with a name of that
list): the list is the setting ``book_types`` (Admin -> Libraries -> Book types: add, rename,
delete, order; default: the shipped list of the install language, ``settings_store.default_book_types``). A book has ONE type (``Comic.book_type``), kept on the book's own
row: its other formats and attachments are the same book and have none of their own (``target``). A user's
choice (comic editor, bulk edit) locks "book_type"; the AI fills only an empty, unlocked one and only with a name of
the list (``pick``: case and diacritics ignored); nothing fits = empty, never a new name. Renaming a type renames it
on its books; deleting one that books carry needs the admin's choice: move them to another type or clear it.
The type is kept in the sidecar ("book_type", only when set) so a rescan after a database loss keeps it.

**AI themes of books.** Themes such as Linux, Unix, Windows, Fantasy, Poradnik, Literatura faktu are added
automatically as GENRES (kind "genre"; until 1.3 they were tags, which name universes since 1.3): the AI's answer for a
book (``ai.suggest`` for books, the ``book_classify`` pass) and the catalogues' subjects (``isbn_lookup``) add up to
``MAX_AI_TAGS`` genres in the install language (proper names unchanged). ``add_ai_tags``: an existing tag or genre of
the same name (case, diacritics, spaces and hyphens ignored) is used as written there, a merged name gives the kept
name, a deleted (ignored) name is never added, the book never gets more than ``MAX_AI_TAGS`` genres from it and nothing
is ever removed. A book whose genres the user edited (lock "genres") gets none.
"""

import json
import logging
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, Comic, Library, Tag, comic_tags

log = logging.getLogger(__name__)

SETTING = "book_types"
LOCK = "book_type"
MAX_LEN = 64
MAX_TYPES = 50
MAX_AI_TAGS = 5  # genres a book gets from the AI or a catalogue
GENRE = "genre"  # 1.3: a book's themes are genres, not tags (tags name universes: services/universe_tags.py)
GENRE_LOCK = "genres"  # the user edited the item's genres (comic editor)
MAX_TAG_LEN = 40
IN_USE_HINT = 150  # tag names of Books the AI sees as "prefer these"


NOT_ON_LIST = "Not a book type of the list (Admin → Libraries → Book types)"
# the list's order is the admin's preference for the AI (Admin -> Libraries -> Book types orders
# it): a book that fits several types gets the earliest one. Every AI prompt that sends the list says so.
ORDER_RULE = ("book_types is in the owner's order of preference: when several types fit, choose the one that comes "
              "earliest in the list.")


class TypeInUse(ValueError):
    """Deleting a type that books carry: the admin chooses (move to another type or clear)."""

    def __init__(self, books: int):
        super().__init__(f"{books} books have this type: move them to another type or clear it")
        self.books = books


def fold(text: str | None) -> str:
    """Case, diacritics and runs of spaces/hyphens/underscores ignored ("Literatura Faktu" == "literatura-faktu",
    "Poradnik" == "PORADNIK", "Wiedźmin" == "wiedzmin")."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).replace("ł", "l").replace("Ł", "L")
    return " ".join(text.casefold().replace("-", " ").replace("_", " ").split())


def clean_name(name) -> str:
    """A type name as stored: one line, single spaces, at most MAX_LEN characters. ValueError when empty."""
    value = " ".join(str(name or "").split())[:MAX_LEN]
    if not value:
        raise ValueError("The name cannot be empty")
    return value


def type_list(db: Session) -> list[str]:
    from ..settings_store import get_setting

    value = get_setting(db, SETTING)
    out: list[str] = []
    seen: set[str] = set()
    for name in value if isinstance(value, list) else []:
        if isinstance(name, str) and name.strip() and fold(name) not in seen:
            seen.add(fold(name))
            out.append(" ".join(name.split())[:MAX_LEN])
    return out


def _save(db: Session, names: list[str]) -> None:
    from ..settings_store import set_setting

    set_setting(db, SETTING, names)


def pick(types: list[str], value) -> str | None:
    """The list's own spelling of ``value`` (case and diacritics ignored), or None when it is no type of the list."""
    if not isinstance(value, str) or not value.strip():
        return None
    key = fold(value)
    return next((t for t in types if fold(t) == key), None)


def book_libraries():
    return select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))


def books_query():
    """The books themselves (their own rows: no other format, no attachment) in Books libraries, not in the trash."""
    return select(Comic).where(Comic.library_id.in_(book_libraries()), Comic.book_id.is_(None),
                               Comic.file_role != "attachment", Comic.format != "attachment",
                               Comic.trashed.is_(False))


def books_in(db: Session, query):
    """``query`` with the ids of the Books libraries, which SQLite finds by their index (``db_statistics``)."""
    return query.where(Comic.library_id.in_(list(db.scalars(book_libraries()))))


def counts(db: Session) -> dict[str | None, int]:
    q = select(Comic.book_type, func.count()).where(Comic.id.in_(books_in(db, books_query()).with_only_columns(Comic.id)),
                                                    Comic.missing.is_(False)).group_by(Comic.book_type)
    return {name: n for name, n in db.execute(q).all()}


def listing(db: Session) -> dict:
    """The list in the admin's order with the number of books per type, plus books without a type."""
    per = counts(db)
    types = type_list(db)
    folded: dict[str, int] = {}
    for name, n in per.items():
        if name:
            folded[fold(name)] = folded.get(fold(name), 0) + n
    return {"types": [{"name": t, "books": folded.get(fold(t), 0)} for t in types],
            "untyped": per.get(None, 0) + per.get("", 0)}


def target(db: Session, comic: Comic) -> Comic:
    """The book's own row: a format or an attachment stands for its book."""
    if comic.book_id:
        book = db.get(Comic, comic.book_id)
        if book is not None:
            return book
    return comic


def _rows_of(db: Session, name: str) -> list[Comic]:
    key = fold(name)
    rows = db.scalars(select(Comic).where(Comic.book_type.is_not(None)))
    return [c for c in rows if fold(c.book_type) == key]


def add_type(db: Session, name) -> list[str]:
    name = clean_name(name)
    types = type_list(db)
    if pick(types, name):
        raise ValueError("This type is on the list already")
    if len(types) >= MAX_TYPES:
        raise ValueError(f"At most {MAX_TYPES} types")
    _save(db, types + [name])
    return types + [name]


def rename_type(db: Session, old: str, new) -> list[Comic]:
    """Renames a type on the list and on every book carrying it. Returns the books changed (the caller commits and
    rewrites their sidecars)."""
    types = type_list(db)
    current = pick(types, old)
    if current is None:
        raise LookupError("No such type")
    new = clean_name(new)
    other = pick([t for t in types if t != current], new)
    if other is not None:
        raise ValueError("This type is on the list already")
    _save(db, [new if t == current else t for t in types])
    changed = []
    for comic in _rows_of(db, current):
        if comic.book_type != new:
            comic.book_type = new
            changed.append(comic)
    return changed


def delete_type(db: Session, name: str, *, move_to: str | None = None, clear: bool = False) -> list[Comic]:
    """Takes a type off the list. Books carrying it: TypeInUse unless ``move_to`` (another type of the list) or
    ``clear``. Locks stay as they were. Returns the books changed."""
    types = type_list(db)
    current = pick(types, name)
    if current is None:
        raise LookupError("No such type")
    rows = _rows_of(db, current)
    live = [c for c in rows if not c.trashed]
    dest = None
    if move_to:
        dest = pick([t for t in types if t != current], move_to)
        if dest is None:
            raise ValueError("Move the books to another type of the list")
    elif live and not clear:
        raise TypeInUse(len(live))
    _save(db, [t for t in types if t != current])
    for comic in rows:
        comic.book_type = dest
    return rows


def reorder(db: Session, names: list[str]) -> list[str]:
    types = type_list(db)
    ordered = [pick(types, n) for n in names]
    if None in ordered or len(set(ordered)) != len(types):
        raise ValueError("The order must name every type once")
    _save(db, ordered)
    return ordered


def set_by_owner(db: Session, comic: Comic, value) -> Comic:
    """The user's type for the book of ``comic`` (empty = none): locked against the AI. ValueError for a name that
    is not on the list. Returns the book's row."""
    from .library import lock

    book = target(db, comic)
    if value in (None, ""):
        book.book_type = None
    else:
        chosen = pick(type_list(db), value)
        if chosen is None:
            raise ValueError(NOT_ON_LIST)
        book.book_type = chosen
    lock(book, LOCK)
    return book


def is_book_row(comic: Comic) -> bool:
    lib = comic.library
    return lib is not None and lib.kind == KIND_BOOK and not lib.is_dump and not comic.book_id \
        and comic.file_role != "attachment" and comic.format != "attachment"


# --- the AI's side ------------------------------------------------------------------------------------------

def tags_in_use(db: Session, limit: int = IN_USE_HINT) -> list[str]:
    """User tags and genres the Books libraries use, most used first: the names the AI should prefer."""
    rows = db.execute(select(Tag.name, func.count(comic_tags.c.comic_id))
                      .join(comic_tags, comic_tags.c.tag_id == Tag.id)
                      .join(Comic, Comic.id == comic_tags.c.comic_id)
                      .where(Comic.library_id.in_(book_libraries()), Tag.kind.in_(("tag", "genre")))
                      .group_by(Tag.id).order_by(func.count(comic_tags.c.comic_id).desc()).limit(limit)).all()
    out, seen = [], set()
    for name, _n in rows:
        if fold(name) not in seen:
            seen.add(fold(name))
            out.append(name)
    return out


def hints_for(comic: Comic) -> tuple[list[str], list[str]]:
    """(the admin's types, tags in use) for a book's AI question, read through the comic's session; ([], []) for
    an object without one (tests' stand-ins)."""
    from sqlalchemy.orm import object_session

    try:
        db = object_session(comic)
    except Exception:  # noqa: BLE001 - not a mapped object
        db = None
    if db is None:
        return [], []
    return type_list(db), tags_in_use(db)


def vocabulary(db: Session) -> dict[str, str]:
    """fold(name) -> the spelling of an existing tag (the most used one; user tags and genres before characters)."""
    rows = db.execute(select(Tag.kind, Tag.name, func.count(comic_tags.c.comic_id))
                      .outerjoin(comic_tags, comic_tags.c.tag_id == Tag.id).group_by(Tag.id)).all()
    rank = {"genre": 3, "tag": 2, "concept": 1}
    best: dict[str, tuple] = {}
    for kind, name, n in rows:
        key = fold(name)
        score = (n > 0, rank.get(kind, 0), n, name != name.lower())
        if key and (key not in best or score > best[key][0]):
            best[key] = (score, name)
    return {k: v[1] for k, v in best.items()}


def _shape(name: str) -> str:
    """A new tag's spelling: one line, the first letter upper case ("literatura faktu" -> "Literatura faktu",
    "linux" -> "Linux"); the rest as the AI wrote it."""
    name = " ".join(name.split())
    return name[:1].upper() + name[1:]


def add_ai_tags(db: Session, comic: Comic, names, *, vocab: dict[str, str] | None = None,
                ignored: set[str] | None = None, table: dict[str, str] | None = None) -> list[str]:
    """The AI's themes for a book, added as genres (see the module text). Returns the names added."""
    from .library import locked_fields
    from .tag_filter import junk_reason
    from .tag_merge import add_tag, aliases
    from .tags import ignored_keys, tag_key

    locked = locked_fields(comic)
    if GENRE_LOCK in locked or not isinstance(names, list):
        return []
    own = [t for t in comic.tags if t.kind == GENRE]
    room = MAX_AI_TAGS - len(own)
    if room <= 0:
        return []
    vocab = vocabulary(db) if vocab is None else vocab
    if ignored is None:
        ignored = ignored_keys(db)
    ignored_folds = {fold(k) for k in ignored}
    table = aliases(db, GENRE) if table is None else table
    have = {fold(t.name) for t in comic.tags}
    added: list[str] = []
    for raw in names:
        if len(added) >= room:
            break
        if not isinstance(raw, str):
            continue
        name = " ".join(raw.split())
        if not name or len(name) > MAX_TAG_LEN or len(name.split()) > 4 or junk_reason(name.lower(), "tag"):
            continue
        key = fold(name)
        if not key or key in have or key in ignored_folds or tag_key(name) in ignored:
            continue
        name = vocab.get(key) or _shape(name)
        if tag_key(name) in ignored or fold(name) in ignored_folds:
            continue
        tag = add_tag(db, comic, GENRE, name, table=table, same_kind=True)
        if tag is not None:
            have.add(fold(tag.name))
            added.append(tag.name)
    return added


def apply_ai_type(comic: Comic, value, types: list[str]) -> str | None:
    """The AI's type for a book: only a name of the list, only into an empty, unlocked type. Returns it when set."""
    from .library import locked_fields

    chosen = pick(types, value)
    if chosen is None or comic.book_type or LOCK in locked_fields(comic):
        return None
    comic.book_type = chosen
    return chosen


def wants(comic: Comic, types: list[str]) -> tuple[bool, bool]:
    """Whether the AI may still give this book a type / tags."""
    from .library import locked_fields

    locked = locked_fields(comic)
    want_type = bool(types) and not comic.book_type and LOCK not in locked
    want_tags = GENRE_LOCK not in locked and not has_themes(comic)
    return want_type, want_tags


def has_themes(comic: Comic) -> bool:
    """The book has its themes already: a genre, or (a book of an older version, not tidied yet) a tag that names no
    universe, which was the AI's or a catalogue's theme until 1.3. Such a book is not asked again."""
    from .universe_tags import is_universe

    return any(t.kind == GENRE or (t.kind == "tag" and not is_universe(t.name)) for t in comic.tags)


def sidecar_value(side: dict, types: list[str]) -> str | None:
    """The type a sidecar keeps, when it is still on the list."""
    return pick(types, side.get("book_type")) if isinstance(side, dict) else None


def describe(comic: Comic) -> dict:
    """What the classify question tells the AI about a book (database only, no file read)."""
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        creators = {}
    known = {
        "title": comic.title, "series": comic.series_name if comic.series_name != comic.title else None,
        "number": comic.number, "year": comic.year, "publisher": comic.publisher_name, "language": comic.language,
        "authors": (creators.get("author") or creators.get("writer") or [])[:4] if isinstance(creators, dict) else [],
        "description": (comic.summary or "")[:1500] or None, "tags": [t.name for t in comic.tags][:20],
        "isbn": comic.isbn,
    }
    return {"file_name": comic.file_name, **{k: v for k, v in known.items() if v not in (None, "", [])}}
