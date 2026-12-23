"""Creative runs: one writer's run that the publisher numbered as several volumes is ONE series, once confirmed.

"A series is a run" (services/run_match.py) keeps "Example Hero (2011)" #1-36 and "Example Hero (2014)" #1-18 apart:
two volumes, two numberings. When both are one writer's continuous run ("Example Hero by Ann Writer": the 2011
volume, then the 2014 volume, and every edition that collects them), the library keeps them as one series, each
single issue under its volume's year ("2011 #1", "2014 #1").

Runs are never joined because their years are close. A pair of volumes becomes one creative run only when it is
confirmed:

* **ComicVine**: both volumes' single issues are matched to ComicVine, the second volume began right after the
  first one's last issue, and the matched issues on both sides are by the same main writer (the credits ComicVine
  gave). Read from the database only: no request is made.
* **the AI**: asked one precise question per pair, only when the user starts the series report with "ask the AI"
  (never in the background), through the install's own providers and usage accounting; a provider that may search
  the web checks when its first answer is not sure. Only a "yes" with high confidence confirms. Every answer is
  remembered per pair (``SETTING``), so a pair is asked once.
* **the user**: accepting an unconfirmed group in the series report.

A creative series is marked by ``Series.creative_json`` ({"volumes": [2011, 2014], "writer": ..., "source": ...}).
Inside it the volume's start year is the comic's own ``Comic.volume``: the reading order, "next", the duplicate
detection and the issue coverage already tell numberings apart by it.
"""

from __future__ import annotations

import json
import logging
from collections import Counter

from sqlalchemy.orm import Session

from ..models import Series, utcnow

log = logging.getLogger(__name__)

SETTING = "_creative_runs"  # {pair key: {"same": bool | None, "confidence": str, "notes": str, "by": str, "at": iso}}
MAX_QUESTIONS = 40  # per report: the rest waits for the next one (answers are remembered)
MAIN_SHARE = 0.6  # of a volume's credited files carry its main writer
NEXT_WITHIN = 1  # years between the first volume's last issue and the next volume's start
SYSTEM = (
    "You help catalogue a private comic collection. A publisher often renumbers a title in the middle of one "
    "writer's run: the same writer continues the same story under a new volume with issue numbers starting again "
    "at #1. You are asked about two such volumes of one title. Answer same_run true only when the second volume "
    "directly continues the first one's creative run (the same main writer carried on, a relaunch or renumbering, "
    "not a new creative team and not a different series that shares the name); false when it is another run; null "
    "when you cannot tell. confidence: high only when you know these exact volumes; medium or low otherwise. Never "
    "guess. Answer with JSON matching the schema."
)


def volumes_of(series: Series | None) -> list[int]:
    """The volume start years of a creative series ([] for any other series)."""
    data = creative(series)
    return sorted(int(v) for v in data.get("volumes") or [] if isinstance(v, int))


def creative(series: Series | None) -> dict:
    try:
        data = json.loads(series.creative_json) if series is not None and series.creative_json else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def volume_year(value) -> int | None:
    """``Comic.volume`` when it is a volume's start year (ComicInfo also stores "1", "2", "3" there)."""
    return value if isinstance(value, int) and 1930 <= value <= 2100 else None


def volume_for(volumes: list[int], year: int | None, own: int | None = None) -> int | None:
    """The volume of a creative series a file belongs to: the one its own volume year or a named run year names
    (a year off counts: sources differ by one), else the latest volume begun by ``year``."""
    for value in (own, year):
        if value in volumes:
            return value
    for value in (own,):
        near = [v for v in volumes if value is not None and abs(v - value) <= 1]
        if len(near) == 1:
            return near[0]
    begun = [v for v in volumes if year is not None and v <= year]
    return max(begun) if begun else (volumes[0] if volumes else None)


def pair_key(library_id: int, head: str, first: int, second: int, writer: str) -> str:
    return f"{library_id}|{head}|{first}|{second}|{writer}"


def main_writer(writer_sets) -> tuple[str | None, float, int]:
    """(the writer most files credit, the share of credited files that do, how many are credited)."""
    counts: Counter = Counter()
    credited = 0
    for writers in writer_sets:
        if writers:
            credited += 1
            counts.update(writers)
    if not counts:
        return None, 0.0, 0
    name, n = counts.most_common(1)[0]
    return name, n / credited, credited


def answers(db: Session) -> dict:
    from ..settings_store import get_setting

    data = get_setting(db, SETTING)
    return data if isinstance(data, dict) else {}


def confirmed_by_ai(answer: dict | None) -> bool:
    return bool(answer) and answer.get("same") is True and answer.get("confidence") == "high"


def schema() -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["same_run", "confidence", "notes"],
            "properties": {
                "same_run": {"type": ["boolean", "null"],
                             "description": "true: one continuous creative run; false: another run; null: unknown"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "notes": {"type": ["string", "null"], "description": "One sentence: what the answer is based on"},
            }}


class _Plan:
    """The web step (a provider that may search) runs only when the first answer is not a sure one."""

    @staticmethod
    def missing(answer) -> bool:
        return isinstance(answer, dict) and not (isinstance(answer.get("same_run"), bool)
                                                 and answer.get("confidence") == "high")

    @staticmethod
    def merge(first: dict, second: dict) -> tuple[dict, list[str]]:
        if isinstance(second, dict) and isinstance(second.get("same_run"), bool):
            return {**first, **{k: second.get(k) for k in ("same_run", "confidence", "notes")}}, ["same_run"]
        return dict(first), []


def question(pair: dict) -> str:
    """The one question about a pair of volumes (``pair``: title, writer, first / second: {year, issues})."""
    a, b = pair["first"], pair["second"]

    def held(v: dict) -> str:
        return f" (the collection holds #{v['issues']})" if v.get("issues") else ""

    return (f"Is \"{pair['title']}\" ({a['year']}){held(a)} by {pair['writer']} and \"{pair['title']}\" "
            f"({b['year']}){held(b)} by {pair['writer']} one continuous creative run of that writer, renumbered by "
            f"the publisher? Answer same_run (true / false / null) and confidence (high / medium / low).")


def ask(settings: dict, pair: dict) -> dict:
    from .ai import _ask_web

    return _ask_web(settings, question(pair), None, SYSTEM, schema(), _Plan())


def ask_pairs(db: Session, pairs: list[dict], ctx=None) -> dict:
    """Asks the AI about the pairs it has no answer for yet (at most ``MAX_QUESTIONS``) and remembers every answer.
    {"asked", "confirmed", "left", "stopped"}; nothing is asked without a switched-on provider."""
    from ..settings_store import set_setting
    from .ai import AIError, ProviderChain
    from .ai_fill import providers_for

    known = answers(db)
    todo = [p for p in pairs if p["key"] not in known]
    out = {"asked": 0, "confirmed": 0, "left": len(todo), "stopped": None}
    chain_settings = providers_for(db)
    if not todo:
        return out
    if not chain_settings:
        out["stopped"] = "No AI configured or switched on (Admin -> Metadata and AI)"
        return out
    db.commit()
    chain = ProviderChain(chain_settings)
    for n, pair in enumerate(todo[:MAX_QUESTIONS]):
        if ctx is not None:
            ctx.update(progress=n, total=min(len(todo), MAX_QUESTIONS),
                       message=f"Asking the AI: {pair['title']} ({pair['first']['year']} / {pair['second']['year']})")
        while True:
            settings = chain.settings
            try:
                data = ask(settings, pair)
                chain.ok()
                break
            except AIError as exc:
                action = chain.failed(exc)
                if action == "retry":
                    continue
                data = None
                if action == "stop" or chain.stopped:
                    out["stopped"] = chain.stop_message(exc)
                break
        if data is None:
            if out["stopped"]:
                break
            continue
        same = data.get("same_run") if isinstance(data.get("same_run"), bool) else None
        confidence = data.get("confidence") if data.get("confidence") in ("high", "medium", "low") else "low"
        known = answers(db)
        known[pair["key"]] = {"same": same, "confidence": confidence, "notes": (data.get("notes") or "")[:300],
                              "by": settings.get("_provider_name") or settings.get("ai_provider") or "ai",
                              "web": bool(data.get("_web")), "at": utcnow().isoformat()}
        set_setting(db, SETTING, known)
        db.commit()
        out["asked"] += 1
        out["left"] -= 1
        out["confirmed"] += confirmed_by_ai(known[pair["key"]])
    log.info("Creative runs: %d pairs asked, %d confirmed, %d left%s", out["asked"], out["confirmed"], out["left"],
             f" ({out['stopped']})" if out["stopped"] else "")
    return out


def mark(series: Series, volumes: list[int], writer: str, source: str, evidence: str | None = None) -> None:
    series.creative_json = json.dumps({"volumes": sorted(set(volumes)), "writer": writer, "source": source,
                                       "evidence": evidence}, ensure_ascii=False)
