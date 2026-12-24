"""Automatic tag suggestions: "Spider-Man/Deadpool" and "Deadpool & Cable" should both
show up under the "Deadpool" tag.

Vocabulary (1.3: tags are universes, services/universe_tags.py) = the universes of the shared list as this install
writes them + the tags the library uses as the user writes them (kind "tag", not a slug, not all lower case, on a
comic outside the Books libraries: a book's subjects are no universe). Until
1.3 every character, team and short series name was a candidate, which flooded the list with guest appearances. A
comic gets a suggestion when its series name or title names a universe the way the shared list reads names
(``universe_tags.find``: "Invincible" is a universe as a whole name, a plain word in "Invincible Iron Man") or holds one
of the library's own tags as whole words (``matches``; "Night Courier" / "nightcourier", with or without diacritics).
Nothing is tagged until accepted.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, load_only, selectinload

from ..models import Comic, Library, Series, Tag, TagSuggestion
from .filename_parser import series_key
from .tag_filter import words

# names that are words rather than characters/teams
STOP = {"comics", "comic", "annual", "special", "omnibus", "volume", "issue", "collection", "edition", "complete",
        "ultimate", "classic", "presents", "universe", "origins", "legends", "tales", "stories", "adventures",
        "chronicles", "saga", "book", "story", "world", "graphic", "novel", "deluxe", "absolute", "marvel", "image",
        "dark", "horse", "black", "white", "first", "last", "new", "all", "the", "and", "man", "woman", "girl", "boy"}
MAX_WORDS = 4  # words of a text that make up one of the library's own tags


def _usable(key: str) -> bool:
    from .tag_filter import generic_words

    return len(key) >= 4 and key not in STOP and not key.isdecimal() and key not in generic_words()


def _nicer(a: str, b: str) -> bool:
    score = lambda n: (sum(ch.isupper() for ch in n), "-" in n)  # noqa: E731
    return score(a) > score(b)


def vocabulary(db: Session) -> dict[str, tuple[str, str]]:
    """key -> (display name, kind "tag"): the shared list's universes and the library's own tags (see the module
    text). Tags an admin deleted (`ignored_tags`) are left out."""
    from .tags import ignored_series_keys
    from .universe_tags import display_names

    vocab: dict[str, tuple[str, str]] = {}
    for name in display_names():
        key = series_key(name)
        if _usable(key):
            vocab.setdefault(key, (name, "tag"))
    for spelling, name in _own_names(db):
        key = series_key(spelling)
        if _usable(key):
            vocab.setdefault(key, (name, "tag"))
    for key in ignored_series_keys(db):
        vocab.pop(key, None)
    return vocab


def _own_names(db: Session) -> list[tuple[str, str]]:
    """(spelling, tag name) of the library's own tags: each as it is written, then the names the user merged into a tag
    of theirs (they suggest that tag)."""
    from .library import own_tag_name, own_tags_query
    from .tag_merge import aliases

    names = [(name, name) for name in db.scalars(own_tags_query().distinct()) if own_tag_name(name)]
    in_use = {n.casefold() for n in db.scalars(select(Tag.name).where(Tag.kind == "tag").distinct()) if n}
    return names + [(member, target) for member, target in aliases(db).items()
                    if target and target.casefold() in in_use]


def own_words(db: Session, vocab: dict[str, tuple[str, str]]) -> dict[str, str]:
    """What ``matches`` looks for: {the words of an own name written together: its vocabulary key}, without the names
    of the shared list."""
    from . import universe_tags

    listed = {series_key(n) for n in universe_tags.display_names()}
    out: dict[str, str] = {}
    for spelling, _ in _own_names(db):
        key = series_key(spelling)
        if key in vocab and key not in listed:
            out.setdefault("".join(universe_tags.key(spelling)), key)
    return out


def found_in(text: str, vocab: dict[str, tuple[str, str]], own: dict[str, str]) -> set[str]:
    """Vocabulary keys a text names: the listed universes (their aliases too: "Kaczor Donald", "Peter Parker") and the
    library's own names (``own``: ``own_words``)."""
    from .universe_tags import find

    return {k for k in (series_key(n) for n in find(text)) if k in vocab} | {own[k] for k in matches(text, own)}


def matches(text: str, names) -> set[str]:
    """The ``names`` (each its words written together) found in a text as whole words or sequences of up to
    ``MAX_WORDS`` words."""
    tokens = words(text)
    found = {"".join(tokens[i:i + size]) for size in range(1, MAX_WORDS + 1) for i in range(len(tokens) - size + 1)}
    return {name for name in found if name in names}


def suggest(db: Session) -> int:
    vocab = vocabulary(db)
    if not vocab:
        return 0
    from .tag_merge import alias_of, aliases

    table = aliases(db)
    own = own_words(db, vocab)
    known = {tuple(row) for row in db.execute(select(TagSuggestion.tag_key, TagSuggestion.comic_id))}
    dump_ids = select(Library.id).where(Library.is_dump.is_(True))
    found: list[TagSuggestion] = []  # written at the end: no write lock while the names are compared
    # some rows at a time, without their long texts: a library's items are hundreds of megabytes at once
    comics = select(Comic).where(Comic.missing.is_(False), Comic.library_id.not_in(dump_ids)).options(
        load_only(Comic.title, Comic.series_name, Comic.series_id), selectinload(Comic.tags), joinedload(Comic.series))
    for comic in db.scalars(comics.execution_options(yield_per=500)):
        has = {series_key(t.name) for t in comic.tags if t.kind == "tag"}
        own_series = series_key(comic.series.name if comic.series else comic.series_name or "")
        for source, text in (("series", comic.series.name if comic.series else comic.series_name), ("title", comic.title)):
            if not text:
                continue
            for key in found_in(text, vocab, own):
                # "Deadpool" #1 needs no "Deadpool" tag — the series already says so
                if key in has or (key, comic.id) in known or key == own_series:
                    continue
                name, kind = vocab[key]
                if (target := alias_of(table, name)) is not None:  # 0.38: a merged name: suggest the kept tag
                    if series_key(target) in has:
                        continue
                    name = target
                found.append(TagSuggestion(tag_name=name, tag_key=key, tag_kind=kind, comic_id=comic.id, source=source))
                known.add((key, comic.id))
    db.add_all(found)
    db.commit()
    return len(found)
