"""How many tokens each AI provider used and what it cost (Admin -> Metadata and AI -> AI usage).

Every call that services/ai.py sends (``_ask``) leaves one ``AiUsage`` row: the provider, the model, the token
counts the provider reported in the response's ``usage`` (none reported: null, never estimated), the job or the
UI action that asked, the comic, success or the error, and the cost at the price known at that moment
(services/ai_prices.py). The price used is stored on the row, so later price changes do not rewrite history.

The job and the comic come from ``context(job=..., comic_id=...)`` (a context variable): the jobs runner sets
the job type, the per-comic loops and the UI endpoints add the rest. Recording never breaks an AI call: a
failure is logged and the answer goes on.
"""

import contextlib
import contextvars
import json
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import AiUsage, utcnow

log = logging.getLogger(__name__)

_CONTEXT: contextvars.ContextVar[dict] = contextvars.ContextVar("ai_usage_context", default={})

PERIODS = {"today": None, "7d": 7, "30d": 30, "all": None}


@contextlib.contextmanager
def context(**values):
    """``with context(job="ai_fill", comic_id=12):`` tags the AI calls made inside (job, comic_id)."""
    token = _CONTEXT.set(_CONTEXT.get() | {k: v for k, v in values.items() if v is not None})
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def tag(**values) -> None:
    """Adds to the current tags without a ``with`` block: only inside a ``context()`` (a job), which undoes it."""
    _CONTEXT.set(_CONTEXT.get() | {k: v for k, v in values.items() if v is not None})


def current() -> dict:
    return dict(_CONTEXT.get())


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def normalize(shape: str, raw) -> dict:
    """Token counts from a response's ``usage`` object, in one form: input (all prompt tokens, cached ones
    included), output (reasoning included), cached, reasoning. ``shape``: "openai" (Chat Completions: OpenAI,
    Azure OpenAI, LM Studio, Ollama), "anthropic" (Messages API) or "responses" (Responses API, the ChatGPT
    sign-in). No usage, or not a dict: all null."""
    empty = {"input_tokens": None, "output_tokens": None, "cached_tokens": None, "reasoning_tokens": None}
    if not isinstance(raw, dict) or not raw:
        return empty
    details_in = raw.get("prompt_tokens_details") or raw.get("input_tokens_details") or {}
    details_out = raw.get("completion_tokens_details") or raw.get("output_tokens_details") or {}
    if shape == "anthropic":
        # input_tokens counts only the uncached part; cache reads and writes are separate fields
        base = _int(raw.get("input_tokens"))
        read, written = _int(raw.get("cache_read_input_tokens")), _int(raw.get("cache_creation_input_tokens"))
        total = None if base is None else base + (read or 0) + (written or 0)
        return {"input_tokens": total, "output_tokens": _int(raw.get("output_tokens")),
                "cached_tokens": read, "reasoning_tokens": None}
    if shape == "responses":
        return {"input_tokens": _int(raw.get("input_tokens")), "output_tokens": _int(raw.get("output_tokens")),
                "cached_tokens": _int(details_in.get("cached_tokens")) if isinstance(details_in, dict) else None,
                "reasoning_tokens": _int(details_out.get("reasoning_tokens")) if isinstance(details_out, dict) else None}
    return {"input_tokens": _int(raw.get("prompt_tokens")), "output_tokens": _int(raw.get("completion_tokens")),
            "cached_tokens": _int(details_in.get("cached_tokens")) if isinstance(details_in, dict) else None,
            "reasoning_tokens": _int(details_out.get("reasoning_tokens")) if isinstance(details_out, dict) else None}


def cost(tokens: dict, price: dict | None, web_searches: int | None = None) -> float | None:
    """The cost of one call: uncached input x input price + cached input x cached price (the input price when
    no cached price is known) + output x output price, prices per 1M tokens; 0.45: + web searches x the price
    per search (``per_search``). None without a price, or without token counts and searches to price."""
    try:
        per_search = float(price.get("per_search") or 0) if price else 0.0
    except (TypeError, ValueError):
        per_search = 0.0
    searched = (web_searches or 0) * per_search
    if not price or (tokens.get("input_tokens") is None and tokens.get("output_tokens") is None):
        return searched if price and searched else None
    try:
        p_in, p_out = float(price.get("input") or 0), float(price.get("output") or 0)
        p_cached = float(price["cached_input"]) if price.get("cached_input") not in (None, "") else p_in
    except (TypeError, ValueError):
        return None
    total_in = tokens.get("input_tokens") or 0
    cached = min(tokens.get("cached_tokens") or 0, total_in)
    out = tokens.get("output_tokens") or 0
    return ((total_in - cached) * p_in + cached * p_cached + out * p_out) / 1_000_000 + searched


def provider_cost(settings: dict, raw) -> float | None:
    """The cost OpenRouter reports in every Chat Completions ``usage`` ("cost", in credits = USD;
    openrouter.ai/docs/use-cases/usage-accounting), web searches included; None for other kinds or without it."""
    if settings.get("ai_provider") != "openrouter" or not isinstance(raw, dict):
        return None
    value = raw.get("cost")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def record(settings: dict, shape: str, raw_usage, ok: bool, error: str | None = None,
           web_searches: int | None = None) -> None:
    """One row for one call. Never raises. ``web_searches`` (0.43): searches the provider ran for it."""
    from ..db import session_scope
    from . import ai_prices

    try:
        tokens = normalize(shape, raw_usage)
        ctx = current()
        pid = str(settings.get("_provider_id") or settings.get("ai_provider") or "")
        with session_scope() as db:
            price = ai_prices.price_for(db, pid, settings.get("ai_provider") or "")
            value = cost(tokens, price, web_searches)
            reported = provider_cost(settings, raw_usage)
            if reported is not None:  # OpenRouter says what the call cost (credits = USD)
                value, price = reported, {"currency": "USD", "source": "openrouter"}
            db.add(AiUsage(
                provider_id=pid[:64], provider_kind=str(settings.get("ai_provider") or "")[:16],
                model=str(settings.get("ai_model") or "")[:128], job=(str(ctx.get("job"))[:48] if ctx.get("job") else None),
                comic_id=_int(ctx.get("comic_id")), ok=ok, error=(error or None) and error[:200], **tokens,
                cost=value, currency=((price or {}).get("currency") or None) if value is not None else None,
                price_json=json.dumps(price) if price else None, web_searches=web_searches or None))
    except Exception:  # noqa: BLE001 - counting must never stop an AI answer
        log.exception("Could not record AI usage")


def _since(period: str, now: datetime | None = None) -> datetime | None:
    """The UTC start of a period: today = since local midnight; 7d / 30d = rolling; all = None."""
    now_local = (now or datetime.now()).astimezone()
    if period == "today":
        # without the offset of now: on the day the clocks change, midnight had the other one
        start = now_local.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    elif PERIODS.get(period):
        start = now_local - timedelta(days=PERIODS[period])
    else:
        return None
    return start.astimezone(UTC).replace(tzinfo=None)


def report(db: Session, period: str = "30d", now: datetime | None = None) -> dict:
    """Per provider and model: calls, failed calls, tokens, cost per currency, and the calls with no price or
    no token counts; totals per currency."""
    from ..settings_store import ai_providers

    since = _since(period, now)
    q = select(
        AiUsage.provider_id, AiUsage.provider_kind, AiUsage.model, AiUsage.currency,
        func.count(AiUsage.id), func.sum(case((AiUsage.ok.is_(False), 1), else_=0)),
        func.sum(AiUsage.input_tokens), func.sum(AiUsage.output_tokens), func.sum(AiUsage.cached_tokens),
        func.sum(AiUsage.reasoning_tokens), func.sum(AiUsage.cost),
        # calls that had token counts but no price (a call without counts has nothing to price)
        func.sum(case((AiUsage.cost.is_(None) & (AiUsage.input_tokens.is_not(None)
                                                  | AiUsage.output_tokens.is_not(None)), 1), else_=0)),
        func.sum(case((AiUsage.input_tokens.is_(None) & AiUsage.output_tokens.is_(None), 1), else_=0)),
        func.sum(AiUsage.web_searches),
    ).group_by(AiUsage.provider_id, AiUsage.provider_kind, AiUsage.model, AiUsage.currency)
    if since is not None:
        q = q.where(AiUsage.at >= since)
    labels = {p["id"]: p.get("label") or p["id"] for p in ai_providers(db)}
    rows, totals = [], {}
    for (pid, kind, model, currency, calls, failed, t_in, t_out, cached, reasoning, total, unpriced, no_usage,
         searches) in db.execute(q):
        rows.append({"provider_id": pid, "label": labels.get(pid, pid), "kind": kind, "model": model,
                     "currency": currency or "", "calls": calls, "failed": failed or 0,
                     "input_tokens": t_in or 0, "output_tokens": t_out or 0, "cached_tokens": cached or 0,
                     "reasoning_tokens": reasoning or 0, "cost": round(total, 6) if total is not None else None,
                     "unpriced_calls": unpriced or 0, "no_usage_calls": no_usage or 0, "web_searches": searches or 0})
        t = totals.setdefault(currency or "", {"currency": currency or "", "calls": 0, "input_tokens": 0,
                                               "output_tokens": 0, "cost": 0.0, "web_searches": 0})
        t["calls"] += calls
        t["web_searches"] += searches or 0
        t["input_tokens"] += t_in or 0
        t["output_tokens"] += t_out or 0
        t["cost"] = round(t["cost"] + (total or 0), 6)
    rows.sort(key=lambda r: (r["label"].lower(), r["model"], r["currency"]))
    return {"period": period if period in PERIODS else "all", "since": since.isoformat() + "Z" if since else None,
            "rows": rows, "totals": sorted(totals.values(), key=lambda t: t["currency"]),
            "first_at": (lambda v: v.isoformat() + "Z" if v else None)(db.scalar(select(func.min(AiUsage.at)))),
            "now": utcnow().isoformat() + "Z"}


def web_searches_since(db: Session, since: datetime, job: str | None = None) -> int:
    """0.43: web searches recorded since ``since`` (UTC, naive), for the daily budget (services/web_search.py).
    0.45: ``job``: only the searches of that job type (its share of the budget)."""
    q = select(func.coalesce(func.sum(AiUsage.web_searches), 0)).where(AiUsage.at >= since)
    if job:
        q = q.where(AiUsage.job == job)
    return int(db.scalar(q) or 0)


def today_start(now: datetime | None = None) -> datetime:
    """The UTC moment of local midnight (the day the web-search budget counts)."""
    return _since("today", now)
