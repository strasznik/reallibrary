"""Categories of video courses, the user's own list (like book types, services/book_types.py).

The list is the setting ``video_categories`` (Admin -> Libraries -> Video course categories: add, rename, delete,
order). A course has ONE category (``VideoCourse.category``). The user's choice (the Edit dialog, the Dump card)
locks "category", and a rescan never touches the column, so it stays like the typed title, author and description
(courses have no sidecar). Renaming a category renames it on its courses; deleting one that courses carry needs the
user's choice: move them to another category or clear it.

A category can be added in Videos when it does not exist yet, and the AI may pick a category itself and create
it when one is missing. Every category picker offers "+ New
category…" (``POST /admin/video-categories``, then picked). The AI ("AI description" in the Edit dialog, the only AI
path that may propose a NEW name; services/video_category_ai.py proposes names of the list only, for new
Dump courses and the user's batch, stored as proposals) picks a name of the list when one fits (``pick``:
case and diacritics ignored), else proposes a NEW short name (``ai_choice``: tidied by ``ai_name``, sentence case
unless a word is an acronym or has inner capitals, at most ``AI_MAX_LEN`` characters / ``AI_MAX_WORDS`` words). A new
name lands on the list only when the user saves the dialog with it (``owner_value(..., create=True)``): a proposal
the user discards never grows the list. Never over a locked category.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import VideoCourse
from .book_types import clean_name, fold, pick

__all__ = ["SETTING", "LOCK", "NOT_ON_LIST", "CategoryInUse", "category_list", "pick", "fold", "listing",
           "add_category", "rename_category", "delete_category", "reorder", "ai_pick"]

SETTING = "video_categories"
LOCK = "category"
MAX_LEN = 64
MAX_CATEGORIES = 50
AI_MAX_LEN = 40  # a new name from the AI: short ("Bazy danych", "DevOps", "Machine learning")
AI_MAX_WORDS = 4
NOT_ON_LIST = "Not a category of the list (Admin → Libraries → Video course categories)"
ORDER_RULE = ("categories are in the owner's order of preference: when several fit, choose the one that comes "
              "earliest in the list.")


class CategoryInUse(ValueError):
    """Deleting a category that courses carry: the user chooses (move to another category or clear)."""

    def __init__(self, courses: int):
        super().__init__(f"{courses} courses have this category: move them to another category or clear it")
        self.courses = courses


def category_list(db: Session) -> list[str]:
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


def listing(db: Session) -> dict:
    """The list in the user's order with the number of courses per category (0.90: the courses the library page
    lists), plus courses without one."""
    per: dict[str, int] = {}
    none = 0
    from .video_links import visible_courses

    # 0.90: the courses the library page lists (no Dump, nothing missing from disk, enabled libraries)
    visible = visible_courses(db, admin=False).with_only_columns(VideoCourse.id).scalar_subquery()
    q = (select(VideoCourse.category, func.count()).where(VideoCourse.id.in_(visible))
         .group_by(VideoCourse.category))
    for name, n in db.execute(q).all():
        if name:
            per[fold(name)] = per.get(fold(name), 0) + n
        else:
            none += n
    return {"categories": [{"name": c, "courses": per.get(fold(c), 0)} for c in category_list(db)],
            "uncategorized": none}


def _rows_of(db: Session, name: str) -> list[VideoCourse]:
    key = fold(name)
    return [c for c in db.scalars(select(VideoCourse).where(VideoCourse.category.is_not(None)))
            if fold(c.category) == key]


def add_category(db: Session, name) -> list[str]:
    name = clean_name(name)
    names = category_list(db)
    if pick(names, name):
        raise ValueError("This category is on the list already")
    if len(names) >= MAX_CATEGORIES:
        raise ValueError(f"At most {MAX_CATEGORIES} categories")
    _save(db, names + [name])
    return names + [name]


def rename_category(db: Session, old: str, new) -> list[VideoCourse]:
    """Renames a category on the list and on every course carrying it (trashed ones too, so a restore keeps it).
    Returns the courses changed; the caller commits."""
    names = category_list(db)
    current = pick(names, old)
    if current is None:
        raise LookupError("No such category")
    new = clean_name(new)
    if pick([n for n in names if n != current], new) is not None:
        raise ValueError("This category is on the list already")
    _save(db, [new if n == current else n for n in names])
    from . import video_category_ai

    video_category_ai.on_rename(db, current, new)  # the AI's proposals follow
    changed = []
    for c in _rows_of(db, current):
        if c.category != new:
            c.category = new
            changed.append(c)
    return changed


def delete_category(db: Session, name: str, *, move_to: str | None = None, clear: bool = False) -> list[VideoCourse]:
    """Takes a category off the list. Courses carrying it: CategoryInUse unless ``move_to`` (another category of the
    list) or ``clear``. Locks stay as they were (a cleared user's choice stays the user's: the AI does not refill it).
    Returns the courses changed."""
    names = category_list(db)
    current = pick(names, name)
    if current is None:
        raise LookupError("No such category")
    rows = _rows_of(db, current)
    live = [c for c in rows if not c.trashed]
    dest = None
    if move_to:
        dest = pick([n for n in names if n != current], move_to)
        if dest is None:
            raise ValueError("Move the courses to another category of the list")
    elif live and not clear:
        raise CategoryInUse(len(live))
    _save(db, [n for n in names if n != current])
    from . import video_category_ai

    video_category_ai.on_delete(db, current, dest)  # proposals follow the courses or are dropped
    for c in rows:
        c.category = dest
    return rows


def reorder(db: Session, names: list[str]) -> list[str]:
    current = category_list(db)
    ordered = [pick(current, n) for n in names]
    if None in ordered or len(set(ordered)) != len(current):
        raise ValueError("The order must name every category once")
    _save(db, ordered)
    return ordered


def owner_value(db: Session, value, *, create: bool = False) -> str | None:
    """What the user sent (Edit dialog, Dump card): "" / None = no category, else a name of the list in the list's
    spelling. ``create`` (the Edit dialog saved with the AI's new category): a name not on the list is
    added to it (the caller commits). ValueError(NOT_ON_LIST) for anything else, ValueError with the reason when
    it cannot be added (the 50-category limit)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    hit = pick(category_list(db), value)
    if hit is None:
        if not create:
            raise ValueError(NOT_ON_LIST)
        name = clean_name(value)
        add_category(db, name)
        return name
    return hit


def _acronym(word: str) -> bool:
    letters = [ch for ch in word if ch.isalpha()]
    return len(letters) >= 2 and all(ch.isupper() for ch in letters)


def _inner_caps(word: str) -> bool:
    return any(ch.isupper() for ch in word[1:])  # DevOps, JavaScript, iOS: a brand's own spelling


_NO_NAME = {"null", "none", "nil", "undefined", "unknown", "n/a", "uncategorized", "not applicable"}


def ai_name(value) -> str | None:
    """A new category name from the AI, tidied: one line, trimmed punctuation, sentence case (the first word's first
    letter up, other plain capitalised words down) unless a word is an acronym ("IT", "AWS") or has inner capitals
    ("DevOps"); None when empty, a word for "none" ("null", "unknown"), longer than AI_MAX_LEN characters or
    AI_MAX_WORDS words."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.replace("_", " ").split()).strip(" .,;:!?\"'“”„«»-")
    if not text or text.lower() in _NO_NAME or len(text) > AI_MAX_LEN or len(text.split()) > AI_MAX_WORDS:
        return None
    words = []
    for i, w in enumerate(text.split()):
        if _acronym(w) or _inner_caps(w):
            words.append(w)
        elif i == 0:
            words.append(w[:1].upper() + w[1:].lower())
        else:
            words.append(w.lower())
    return " ".join(words)[:MAX_LEN]


def ai_choice(db: Session, course: VideoCourse, value) -> tuple[str | None, bool]:
    """(name, new) for the AI's category of ``course``: a name of the list in its spelling (new False), else a tidy
    new name (new True; NOT added to the list here); (None, False) when the user chose the course's category (lock),
    the answer is empty or unusable, or the list is full."""
    from .videos import locked

    if LOCK in locked(course):
        return None, False
    names = category_list(db)
    hit = pick(names, value)
    if hit is not None:
        return hit, False
    name = ai_name(value)
    if name is None or len(names) >= MAX_CATEGORIES:
        return None, False
    return name, True


def ai_pick(db: Session, course: VideoCourse, value) -> str | None:
    """The AI's category for ``course``: a name of the list (its spelling) or None. Never when the user chose the
    course's category (lock "category"), never a name the list does not have."""
    from .videos import locked

    if LOCK in locked(course):
        return None
    return pick(category_list(db), value)
