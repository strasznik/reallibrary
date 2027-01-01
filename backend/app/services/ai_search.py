"""Natural-language search turned into the library's own filters (0.37).

"nieprzeczytane Batmany Snydera po 2011" -> series~Batman, writer Snyder, year >= 2011, status unread. The AI only
reads the sentence; the answer is checked against a whitelist (``FIELDS``: the ``/comics`` filters, values of the
right type and range, a publisher or tag only when the library has it) and the list is then the ordinary
``/comics`` query, so nothing new searches the library. The plain search stays the default and works without any
AI. This is the one AI call on the request path: a short timeout (setting ``ai_search_timeout``), a local
provider is skipped while an AI-lane job is running (it serves one request at a time and would make the search
wait minutes), and any failure returns ``None`` so the page falls back to the plain search with a short notice.
"""

import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import EDITABLE_FORMATS, FMT_ATTACHMENT, FMT_UNKNOWN, Job, Publisher

log = logging.getLogger(__name__)

STATUSES = ("unread", "reading", "read")
FORMATS = tuple(f for f in EDITABLE_FORMATS if f not in (FMT_ATTACHMENT, FMT_UNKNOWN))
LANGUAGES = ("en", "pl", "ja", "de", "fr", "es", "it")
TEXT_FIELDS = ("text", "series", "writer", "artist", "publisher", "tag")
FIELDS = (*TEXT_FIELDS, "year_from", "year_to", "status", "format", "language")
DEFAULT_TIMEOUT = 20  # seconds: past this the page shows the plain search
MAX_QUERY = 200
BUSY = "The AI is busy with a background job: showing the plain search"
NO_ANSWER = "The AI did not answer in time or is unavailable: showing the plain search"
UNREADABLE = "The AI could not read this search: showing the plain search"
NO_AI = "AI is not configured (Admin → Metadata and AI)"
NOTHING = "The AI found no filters in this search: showing the plain search"


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(FIELDS),
    "properties": {
        "text": _nullable({"type": "string", "description": "Words of the search that are no filter (e.g. a "
                           "title), else null"}),
        "series": _nullable({"type": "string", "description": "Part of a series name, in its base form"}),
        "writer": _nullable({"type": "string", "description": "A writer's or author's name as given"}),
        "artist": _nullable({"type": "string", "description": "An artist's name, only when the search says artist"}),
        "publisher": _nullable({"type": "string"}),
        "tag": _nullable({"type": "string", "description": "A character, team or genre that is not the series"}),
        "year_from": _nullable({"type": "integer"}),
        "year_to": _nullable({"type": "integer"}),
        "status": _nullable({"type": "string", "enum": list(STATUSES)}),
        "format": _nullable({"type": "string", "enum": list(FORMATS)}),
        "language": _nullable({"type": "string", "enum": list(LANGUAGES)}),
    },
}

SYSTEM = (
    "You turn a search typed into a private comic, manga and book library into filters. The search may be "
    "Polish or English. Fill only what the search asks for; everything else null; never add a filter the search "
    "does not mention. Names go back to their base form (Polish 'Batmany' -> 'Batman', 'Snydera' -> 'Snyder', "
    "'Gaimana' -> 'Gaiman'). A person is the writer unless the search says artist ('rysownik', 'rysunki', "
    "'art by'). Years: 'po 2011', 'od 2011', 'after/since 2011' -> year_from 2011; 'przed 2000', 'before 2000' -> "
    "year_to 1999; 'z 2011', 'in 2011' -> both 2011; 'lata 90.' / 'the 90s' -> 1990..1999. Reading status: "
    "'nieprzeczytane'/'unread' -> unread, 'w trakcie'/'zaczęte'/'in progress' -> reading, "
    "'przeczytane'/'read' -> read. Formats: issue (zeszyt), one_shot, annual, tpb (wydanie zbiorcze), omnibus, manga "
    "(tomik mangi), book (książka). Language of the comics only when the search names it ('po polsku', "
    "'in English' -> pl, en). Answer with JSON matching the schema."
)


def _text(value, limit: int = 100) -> str | None:
    if not isinstance(value, str):
        return None
    value = re.sub(r"[\x00-\x1f\x7f%_]", " ", value)
    value = " ".join(value.split())[:limit]
    return value or None


def _year(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        year = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return year if 1900 <= year <= 2100 else None


def clean(db: Session, data, query: str) -> dict:
    """Only whitelisted filters with valid values. A publisher maps to the library's publisher of that name
    (none: dropped); a tag is kept only when such a tag exists (else it would empty the list)."""
    from .tags import tags_named

    data = data if isinstance(data, dict) else {}
    out: dict = {}
    for key in TEXT_FIELDS:
        value = _text(data.get(key))
        if value:
            out[key] = value
    for key in ("year_from", "year_to"):
        value = _year(data.get(key))
        if value is not None:
            out[key] = value
    if "year_from" in out and "year_to" in out and out["year_from"] > out["year_to"]:
        out["year_from"], out["year_to"] = out["year_to"], out["year_from"]
    for key, allowed in (("status", STATUSES), ("format", FORMATS), ("language", LANGUAGES)):
        if data.get(key) in allowed:
            out[key] = data[key]
    if "publisher" in out:
        from .publishers import known_publishers, match_existing

        # 0.45: "DC" finds "DC Comics": the user's aliases, then the folded name, then without a company word
        rows = {p.name: p for p in db.scalars(select(Publisher))}
        used = [n for n in known_publishers(db) if n in rows]
        name = match_existing(db, out.pop("publisher"), used + sorted(set(rows) - set(used)))
        match = rows.get(name) or next((p for p in rows.values() if p.name.casefold() == (name or "").casefold()),
                                       None)
        if match is not None:
            out["publisher_id"], out["publisher"] = match.id, match.name
    if "tag" in out and not tags_named(db, out["tag"]):
        del out["tag"]
    if out.get("text") and out["text"].casefold() == query.strip().casefold() and len(out) == 1:
        return {}  # the AI only echoed the search: that is the plain search
    return out


def _ai_lane_busy(db: Session) -> bool:
    from ..jobs import AI_LANE

    return db.scalar(select(Job.id).where(Job.type.in_(AI_LANE), Job.status == "running").limit(1)) is not None


def chain_for(db: Session, provider: str | None, lang: str | None) -> tuple[list[dict], str | None]:
    """The providers to ask with the short timeout, or ([], why not)."""
    from .. import settings_store
    from .ai import AIError

    try:
        chain = settings_store.provider_chain(db, provider, lang)
    except AIError as exc:
        return [], str(exc)
    if _ai_lane_busy(db):
        chain = [s for s in chain if s.get("ai_provider") != "local"]
        if not chain:
            return [], BUSY
    try:
        timeout = float(settings_store.get_setting(db, "ai_search_timeout") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(3.0, min(timeout, 120.0))
    return [s | {"_timeout": timeout, "ai_send_cover": False} for s in chain], None


def ask(settings: dict, query: str) -> dict:
    from .ai import _ask

    return _ask(settings, "Search: " + query, None, SYSTEM, SCHEMA)


def parse(db: Session, query: str, provider: str | None = None, lang: str | None = None) -> dict:
    """{filters, notice, provider}: ``filters`` None means "use the plain search" (``notice`` says why)."""
    from .ai import AIError, ProviderUnavailable, with_fallback

    query = " ".join((query or "").split())[:MAX_QUERY]
    if not query:
        return {"filters": None, "notice": NOTHING, "provider": None}
    chain, why = chain_for(db, provider, lang)
    if not chain:
        return {"filters": None, "notice": why or NO_AI, "provider": None}
    db.commit()  # nothing of this request stays open while the model answers
    try:
        data, used = with_fallback(chain, lambda s: ask(s, query), job="manual:search")
    except ProviderUnavailable as exc:
        log.info("AI search fell back to the plain search: %s", exc)
        return {"filters": None, "notice": NO_ANSWER, "provider": None}
    except AIError as exc:
        log.info("AI search answer not usable: %s", exc)
        return {"filters": None, "notice": UNREADABLE, "provider": None}
    filters = clean(db, data, query)
    if not filters:
        return {"filters": None, "notice": NOTHING, "provider": used.get("_provider_label")}
    return {"filters": filters, "notice": None, "provider": used.get("_provider_label")}
