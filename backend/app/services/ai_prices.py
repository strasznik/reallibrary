"""Prices of the AI providers, per 1M tokens (Admin -> Metadata and AI -> AI usage), for services/ai_usage.py.

Stored in the setting ``ai_prices``: ``{provider_id: {currency, input, output, cached_input, per_search, source, ...}}``
(0.45: ``per_search`` = the price of one web search call, in the same currency).

* Manual (any kind): the admin types the prices from the provider's price list. Nothing is built in: prices
  change and differ per contract, so a guessed default would only mislead.
* A local model and the ChatGPT sign-in (plan usage, no per-token bill) cost 0 until the admin sets a price.
* Azure OpenAI / Foundry: read from the public Azure Retail Prices API (https://prices.azure.com/api/retail/prices,
  no sign-in). Its meters (``serviceName`` "Foundry Models", ``productName`` "Azure OpenAI GPT6", ...) name a
  model family, the context size, input / output / cached input, the tier and the deployment type in short
  words, e.g. "6-luna ShortCo Inp Std Gl 1M Tokens"; older ones read "gpt-4o-0806-Inp-glbl" or
  "gpt 4o 0806 cached Inp Data Zone" with a 1K unit. ``options`` groups a search's meters into price entries
  (one per everything but the input/output word); the deployment name of a provider ("gpt-6-luna") need not
  match a meter, so the admin picks the entry, and "Refresh prices" reads the same meters again. The price,
  its source and the date it was read are stored; an AI call never waits for the price list.
"""

import logging
import re

import httpx
from sqlalchemy.orm import Session

from ..models import utcnow

log = logging.getLogger(__name__)

RETAIL_URL = "https://prices.azure.com/api/retail/prices"
AZURE_SERVICE = "Foundry Models"
MAX_PAGES = 10  # 1000 meters a page
FREE_KINDS = ("local", "chatgpt")
CURRENCIES = ("USD", "EUR", "PLN", "GBP", "CHF", "SEK", "NOK", "DKK", "JPY", "AUD", "CAD", "INR", "BRL", "KRW")


class PriceError(Exception):
    pass


def all_prices(db: Session) -> dict:
    from ..settings_store import get_setting

    value = get_setting(db, "ai_prices") or {}
    return value if isinstance(value, dict) else {}


def price_for(db: Session, provider_id: str, kind: str) -> dict | None:
    """The price in force now for a provider; local models and the ChatGPT plan are free unless priced."""
    entry = all_prices(db).get(provider_id)
    if isinstance(entry, dict) and (entry.get("input") is not None or entry.get("output") is not None):
        return {k: entry.get(k) for k in ("currency", "input", "output", "cached_input", "per_search", "source",
                                          "meter_group", "region", "fetched_at") if entry.get(k) is not None}
    if kind in FREE_KINDS:
        return {"currency": "", "input": 0, "output": 0, "source": "free"}
    return None


def _number(value, name: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise PriceError(f"{name}: a number is required") from None
    if out < 0 or out > 100_000:
        raise PriceError(f"{name}: a number is required")
    return out


def _store(db: Session, provider_id: str, entry: dict | None) -> None:
    from ..settings_store import set_setting

    prices = dict(all_prices(db))
    if entry is None:
        prices.pop(provider_id, None)
    else:
        prices[provider_id] = entry
    set_setting(db, "ai_prices", prices)


def set_manual(db: Session, provider_id: str, body: dict) -> dict:
    """Prices typed by the admin (per 1M tokens). All empty: the price is removed."""
    entry = {"input": _number(body.get("input"), "Input"), "output": _number(body.get("output"), "Output"),
             "cached_input": _number(body.get("cached_input"), "Cached input"),
             "per_search": _number(body.get("per_search"), "Per web search")}  # 0.45: one web search call
    if entry["input"] is None and entry["output"] is None:
        _store(db, provider_id, None)
        return {}
    currency = str(body.get("currency") or "USD").upper()[:8]
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise PriceError("Currency: a three-letter code, e.g. USD")
    entry |= {"currency": currency, "source": "manual", "fetched_at": utcnow().isoformat() + "Z"}
    _store(db, provider_id, entry)
    return entry


# --- Azure Retail Prices API --------------------------------------------------------------------------

_KIND_WORDS = {"inp": "input", "input": "input", "opt": "output", "outp": "output", "output": "output",
               "out": "output"}
_CACHED_WORDS = {"cd", "cached", "cache"}
_WRITE_WORDS = {"wr", "write"}
_UNIT = re.compile(r"\s*\b1[km]\b.*$|\s*\btokens?\b.*$", re.I)


def parse_meter(meter_name: str) -> tuple[str, str] | None:
    """("6-luna ShortCo Std Gl", "input") from "6-luna ShortCo Inp Std Gl 1M Tokens": the group (the name without
    the input/output word and the unit) and the price kind: input, output, cached_input (or None: a cache write,
    an image or audio meter without input/output words)."""
    name = _UNIT.sub("", meter_name or "").strip()
    parts = re.split(r"([\s\-]+)", name)  # words at even places, their separators between
    words = parts[::2]
    lowered = [w.lower() for w in words]

    def without(drop: set[int]) -> str:
        out = ""
        for j, w in enumerate(words):
            if j in drop:
                continue
            out += (parts[2 * j - 1] if out and j else "") + w
        return re.sub(r"\s+", " ", out).strip()

    for i, w in enumerate(lowered):
        if w in _KIND_WORDS:
            kind = _KIND_WORDS[w]
            drop = {i}
            if kind == "input" and i > 0 and lowered[i - 1] in _CACHED_WORDS:
                kind, drop = "cached_input", {i - 1, i}
            return without(drop), kind
        if w in _WRITE_WORDS and i > 0 and lowered[i - 1] in _CACHED_WORDS:
            return None  # a cache write: not billed by these calls (no prompt caching is asked for)
    return None


def group_key(group: str) -> str:
    """"gpt-4o-0806-glbl" and "gpt 4o 0806 glbl" (Azure spells one family both ways) are one entry."""
    return re.sub(r"[\s\-]+", " ", group.lower()).strip()


def _per_million(item: dict) -> float | None:
    unit = str(item.get("unitOfMeasure") or "").strip().upper()
    price = item.get("retailPrice", item.get("unitPrice"))
    if price is None:
        return None
    factor = {"1M": 1, "1K": 1000, "1": 1_000_000}.get(unit)
    return None if factor is None else round(float(price) * factor, 8)


def options(items: list[dict]) -> list[dict]:
    """Price entries from the API's meters: one per group with an input and an output price."""
    groups: dict[tuple, dict] = {}
    for item in items:
        if str(item.get("type") or "Consumption") != "Consumption" or float(item.get("tierMinimumUnits") or 0):
            continue
        parsed = parse_meter(str(item.get("meterName") or ""))
        price = _per_million(item)
        if parsed is None or price is None:
            continue
        group, kind = parsed
        key = (group_key(group), item.get("armRegionName") or "", item.get("currencyCode") or "")
        entry = groups.setdefault(key, {
            "group": group, "product": item.get("productName") or "", "region": item.get("armRegionName") or "",
            "currency": item.get("currencyCode") or "USD", "meters": {}, "effective": ""})
        entry[kind] = price
        entry["meters"][kind] = item.get("meterName")
        entry["effective"] = max(entry["effective"], str(item.get("effectiveStartDate") or ""))
    out = [g for g in groups.values() if g.get("input") is not None and g.get("output") is not None]
    return sorted(out, key=lambda g: (g["product"], g["group"].lower()))


def search_term(model: str) -> str:
    """What to look for in meter names for a deployment/model name: "gpt-6-luna" -> "6-luna"."""
    term = (model or "").strip().lower()
    return re.sub(r"^(azure[-_ ]?)?(gpt[-_ ]?)", "", term) or term


def _quote(value: str) -> str:
    return value.replace("'", "''")


def fetch(search: str, region: str, currency: str = "USD", *, client=httpx) -> list[dict]:
    """The Foundry Models meters of one region whose name contains ``search`` (all pages, at most MAX_PAGES)."""
    search, region = search.strip().lower(), region.strip().lower()
    if not search or not region:
        raise PriceError("Give a model name to look for and a region")
    flt = (f"serviceName eq '{AZURE_SERVICE}' and armRegionName eq '{_quote(region)}' "
           f"and contains(tolower(meterName), '{_quote(search)}')")
    params: dict | None = {"$filter": flt, "currencyCode": currency.upper()}
    url, items = RETAIL_URL, []
    for _ in range(MAX_PAGES):
        try:
            resp = client.get(url, params=params, timeout=30)
        except httpx.HTTPError as exc:
            raise PriceError(f"Cannot reach the Azure price list: {exc}") from exc
        if resp.status_code >= 400:
            raise PriceError(f"The Azure price list answered {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        items.extend(data.get("Items") or [])
        url, params = data.get("NextPageLink"), None
        if not url:
            break
    return items


def set_azure(db: Session, provider_id: str, search: str, region: str, currency: str, group: str,
              *, client=httpx) -> dict:
    """Reads the price list now and stores the entry ``group`` for the provider."""
    found = options(fetch(search, region, currency, client=client))
    chosen = next((o for o in found if group_key(o["group"]) == group_key(group)), None)
    if chosen is None:
        raise PriceError("This price entry is not in the Azure price list (any more)")
    entry = {"currency": chosen["currency"], "input": chosen["input"], "output": chosen["output"],
             "cached_input": chosen.get("cached_input"), "source": "azure", "meter_group": chosen["group"],
             "product": chosen["product"], "meters": chosen["meters"], "region": chosen["region"],
             "search": search.strip(), "effective": chosen["effective"], "fetched_at": utcnow().isoformat() + "Z"}
    before = all_prices(db).get(provider_id)
    if isinstance(before, dict) and before.get("per_search") is not None:
        entry["per_search"] = before["per_search"]  # 0.45: typed by hand; not in the token price list
    _store(db, provider_id, entry)
    return entry


def refresh_azure(db: Session, *, client=httpx) -> dict:
    """"Refresh prices": every price read from Azure is read again (same search, region, currency, entry)."""
    done, failed = [], {}
    for pid, entry in list(all_prices(db).items()):
        if not isinstance(entry, dict) or entry.get("source") != "azure":
            continue
        try:
            set_azure(db, pid, entry.get("search") or "", entry.get("region") or "", entry.get("currency") or "USD",
                      entry.get("meter_group") or "", client=client)
            done.append(pid)
        except PriceError as exc:
            failed[pid] = str(exc)
            log.warning("Azure price refresh failed for %s: %s", pid, exc)
    return {"refreshed": done, "failed": failed}
