"""0.74: the language the AI writes a description in.

Setting ``description_language_mode``:

- ``"app"`` (default): the app's language, as before: automatic work (the AI fill, the bulk descriptions, series
  descriptions) writes in ``auto_ai_language``, the user's own buttons in the language of the page they use.
- ``"publication"``: every description of a comic, manga or book is written in that publication's language
  (``Comic.language``); a series' description in the language most of its items have. When an item's language is not
  known (none, or only the assumed default: ``language.known``), the model is asked for the publication's own language,
  which it tells in the same answer; a series without one, and a language not in ``LANGUAGES`` (the languages the app
  knows and a model writes reliably), get the app's language as above.

Only descriptions follow it: author notes stay in the app's language (an author is not one publication), descriptions
already written are never rewritten, ComicVine's texts are what ComicVine has. The language reaches the prompts as
the ``_language`` entry of a provider's settings (``settings_store.provider_chain``), which ``for_comic`` /
``for_series`` replace.
"""

from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

MODE = "description_language_mode"
MODES = ("app", "publication")
# code -> the language's name in a prompt; the languages the app detects and offers (frontend util.LANGUAGES)
LANGUAGES = {"en": "English", "pl": "Polish", "ja": "Japanese", "de": "German", "fr": "French", "es": "Spanish",
             "it": "Italian"}
# in the place of a language's name in a prompt ("Write the summary in ..."): the language is not known yet; {}: the app's
OWN_LANGUAGE = "the language the publication itself is written in ({} when you cannot tell)"
_ALIASES = {"eng": "en", "pol": "pl", "jpn": "ja", "jap": "ja", "ger": "de", "deu": "de", "fre": "fr", "fra": "fr",
            "spa": "es", "esp": "es", "ita": "it"}


def normalize(code: str | None) -> str | None:
    """"pl", "PL", "pl-PL", "pol" -> "pl"; None when it is no language of LANGUAGES."""
    if not code or not isinstance(code, str):
        return None
    head = code.strip().lower().replace("_", "-").split("-")[0]
    head = _ALIASES.get(head, head)
    return head if head in LANGUAGES else None


def publication_mode(db: Session) -> bool:
    from ..settings_store import get_setting

    return get_setting(db, MODE) == "publication"


def _with(settings: dict, code: str | None) -> dict:
    return settings | {"_language": LANGUAGES[code]} if code else settings


def for_comic(db: Session, settings: dict, comic) -> dict:
    """The provider settings for a description of ``comic``: its own language in "publication" mode (when it is not
    known, the one the model sees it is in), else ``settings`` unchanged (the app's language they already carry)."""
    from .language import known

    if comic is None or not publication_mode(db):
        return settings
    if not known(comic):
        return settings | {"_language": OWN_LANGUAGE.format(settings.get("_language", "English"))}
    return _with(settings, normalize(comic.language))


def series_language(db: Session, series_id: int) -> str | None:
    """The language most of a series' items have (library items, not trashed; ties: None)."""
    from ..models import Comic

    rows = db.execute(select(Comic.language, func.count()).where(Comic.series_id == series_id, Comic.trashed.is_(False),
                                                                  Comic.language.is_not(None))
                      .group_by(Comic.language)).all()
    counts: Counter = Counter()
    for code, n in rows:
        norm = normalize(code)
        if norm:
            counts[norm] += n
    top = counts.most_common(2)
    if not top or (len(top) > 1 and top[0][1] == top[1][1]):
        return None
    return top[0][0]


def for_series(db: Session, settings: dict, series_id: int | None) -> dict:
    """The provider settings for a series description: the series' majority language in "publication" mode."""
    if series_id is None or not publication_mode(db):
        return settings
    return _with(settings, series_language(db, series_id))
