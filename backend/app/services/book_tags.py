"""The language of the AI's book tags and the starter tags it prefers.

Book tags follow the install language (``app/install_language.py``): one install keeps one tag vocabulary, so the
Tags page never holds "Crime" next to "Kryminał" from two rules. Polish keeps the wording and rules of the
prompts as they were before the install language existed; English asks for English tags.

The AI is told to prefer, in this order, a tag the library already uses (``tags_in_use``), then a starter tag
(``starter_tags``: ``app/data/book_tags_<language>.json`` + the install's ``extra_book_tags``), and only then to
write a new one. Used by the book prompt of ``ai.suggest`` (``ai.book_prompt``), the ``book_classify`` question
(also for Dump books), the ISBN catalogue subjects (``isbn_lookup.subject_tags``) and the tag cleanup's
English-to-Polish rule (``tag_cleanup``, Polish installs only).
"""

from __future__ import annotations

from ..install_language import current

MAX_STARTER = 60  # starter tags sent in one prompt (shipped about 20 + the overlay)

# the sentence of the book prompt (ai.book_prompt) and of the book_classify question about the tags
_PROMPT_RULE = {
    "pl": ("'tags': at most 5 tags in Polish naming the genre and the main subjects (e.g. Fantasy, Poradnik, "
           "Literatura faktu, Kryminał, Programowanie); proper names of systems, places, people or works stay as "
           "they are (Linux, Unix, Windows, Python); prefer a name from tags_in_use when one means the same"),
    "en": ("'tags': at most 5 tags in English naming the genre and the main subjects (e.g. Fantasy, Self-help, "
           "Non-fiction, Crime, Programming); proper names of systems, places, people or works stay as they are "
           "(Linux, Unix, Windows, Python); prefer a name from tags_in_use when one means the same"),
}
_CLASSIFY_RULE = {
    "pl": ("'tags': at most 5 short tags in Polish naming the genre and the main subjects (e.g. Fantasy, Poradnik, "
           "Literatura faktu, Kryminał, Programowanie, Psychologia); proper names of systems, places, people or "
           "works stay as they are (Linux, Unix, Windows, Python, Wiedźmin); prefer a name from tags_in_use when one "
           "means the same"),
    "en": ("'tags': at most 5 short tags in English naming the genre and the main subjects (e.g. Fantasy, "
           "Self-help, Non-fiction, Crime, Programming, Psychology); proper names of systems, places, people or works "
           "stay as they are (Linux, Unix, Windows, Python, The Witcher); prefer a name from tags_in_use when one "
           "means the same"),
}
STARTER_RULE = ("; when none of tags_in_use fits, prefer a name from starter_tags, written as there, before writing a "
                "new tag")
_SCHEMA = {"pl": "At most 5 tags in Polish: genre and subjects", "en": "At most 5 tags in English: genre and subjects"}


def language() -> str:
    return current() if current() in _PROMPT_RULE else "en"


def starter_tags() -> list[str]:
    """The starter tags of the install language, the install's additions after the shipped ones."""
    from .data_lists import merged

    return list(merged(f"book_tags_{language()}"))[:MAX_STARTER]


def prompt_rule() -> str:
    """The tags sentence of the book prompt (``ai.book_prompt``), with the starter-tag preference."""
    return _PROMPT_RULE[language()] + STARTER_RULE + ". "


def classify_rule() -> str:
    """The tags sentence of the ``book_classify`` question."""
    return _CLASSIFY_RULE[language()] + STARTER_RULE + "; "


def schema_description(proper_names: bool = False) -> str:
    """The JSON schema's description of 'tags'."""
    return _SCHEMA[language()] + ("; proper names unchanged" if proper_names else "")


def polish() -> bool:
    """Book tags are kept in Polish (the tag cleanup turns English book tags into their Polish names)."""
    return language() == "pl"
