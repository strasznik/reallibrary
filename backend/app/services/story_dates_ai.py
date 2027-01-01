"""The job ``story_dates_ai``: asks the AI when the stories in the undated comics of a character were first published.

Only on an administrator's click, for the comics of the page he looks at that have no date or an estimate alone
(``story_dates.askable``), ``BATCH`` of them in one question. The answers are checked (``checked``) and stored as rows of
their own (``StoryDate``, source "ai"), below everything the library knows. "I do not know" is an answer too: a comic is
asked about once, and again only after its title or contents changed (``story_dates.mark``). A comic the AI left out of
its answer may be asked again. The providers are the administrator's own list, with their usage counted
(``ai.ProviderChain``); what was answered before a provider failed is kept. Database only."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Series, StoryDate, utcnow
from . import publication_order, story_dates
from .story_dates import AI, FIRST_YEAR

JOB = "story_dates_ai"
BATCH = 25
MOST_LABELS = 20


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["books"],
    "properties": {"books": {"type": "array", "description": "One entry for each book of the list", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "year", "month", "year_to", "month_to", "writer"],
        "properties": {
            "id": {"type": "integer", "description": "The book's id from the list"},
            "year": _nullable({"type": "integer", "description": "Year its first story was first published"}),
            "month": _nullable({"type": "integer", "description": "Month of it, 1-12"}),
            "year_to": _nullable({"type": "integer", "description": "Year its last story was first published"}),
            "month_to": _nullable({"type": "integer", "description": "Month of it, 1-12"}),
            "writer": _nullable({"type": "string", "description": "The writer of most of its stories"}),
        }}}},
}

SYSTEM = (
    "You are an expert on comics and manga. For each book of a private library say when the stories in it were FIRST "
    "published: for a collected edition the cover dates of the original issues it reprints, never the year of the edition "
    "or of its translation. 'edition_year' is the year this edition was printed; the stories are often much older. "
    "'run_started' is the year the collected series began, not the date of the issues listed. Back-up reprints (a first "
    "appearance at the end) do not count. Give the month only when you know it. Use null for whatever you are not sure "
    "of: a wrong year is worse than none. Answer for every id of the list, with JSON matching the schema."
)


def _told(row, start: int | None) -> dict:
    """What the AI is told about a comic."""
    told = {"id": row.id, "series": row.series_name, "line": row.edition_line, "title": row.title, "number": row.number,
            "format": row.format, "collects": story_dates.labels(row)[:MOST_LABELS], "run_started": start,
            "edition_year": story_dates.edition_year(row), "writers": list(story_dates.writers_of(row.creators_json))[:3],
            "publisher": row.publisher_name, "language": row.language}
    return {k: v for k, v in told.items() if v not in (None, "", [])}


def _whole(value, low: int, high: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high else None


def checked(answer: dict, row, since: int | None) -> dict:
    """The date and the writer of one entry of the answer, without what cannot be: a story is not younger than the edition
    that holds it nor older than the run it is from."""
    latest = story_dates.edition_year(row) or utcnow().year
    writer = answer.get("writer")
    out = {"year": _whole(answer.get("year"), FIRST_YEAR, latest), "month": None, "year_to": None, "month_to": None,
           "writer": (" ".join(writer.split())[:255] or None) if isinstance(writer, str) else None}
    if out["year"] is None or since and out["year"] < since - 1:
        return out | {"year": None}
    out["month"] = _whole(answer.get("month"), 1, 12)
    last = _whole(answer.get("year_to"), out["year"], latest)
    if last is not None:
        month = _whole(answer.get("month_to"), 1, 12)
        if last > out["year"] or not month or month >= (out["month"] or 1):
            out |= {"year_to": last, "month_to": month}
    return out


def undated(db: Session, name: str, kind: str, with_guests: bool) -> list[tuple[object, story_dates.Facts]]:
    """The comics of the page to ask about, as the page counts them."""
    plan, name = publication_order.find(db, name, kind)
    blocks, rest, more = publication_order._order(db, name, kind, plan, with_guests)
    items = {i.id: i for i in [i for _, items in blocks for i in items] + rest}
    return [(items[i].row, items[i].facts) for i in
            story_dates.askable([(i.row, i.facts) for i in items.values()], more["stored"])]


def run(db: Session, chain_settings: list[dict], todo: list[tuple], ctx=None) -> dict:
    """{"asked", "dated", "unknown", "failed", "stopped", "error"}"""
    from .. import jobs
    from .ai import AIError, ProviderChain, _ask

    chain = ProviderChain(chain_settings)
    starts = dict(db.execute(select(Series.id, Series.run_start).where(Series.run_start.is_not(None))).all())
    out = {"asked": 0, "dated": 0, "unknown": 0, "failed": 0, "stopped": None, "error": None}
    for n in range(0, len(todo), BATCH):
        if ctx is not None:
            ctx.update(progress=n, total=len(todo))
            jobs.yield_point(ctx, [row.id for row, _ in todo[n:]], db)
        batch = {row.id: (row, facts) for row, facts in todo[n:n + BATCH]}
        prompt = "When were the stories in these books first published?\n\n" + json.dumps(
            {"books": [_told(row, facts.since or starts.get(row.series_id)) for row, facts in batch.values()]},
            ensure_ascii=False, separators=(",", ":"))
        db.commit()  # no transaction stays open while the AI thinks
        answer = settings = None
        while answer is None:
            settings = chain.settings
            try:
                answer = _ask(settings, prompt, None, SYSTEM, SCHEMA)
                chain.ok()
            except AIError as exc:
                action = chain.failed(exc)
                if action == "retry":
                    continue
                out["error"] = chain.item_error(exc)
                if action == "stop" or chain.stopped:
                    out["stopped"] = chain.stop_message(exc)
                break
        if answer is None:
            out["failed"] += len(batch)
            if out["stopped"]:
                out["failed"] += len(todo) - n - len(batch)
                break
            continue
        books = answer.get("books") if isinstance(answer, dict) else None
        found = {b["id"]: b for b in books if isinstance(b, dict) and type(b.get("id")) is int and b["id"] in batch} \
            if isinstance(books, list) else {}
        by = str(settings.get("_provider_id") or settings.get("ai_provider") or "")[:64]

        def write(found=found, batch=batch, by=by):
            for comic_id, entry in found.items():
                row, facts = batch[comic_id]
                values = checked(entry, row, facts.since) | {"mark": story_dates.mark(row), "provider": by, "at": utcnow()}
                stored = db.get(StoryDate, (comic_id, AI))
                if stored is None:
                    if not _there(db, comic_id):
                        continue
                    stored = StoryDate(comic_id=comic_id, source=AI)
                    db.add(stored)
                for key, value in values.items():
                    setattr(stored, key, value)

        jobs.write_retrying(db, write)
        dated = sum(checked(b, batch[i][0], batch[i][1].since)["year"] is not None for i, b in found.items())
        out["asked"] += len(batch)
        out["dated"] += dated
        out["unknown"] += len(found) - dated
        out["failed"] += len(batch) - len(found)
    return out


def _there(db: Session, comic_id: int) -> bool:
    """The comic was not deleted while the AI thought."""
    from ..models import Comic

    return db.get(Comic, comic_id) is not None
