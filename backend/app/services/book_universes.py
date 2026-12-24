"""0.79: universes of books (books may also belong to a universe, e.g. the Witcher universe or the Metro universe).

A universe groups books across cycles and authors ("Uniwersum Metro 2033": Glukhovsky's Metro cycle, standalone
novels by other authors, anthologies). It lives on the book series (``Series.universe``, the same column the comic
series editor writes; a book series is a cycle, or the book's own title when it has none), so one value covers every
book of a cycle. Comic universes are untouched: this module only reads and writes Books libraries' series.

Who writes it:
* the user: the series editor (as for comics), the Dump card's "Universe" (``OrganizeItem.universe``, "universe" in
  ``edited_json``) on accept (``apply_dump``), and the admin bulk call (``set_for_series`` / Dump items);
* the book AI (``ai_fill`` -> ``apply_ai``): only a PROPOSAL (``Series.universe_ai``), only for a series without a
  universe, and only a known universe (``known``) or a new name given with high confidence (``NEW_MIN``).

Names are written in the spelling the library already uses (``canonical``: folded comparison), so the filter can
compare exactly. The "Universe" field suggests values: the edit fields list the library's
universes first, then ``BUILT_IN`` (well-known book universes, one spelling each, Polish names where Polish
editions use them); a typed name that folds to a built-in one takes the built-in spelling (``canonical``).

The other names of a built-in universe ("Discworld" / "Świat Dysku", "Gwiezdne wojny") are its spellings in the
shared list of universes (``universe_tags``): a proposal in one of them takes the name the library uses, else the
install's own (``proposed_name``); a name the user typed is only changed into its translation when another series of the
library has that one already. A name that so far is only proposed never decides how another one is spelled.
"""

from __future__ import annotations

from collections.abc import Callable, Collection

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, Comic, Library, OrganizeItem, Series
from . import universe_tags
from .dump_search import fold

MAX_LEN = 120
# a universe the library does not know yet is proposed only with this confidence of the whole AI answer
NEW_MIN = 0.9
PROMPT_LIMIT = 200

# well-known book universes offered after the library's own (``suggestions``). One spelling per universe,
# the name Polish editions use where there is one ("Wiedźmin", "Śródziemie", "Diuna"), else the brand as printed on
# the covers ("Star Wars", "Forgotten Realms"); no "Uniwersum" prefix, as the library writes "Metro 2033". Every
# name folds (``fold``) to its own key: tests/test_universe_suggest.py checks it.
BUILT_IN = (
    "Assassin's Creed",
    "BattleTech",
    "Cosmere",
    "Diablo",
    "Diuna",
    "Dragonlance",
    "Forgotten Realms",
    "Fundacja",
    "Halo",
    "Harry Potter",
    "Koło Czasu",
    "Malazańska Księga Poległych",
    "Mass Effect",
    "Metro 2033",
    "Mity Cthulhu",
    "Mroczna Wieża",
    "Narnia",
    "Obcy",
    "Pieśń Lodu i Ognia",
    "S.T.A.L.K.E.R.",
    "Star Trek",
    "Star Wars",
    "StarCraft",
    "Śródziemie",
    "Świat Dysku",
    "The Elder Scrolls",
    "The Expanse",
    "Warcraft",
    "Warhammer",
    "Warhammer 40,000",
    "Wiedźmin",
    "Ziemiomorze",
)


def clean(value) -> str | None:
    """One line, at most MAX_LEN characters; None for an empty value."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())[:MAX_LEN].strip()
    return text or None


def _book_series(db: Session, *, everything: bool = True):
    q = select(Series).join(Library, Library.id == Series.library_id).where(
        Library.kind == KIND_BOOK, Library.is_dump.is_(False))
    return q if everything else q.where(Library.enabled.is_(True))


def known(db: Session, *, proposals: bool = True, but: Collection[int] = (), but_items: Collection[int] = ()) -> list[str]:
    """The universes of book series (most series first), then the AI's pending proposals (``proposals``), then the
    ones typed on Dump cards: one spelling per folded name. Without the names the series ``but`` and the cards
    ``but_items`` have."""
    out: dict[str, str] = {}
    rows = db.execute(_book_series(db).with_only_columns(Series.universe, func.count())
                      .where(Series.universe.is_not(None), Series.id.not_in(but)).group_by(Series.universe)
                      .order_by(func.count().desc(), Series.universe)).all()
    names = [name for name, _ in rows]
    if proposals:
        names += list(db.scalars(_book_series(db).with_only_columns(Series.universe_ai)
                                 .where(Series.universe_ai.is_not(None)).distinct()))
    names += list(db.scalars(select(OrganizeItem.universe).where(
        OrganizeItem.universe.is_not(None), OrganizeItem.status != "applied", OrganizeItem.id.not_in(but_items)).distinct()))
    for name in names:
        name = clean(name)
        if name and fold(name) and fold(name) not in out:
            out[fold(name)] = name
    return list(out.values())


def suggestions(db: Session, *, everything: bool = True) -> list[str]:
    """What a book "Universe" field lists: the library's universes (``known``, its order; ``everything`` False:
    those of ``listing``), then the built-in ones it does not use yet (by name); one entry per folded name."""
    out = known(db) if everything else [row["name"] for row in listing(db, everything=False)]
    seen = {fold(name) for name in out}
    for name in sorted(BUILT_IN, key=fold):
        if fold(name) not in seen:
            seen.add(fold(name))
            out.append(name)
    return out


def _listed(name: str | None):
    """The built-in universe a whole name is a spelling of: its entry in the shared list; None: none."""
    entry = universe_tags.entry(name)
    return entry if entry is not None and any(universe_tags.entry(n) is entry for n in BUILT_IN) else None


def _same(a: str, b: str) -> bool:
    """Two names of one universe: folded alike, or spellings of one built-in universe."""
    return fold(a) == fold(b) or _listed(a) is not None and _listed(a) is _listed(b)


def _translations(name: str) -> set[str]:
    """The folded names of a built-in universe in the languages the list knows, without its sub-series and heroes."""
    entry = _listed(name)
    names = {fold(n) for n in (entry.name, entry.pl) if n} if entry is not None else set()
    return names if fold(name) in names else {fold(name)}


def canonical(db: Session, value, *, but: Collection[int] = (), but_items: Collection[int] = ()) -> str | None:
    """The library's spelling of a universe ("uniwersum metro 2033" -> "Uniwersum Metro 2033"; "Discworld" when the
    library writes "Świat Dysku"), else the built-in one ("wiedzmin" -> "Wiedźmin"), else the value. The series ``but``
    and the cards ``but_items``, which the name is written to, do not hold it back in another language."""
    name = clean(value)
    if name is None:
        return None
    key, same = fold(name), _translations(name)
    return next((k for k in known(db, proposals=False) if fold(k) == key), None) \
        or next((k for k in known(db, proposals=False, but=but, but_items=but_items) if fold(k) in same), None) \
        or next((k for k in BUILT_IN if fold(k) == key), None) or next((k for k in known(db) if fold(k) == key), name)


def proposed_name(db: Session, name: str) -> str:
    """How a universe the app proposes is written: as the library writes it, under any of its names, else a built-in
    one as this install names it, else as it was proposed before."""
    if used := next((k for k in known(db, proposals=False) if _same(k, name)), None):
        return used
    if entry := _listed(name):
        return universe_tags.display(entry)
    return next((k for k in known(db) if fold(k) == fold(name)), name)


def namer(db: Session) -> Callable[[str | None], str | None]:
    """A function for the series of a library: the universe the name of one says, as ``proposed_name`` writes it. The
    library's own universes are known by their whole name, those of several words also inside a longer one; the
    built-in ones as ``universe_tags.lookup`` finds them. None: it says none, or two."""
    own = {universe_tags.key(name): name for name in known(db, proposals=False)}
    names: dict[str, str] = {}

    def named(series_name: str | None) -> str | None:
        words, whole = universe_tags.words(series_name), universe_tags.whole_keys(series_name or "")
        found = [name for key, name in own.items() if key in whole or len(key) > 1 and any(
            words[i:i + len(key)] == key for i in range(len(words) - len(key) + 1))]
        found += [u.name for u in universe_tags.lookup(series_name) if _listed(u.name) is not None]
        written = {names.setdefault(name, proposed_name(db, name)) for name in found}
        return written.pop() if len(written) == 1 else None

    return named


def set_for_series(db: Session, series: Series, value, *, but: Collection[int] = ()) -> bool:
    """The user's universe for a series ("" / None removes it), or for each of ``but``; that choice settles the AI's
    proposal. True when something changed."""
    name = canonical(db, value, but=but or (series.id,))
    changed = series.universe != name or series.universe_ai is not None
    series.universe, series.universe_ai = name, None
    return changed


def apply_dump(db: Session, item: OrganizeItem, book: Comic, owner: bool) -> bool:
    """On accept into Books: the Dump card's universe goes to the book's series. The user's ("universe" edited)
    replaces another universe; one only followed from the frame fills an empty one only."""
    name = canonical(db, item.universe)
    series = db.get(Series, book.series_id) if book.series_id else None
    if name is None or series is None:
        return False
    if series.universe and not owner:
        return False
    if series.universe == name:
        return False
    series.universe, series.universe_ai = name, None
    return True


def apply_ai(db: Session, book: Comic, data: dict) -> str | None:
    """The book AI's ``universe`` as a proposal for the book's series: never when the series has a universe (the
    user's or the Dump's), a known universe in its spelling when the answer is sure enough for the AI fill
    (``ai_fill.MIN_CONFIDENCE``), a new one only with ``confidence`` >= NEW_MIN.
    Returns the proposal written."""
    name = clean(data.get("universe")) if isinstance(data, dict) else None
    series = db.get(Series, book.series_id) if book.series_id else None
    if name is None or series is None or series.universe:
        return None
    library = db.get(Library, series.library_id)
    if library is None or library.kind != KIND_BOOK or library.is_dump:
        return None
    from .ai_fill import MIN_CONFIDENCE

    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    match = proposed_name(db, name)
    if confidence < (MIN_CONFIDENCE if any(_same(k, match) for k in known(db)) else NEW_MIN):
        return None
    if series.universe_ai == match:
        return None
    series.universe_ai = match
    return match


def for_prompt(book: Comic) -> list[str]:
    """The universes the AI chooses from (read through the book's session; [] without one)."""
    from sqlalchemy.orm import object_session

    db = object_session(book)
    return known(db)[:PROMPT_LIMIT] if db is not None else []


def listing(db: Session, *, everything: bool = True) -> list[dict]:
    """The universes of the Books libraries with their number of series and books (the library filter), by name.
    ``everything`` False: without switched-off libraries."""
    series = list(db.scalars(_book_series(db, everything=everything).where(Series.universe.is_not(None))))
    books = dict(db.execute(select(Comic.series_id, func.count()).where(
        Comic.series_id.in_([s.id for s in series]), Comic.book_id.is_(None), Comic.trashed.is_(False),
        Comic.missing.is_(False), Comic.file_role != "attachment").group_by(Comic.series_id)).all()) if series else {}
    out: dict[str, dict] = {}
    for s in series:
        row = out.setdefault(s.universe, {"name": s.universe, "series": 0, "books": 0})
        row["series"] += 1
        row["books"] += books.get(s.id, 0)
    return sorted(out.values(), key=lambda r: fold(r["name"]))


def proposals(db: Session) -> list[dict]:
    """The AI's pending proposals (series without a universe), for the admin's list."""
    rows = db.scalars(_book_series(db).where(Series.universe_ai.is_not(None), Series.universe.is_(None))
                      .order_by(Series.universe_ai, Series.name))
    return [{"series_id": s.id, "series": s.name, "universe_ai": proposed_name(db, s.universe_ai)} for s in rows]
