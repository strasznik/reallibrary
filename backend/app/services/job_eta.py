"""0.39: how long a job runs and how long it will still take (the jobs dock, Admin -> Jobs).

* Running job with a total: the rate of its recent steps (``rate_eta``: back from the newest until
  ``RECENT_STEPS`` steps span ``MIN_SPAN_S``, at most ``WINDOW_S``; at least ``MIN_SAMPLES`` steps over ``MIN_SPAN_S``; a job's phases differ, so never the
  whole-run average while recent steps exist). Not enough steps yet: "estimating".
* Running job without a total, and queued jobs: the median duration of the last finished runs of the same type
  ("usually ~X"), or the median time per item x its items when the queued job names them (``history_stats``).
  Only runs that finished on their own count: no failed, interrupted or resumed (``retry_of``) runs.
* Queued job: "starts in ~Y" = what is left of the jobs ahead of it on its lane (``starts_in``), only when every
  one of them has an estimate.

Progress samples live in memory next to ``jobs._live`` (the database row is updated only at the end). The
history is one query, cached for ``HISTORY_TTL`` seconds: a poll adds no database work.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections import deque
from datetime import datetime

WINDOW_S = 300.0  # recent steps: the last five minutes,
RECENT_STEPS = 20  # and of them the last twenty (a new, faster phase shows within seconds)
MAX_SAMPLES = 3000  # per job; with THIN_S that is at least 150 s, however fast the job steps
THIN_S = 0.05  # at most one sample per 50 ms (0.39: 200+ steps a second filled 3000 samples in < 15 s)
SETTLE_S = 60.0  # this long of the recent phase decides on its own, even with fewer than RECENT_STEPS steps
MIN_SAMPLES = 3
MIN_SPAN_S = 15.0
MAX_ETA_S = 7 * 86400.0  # longer is no estimate worth showing
HISTORY_TTL = 300.0
HISTORY_RUNS = 20  # the last finished runs per type
HISTORY_ROWS = 3000  # newest finished jobs read per refresh
MIN_RUN_S = 0.5  # shorter runs (nothing to do) say nothing about a real run

_lock = threading.Lock()
_samples: dict[int, deque] = {}
_totals: dict[int, int] = {}
_history: tuple[float, dict] | None = None


# --- live progress ---------------------------------------------------------------------------------------------

def note(job_id: int, progress: int | None, total: int | None, now: float | None = None) -> None:
    """A progress update of a running job. A new total or a step back starts a new phase: its samples start anew."""
    now = time.monotonic() if now is None else now
    with _lock:
        samples = _samples.setdefault(job_id, deque(maxlen=MAX_SAMPLES))
        if total is not None and total != _totals.get(job_id):
            _totals[job_id] = total
            samples.clear()
        if progress is None:
            return
        if samples and progress < samples[-1][1]:
            samples.clear()
        if not samples or progress != samples[-1][1]:
            if len(samples) >= 2 and now - samples[-2][0] < THIN_S:
                samples[-1] = (now, progress)  # thinned by time: the newest progress, at its time
            else:
                samples.append((now, progress))


def forget(job_id: int) -> None:
    with _lock:
        _samples.pop(job_id, None)
        _totals.pop(job_id, None)


def samples_of(job_id: int) -> list[tuple[float, int]]:
    with _lock:
        return list(_samples.get(job_id, ()))


def rate_eta(samples: list[tuple[float, int]], progress: int, total: int, now: float) -> float | None:
    """Seconds left from the recent rate, or None (no total, too few steps, no progress, absurd).
    Recent = walking back from the newest sample until there are RECENT_STEPS steps AND they span MIN_SPAN_S
    (0.39: a job of 0.1 s per step needs ~150 steps for 15 s; a cap of 20 steps never got a rate), but
    or until MIN_SAMPLES steps span SETTLE_S (0.39: after a fast phase, the last minute of slow steps decides
    alone instead of being mixed with fast ones); a slow job uses its last few steps."""
    if not total or total <= 0:
        return None
    if progress >= total:
        return 0.0
    if len(samples) < MIN_SAMPLES:
        return None
    newest = samples[-1][0]
    start = 0
    for i in range(len(samples) - 1, -1, -1):
        span = newest - samples[i][0]
        count = len(samples) - i
        if (count >= RECENT_STEPS and span >= MIN_SPAN_S) or (count >= MIN_SAMPLES and span >= SETTLE_S):
            start = i
            break
    recent = samples[start:]
    t0, p0 = recent[0]
    p1 = recent[-1][1]
    span = now - t0  # up to now: a step that takes long slows the estimate instead of letting it run to zero
    if len(recent) < MIN_SAMPLES or newest - t0 < MIN_SPAN_S or p1 <= p0 or span <= 0:
        return None
    eta = (total - progress) / ((p1 - p0) / span)
    return eta if 0 <= eta <= MAX_ETA_S else None


# --- history ---------------------------------------------------------------------------------------------------

def history_stats(rows) -> dict[str, dict]:
    """``rows`` (newest first): (type, status, retry_of, started_at, finished_at, total). Per type: the median run
    ("duration") and the median seconds per item ("per_item", runs with a total only) of the last HISTORY_RUNS
    runs that finished on their own."""
    runs: dict[str, list[tuple[float, int]]] = {}
    for job_type, status, retry_of, started, finished, total in rows:
        if status != "done" or retry_of is not None or not started or not finished:
            continue
        seconds = (finished - started).total_seconds()
        if seconds < MIN_RUN_S:
            continue
        kept = runs.setdefault(job_type, [])
        if len(kept) < HISTORY_RUNS:
            kept.append((seconds, total or 0))
    out = {}
    for job_type, kept in runs.items():
        per_item = [s / n for s, n in kept if n > 0]
        out[job_type] = {"duration": statistics.median(s for s, _ in kept),
                         "per_item": statistics.median(per_item) if per_item else None, "runs": len(kept)}
    return out


def history(db, now: float | None = None) -> dict[str, dict]:
    global _history
    now = time.monotonic() if now is None else now
    if _history is not None and now - _history[0] < HISTORY_TTL:
        return _history[1]
    from sqlalchemy import select

    from ..models import Job

    rows = db.execute(select(Job.type, Job.status, Job.retry_of, Job.started_at, Job.finished_at, Job.total)
                      .where(Job.status == "done").order_by(Job.id.desc()).limit(HISTORY_ROWS)).all()
    stats = history_stats(rows)
    _history = (now, stats)
    return stats


def drop_history() -> None:
    global _history
    _history = None


# --- one job ---------------------------------------------------------------------------------------------------

def items_of(params: dict) -> int:
    """How many items a queued job names (its first list parameter), 0 when it names none (= everything)."""
    for key in ("comic_ids", "paths", "item_ids", "ids"):
        value = params.get(key) if isinstance(params, dict) else None
        if isinstance(value, list) and value:
            return len(value)
    return 0


def typical(stats: dict, job_type: str, items: int = 0) -> float | None:
    s = stats.get(job_type)
    if not s:
        return None
    if items and s.get("per_item"):
        return s["per_item"] * items
    return s["duration"]


def estimate(*, job_type: str, status: str, progress: int, total: int, samples: list, stats: dict,
             elapsed: float | None, items: int = 0, now: float | None = None) -> dict:
    """{"eta_s", "eta_kind", "typical_s"}: eta_kind "rate" (from the recent steps), "estimating" (a total, too few
    steps yet), "typical" (no total or queued: the usual duration), or None (nothing known)."""
    now = time.monotonic() if now is None else now
    usual = typical(stats, job_type, items if status == "queued" else 0)
    out = {"eta_s": None, "eta_kind": None, "typical_s": round(usual) if usual is not None else None}
    if status == "running" and total:
        eta = rate_eta(samples, progress, total, now)
        if eta is not None:
            out["eta_s"], out["eta_kind"] = round(eta), "rate"
        else:
            out["eta_kind"] = "estimating"
    elif usual is not None:
        out["eta_kind"] = "typical"
        if status == "queued":
            out["eta_s"] = round(usual)
        elif elapsed is not None and elapsed < usual:
            out["eta_s"] = round(usual - elapsed)
    return out


def starts_in(lane_jobs: list[dict]) -> list[int | None]:
    """For jobs of one lane in run order (the running one first): when each one starts, from what is left of the
    ones ahead (``eta_s``). Unknown as soon as one ahead has no estimate."""
    out: list[int | None] = []
    ahead: float | None = 0.0
    for job in lane_jobs:
        out.append(None if job["status"] == "running" or ahead is None else round(ahead))
        left = job.get("eta_s")
        if job["status"] == "running" and left is None and job.get("eta_kind") == "typical":
            left = 0  # longer than usual already: "any moment"
        ahead = None if ahead is None or left is None else ahead + left
    return out


def seconds_since(started: datetime | None, now: datetime) -> float | None:
    return max(0.0, (now - started).total_seconds()) if started else None
