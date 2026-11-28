"""Automatic tag suggestions: "Spider-Man/Deadpool" and "Deadpool & Cable" should both
show up under the "Deadpool" tag.

Vocabulary = existing character/team/user tags + simple series names. A comic gets
a suggestion when a vocabulary name appears in its series name or title (spelling
variants like "Spiderman" / "Spider-Man" match). Nothing is tagged until accepted.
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
    return len(key) >= 4 and key not in STOP and not key.isdigit()


def _nicer(a: str, b: str) -> bool:
    score = lambda n: (sum(ch.isupper() for ch in n), "-" in n)  # noqa: E731
    return score(a) > score(b)


def vocabulary(db: Session) -> dict[str, tuple[str, str]]:
    """key -> (display name, kind). Tags an admin deleted (`ignored_tags`) are left out."""
    from .tags import ignored_series_keys

    vocab: dict[str, tuple[str, str]] = {}
    for tag in db.scalars(select(Tag).where(Tag.kind.in_(["character", "team", "tag"]))):
        key = series_key(tag.name)
        if _usable(key):
            vocab.setdefault(key, (tag.name, tag.kind))
    dump_ids = select(Library.id).where(Library.is_dump.is_(True))
    for s in db.scalars(select(Series).where(Series.library_id.not_in(dump_ids))):
        if len(s.name.split()) <= 3 and not SEPARATORS.search(s.name) and not re.search(r"\d", s.name):
            key = series_key(s.name)
            if _usable(key):
                current = vocab.get(key)
                # prefer the nicest spelling: "Spider-Man" over "Spider man"
                if current is None or (current[1] == "character" and _nicer(s.name, current[0])):
                    vocab[key] = (s.name, current[1] if current else "character")
    for key in ignored_series_keys(db):
        vocab.pop(key, None)
    return vocab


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
        has = {series_key(t.name) for t in comic.tags}
        own_series = series_key(comic.series.name if comic.series else comic.series_name or "")
        for source, text in (("series", comic.series.name if comic.series else comic.series_name), ("title", comic.title)):
            if not text:
                continue
            for key in matches(text, vocab):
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
