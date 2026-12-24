"""Automatic tag suggestions: "Spider-Man/Deadpool" and "Deadpool & Cable" should both
show up under the "Deadpool" tag.

Vocabulary (1.3: tags are universes, services/universe_tags.py) = the universes of the shared list as this install
writes them + the tags the library uses as the user writes them (kind "tag", not a slug, not all lower case, on a
comic outside the Books libraries: a book's subjects are no universe). Until
1.3 every character, team and short series name was a candidate, which flooded the list with guest appearances. A
comic gets a suggestion when a vocabulary name, or an alias of a listed universe, appears in its series name or
title (spelling variants like "Spiderman" / "Spider-Man" match). Nothing is tagged until accepted.
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Comic, Library, Series, Tag, TagSuggestion
from .filename_parser import series_key

# names that are words rather than characters/teams
STOP = {"comics", "comic", "annual", "special", "omnibus", "volume", "issue", "collection", "edition", "complete",
        "ultimate", "classic", "presents", "universe", "origins", "legends", "tales", "stories", "adventures",
        "chronicles", "saga", "book", "story", "world", "graphic", "novel", "deluxe", "absolute", "marvel", "image",
        "dark", "horse", "black", "white", "first", "last", "new", "all", "the", "and", "man", "woman", "girl", "boy"}
SEPARATORS = re.compile(r"\s*(?:/|&|\+|\bvs\.?\b|\bversus\b|\bmeets\b|\band\b|\bi\b|:|\s-\s)\s*", re.I)


def _tokens(text: str) -> list[str]:
    text = text.lower().replace("&", " ")
    return [t for t in re.split(r"[^0-9a-ząćęłńóśźż]+", text) if t]


def _usable(key: str) -> bool:
    from .tag_filter import generic_words

    return len(key) >= 4 and key not in STOP and not key.isdecimal() and key not in generic_words()


def _nicer(a: str, b: str) -> bool:
    score = lambda n: (sum(ch.isupper() for ch in n), "-" in n)  # noqa: E731
    return score(a) > score(b)


def vocabulary(db: Session) -> dict[str, tuple[str, str]]:
    """key -> (display name, kind "tag"): the shared list's universes and the library's own tags (see the module
    text). Tags an admin deleted (`ignored_tags`) are left out."""
    from .library import own_tag_name, own_tags_query
    from .tags import ignored_series_keys
    from .universe_tags import display_names

    vocab: dict[str, tuple[str, str]] = {}
    for name in display_names():
        key = series_key(name)
        if _usable(key):
            vocab.setdefault(key, (name, "tag"))
    for name in db.scalars(own_tags_query().distinct()):
        if not own_tag_name(name):
            continue
        key = series_key(name)
        if _usable(key):
            vocab.setdefault(key, (name, "tag"))
    from .tag_merge import aliases

    own = {n.casefold() for n in db.scalars(select(Tag.name).where(Tag.kind == "tag").distinct()) if n}
    for member, target in aliases(db).items():  # a name the user merged into a tag of theirs suggests that tag
        key = series_key(member)
        if target and target.casefold() in own and _usable(key):
            vocab.setdefault(key, (target, "tag"))
    for key in ignored_series_keys(db):
        vocab.pop(key, None)
    return vocab


def found_in(text: str, vocab: dict[str, tuple[str, str]]) -> set[str]:
    """Vocabulary keys a text names: the names themselves (``matches``) and the listed universes' aliases
    ("Kaczor Donald", "Peter Parker")."""
    from .universe_tags import find

    keys = matches(text, vocab)
    keys |= {k for k in (series_key(n) for n in find(text)) if k in vocab}
    return keys


def matches(text: str, vocab: dict[str, tuple[str, str]]) -> set[str]:
    """Vocabulary keys found in a text, as whole words or word sequences (1-4 words)."""
    found: set[str] = set()
    parts = [p for p in SEPARATORS.split(text) if p]
    for chunk in [text, *parts]:
        tokens = _tokens(chunk)
        for size in range(1, 5):
            for i in range(len(tokens) - size + 1):
                key = "".join(tokens[i:i + size])
                key = re.sub(r"^the", "", key) if size > 1 else key
                if key in vocab:
                    found.add(key)
    return found


def suggest(db: Session) -> int:
    vocab = vocabulary(db)
    if not vocab:
        return 0
    from .tag_merge import alias_of, aliases

    table = aliases(db)
    known = {(s.tag_key, s.comic_id) for s in db.scalars(select(TagSuggestion))}
    dump_ids = select(Library.id).where(Library.is_dump.is_(True))
    created = 0
    for comic in db.scalars(select(Comic).where(Comic.missing.is_(False), Comic.library_id.not_in(dump_ids))):
        has = {series_key(t.name) for t in comic.tags if t.kind == "tag"}
        own_series = series_key(comic.series.name if comic.series else comic.series_name or "")
        for source, text in (("series", comic.series.name if comic.series else comic.series_name), ("title", comic.title)):
            if not text:
                continue
            for key in found_in(text, vocab):
                # "Deadpool" #1 needs no "Deadpool" tag — the series already says so
                if key in has or (key, comic.id) in known or key == own_series:
                    continue
                name, kind = vocab[key]
                if (target := alias_of(table, name)) is not None:  # 0.38: a merged name: suggest the kept tag
                    if series_key(target) in has:
                        continue
                    name = target
                db.add(TagSuggestion(tag_name=name, tag_key=key, tag_kind=kind, comic_id=comic.id, source=source))
                known.add((key, comic.id))
                created += 1
    db.commit()
    return created
