"""ComicVine facts, checked by the AI: ComicVine knows writers, dates and characters but its
automatic match can pick the wrong book (a TPB "Vol. 2" taken for issue #2 of an older monthly); the AI judges
well and writes well but invents facts. Together, for a new library comic (job ai_fill):

1. ComicVine lists up to MAX_CANDIDATES series for the comic's series name (best scored first), each with its
   issue of the comic's number when it has one;
2. the AI sees the file (name, folder, year, format, pages, what is known, the cover) and the candidates, and
   names the one that IS this book, or none;
3. a confident pick is applied like an automatic ComicVine match (only empty fields, plus links, writers,
   characters; the series follows);
4. the AI writes the description from ComicVine's facts, in the chosen language.

No candidate, no confident pick, or no ComicVine key: the caller falls back to the AI alone (ai_fill.apply).

0.46: with ``metadata_order`` "ai_first" (default) the AI fills the comic first and this runs after it, only
for a comic the AI left a key field empty or was unsure about (``ai_fill.needs_comicvine``); step 3 then fills only
what the AI left empty, and step 4 runs only when the AI wrote no description. "comicvine_first": as above.
"""

import json
import logging

from sqlalchemy.orm import Session

from ..models import Comic
from .ai import AIError, _ask, _context, _cover_jpeg, _nullable, describe, sends_cover

log = logging.getLogger(__name__)

MAX_CANDIDATES = 4
MIN_PICK_CONFIDENCE = 0.6

PICK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["choice", "use_issue", "confidence", "reason"],
    "properties": {
        "choice": _nullable({"type": "string", "description": "The key of the candidate that is this book, or null"}),
        "use_issue": {"type": "boolean", "description": "True: the candidate's issue is this exact book; false: only "
                                                        "the series fits (e.g. the series lists no matching issue)"},
        "confidence": {"type": "number", "description": "0..1"},
        "reason": _nullable({"type": "string", "description": "One sentence"}),
    },
}

PICK_SYSTEM = (
    "You identify comics and manga of a private collection on ComicVine. You get one file and a few ComicVine "
    "candidates (series, each maybe with the issue of the file's number). Name the candidate that IS this book, "
    "or null when none is. Rules: a collected edition (TPB, omnibus, hardcover) is not a single issue of a monthly "
    "series: pick it only from a series that lists collected books, or pick the series without the issue; the "
    "issue's cover date must fit the file's year (a reprint or a later collection can be a few years later); the "
    "publisher and the series' start year must be plausible; a different edition or language is a different book. "
    "When unsure, answer null. Answer with JSON matching the schema."
)


def candidates(cv, comic: Comic) -> list[dict]:
    """Up to MAX_CANDIDATES ComicVine series for the comic, best scored first, each with the issue of its number."""
    from .comicvine import _name_score, score_volume

    series = (comic.series_name or "").strip()
    if not series:
        return []
    collected = comic.format in ("tpb", "omnibus", "story_arc")
    scored = sorted(
        ((score_volume(v, series=series, year=comic.year, publisher=comic.publisher_name, number=comic.number,
                       collected=collected, volumes=collected or comic.format == "manga"), v)
         for v in cv.search_volumes(series)),
        key=lambda t: -t[0],
    )
    out = []
    for _, v in scored:
        if _name_score(series, v.get("name") or "") < 0.6:
            continue
        cand = {
            "key": f"c{len(out) + 1}", "volume_id": v.get("id"), "series": v.get("name"),
            "start_year": v.get("start_year"), "publisher": (v.get("publisher") or {}).get("name"),
            "issues_in_series": v.get("count_of_issues"), "about": (v.get("deck") or "")[:300] or None,
        }
        if comic.number:
            hit = cv.find_issue(v["id"], comic.number)
            if hit:
                cand["issue"] = {"id": hit.get("id"), "number": hit.get("issue_number"), "title": hit.get("name"),
                                 "cover_date": hit.get("cover_date") or hit.get("store_date")}
        out.append(cand)
        if len(out) >= MAX_CANDIDATES:
            break
    return out


def pick(settings: dict, comic: Comic, cands: list[dict]) -> tuple[dict, bool] | None:
    """The AI's choice: (candidate, use its issue) or None."""
    if not cands:
        return None
    cover = _cover_jpeg(comic) if sends_cover(settings) else None  # 0.46: this provider's switch
    shown = [{k: v for k, v in c.items() if k != "volume_id"} for c in cands]
    prompt = ("Which candidate is this book?\n\nFile:\n" + _context(comic)
              + "\n\nComicVine candidates:\n" + json.dumps(shown, ensure_ascii=False, indent=1))
    data = _ask(settings, prompt, cover, PICK_SYSTEM, PICK_SCHEMA)
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    chosen = next((c for c in cands if c["key"] == data.get("choice")), None)
    if chosen is None or confidence < MIN_PICK_CONFIDENCE:
        return None
    use_issue = bool(data.get("use_issue")) and bool(chosen.get("issue"))
    log.info("AI picked %s for %s (%s, issue: %s): %s", chosen.get("series"), comic.file_name,
             chosen.get("start_year"), use_issue, data.get("reason"))
    return chosen, use_issue


def match(db: Session, cv, settings: dict, comic: Comic, still=None, overwrite: bool = False) -> bool:
    """Steps 1-4 for one comic. True when ComicVine's data was applied (the caller saves); False: nothing changed.
    ``still`` (0.46): asked right before ComicVine's facts are written and committed (the AI's pick and the
    ComicVine calls take a while): False = the comic moved, went to the trash or is missing meanwhile, nothing is
    written (the caller's ``jobs._still_at``). ``overwrite`` (0.46): "ComicVine first" with the setting
    ``cv_overwrite``: ComicVine's facts may replace those read from the file (never a locked field); else fill-only.
    The row is read again after each wait (``jobs._fresh``): what the user saved or locked meanwhile stays."""
    from .. import jobs
    from .comicvine import metadata_from_issue, metadata_from_volume
    from .library import apply_cv, comicvine_applies, locked_fields

    if not comicvine_applies(comic):  # books never go to ComicVine (0.28)
        return False
    chosen = pick(settings, comic, candidates(cv, comic))
    if chosen is None:
        return False
    cand, use_issue = chosen
    volume = cv.volume(cand["volume_id"])
    meta = (metadata_from_issue(cv.issue(cand["issue"]["id"]), volume) if use_issue
            else metadata_from_volume(volume))
    name = comic.file_name
    if (still is not None and not still()) or not jobs._fresh(db, comic):
        log.info("ComicVine match: %s moved or gone meanwhile; nothing written", name)
        return False
    had_summary = bool((comic.summary or "").strip())
    apply_cv(db, comic, meta, comic.library, overwrite=overwrite)  # default: only empty fields
    comic.meta_source = f"comicvine+ai:{settings.get('_provider_id', '')}"
    # Committed BEFORE the AI writes the description: apply_cv's flush takes SQLite's write lock, and a local
    # model takes longer than the 30 s busy timeout, so every other write (a Dump accept, the watcher, the Dump
    # proposals) failed with "database is locked" while it was writing.
    db.commit()
    if not had_summary and "summary" not in locked_fields(comic):
        from_cv = comic.summary  # ComicVine's text (or none), which the AI's replaces
        context = json.loads(_context(comic))
        series_texts = list(getattr(meta, "series_texts", None) or [])
        context["comicvine_facts"] = {"summary": meta.summary, "series_text": series_texts[0] if series_texts else None}
        try:
            text = describe(settings, context, "this comic (one issue or one collected edition), from the "
                                               "ComicVine facts given; do not copy them word for word")
        except AIError as exc:  # the ComicVine facts are in already: the comic stays matched, without a text
            log.warning("AI description failed for %s: %s", name, exc)
            text = None
        if text and jobs._fresh(db, comic) and comic.summary == from_cv and "summary" not in locked_fields(comic):
            comic.summary = text
    return True
