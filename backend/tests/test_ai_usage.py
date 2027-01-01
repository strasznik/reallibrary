"""AI usage and cost: one row per call with the tokens the provider reported, the cost at the
price known then, prices typed by hand or read from the Azure Retail Prices API."""

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app import settings_store
from app.db import session_scope
from app.models import AiUsage, User
from app.services import ai, ai_prices, ai_usage
from app.services.ai import AIError

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "azure_retail_prices_sample.json").read_text())
AZURE = {"id": "azure", "kind": "openai", "label": "Azure", "api_key": "k-000000001", "model": "gpt-6-luna",
         "base_url": "http://azure.invalid/v1"}
STUDIO = {"id": "studio", "kind": "local", "label": "LM Studio", "api_key": "", "model": "m-local",
          "base_url": "http://127.0.0.1:9/v1"}


@pytest.fixture
def clean():
    with session_scope() as db:
        db.execute(delete(AiUsage))
        settings_store.set_setting(db, "ai_prices", {})
        settings_store.set_setting(db, "ai_providers", [AZURE, STUDIO])
    yield
    with session_scope() as db:
        db.execute(delete(AiUsage))
        settings_store.set_setting(db, "ai_prices", {})
        settings_store.set_setting(db, "ai_providers", [])


# --- usage shapes ---------------------------------------------------------------------------------

def test_usage_from_each_response_shape():
    openai = {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500,
              "prompt_tokens_details": {"cached_tokens": 1000}, "completion_tokens_details": {"reasoning_tokens": 120}}
    assert ai_usage.normalize("openai", openai) == {"input_tokens": 1200, "output_tokens": 300, "cached_tokens": 1000,
                                                    "reasoning_tokens": 120}
    lm_studio = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57}
    assert ai_usage.normalize("openai", lm_studio) == {"input_tokens": 50, "output_tokens": 7, "cached_tokens": None,
                                                       "reasoning_tokens": None}
    anthropic = {"input_tokens": 100, "output_tokens": 40, "cache_read_input_tokens": 900,
                 "cache_creation_input_tokens": 0}
    assert ai_usage.normalize("anthropic", anthropic) == {"input_tokens": 1000, "output_tokens": 40,
                                                          "cached_tokens": 900, "reasoning_tokens": None}
    responses = {"input_tokens": 80, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 20,
                 "output_tokens_details": {"reasoning_tokens": 5}, "total_tokens": 100}
    assert ai_usage.normalize("responses", responses) == {"input_tokens": 80, "output_tokens": 20,
                                                          "cached_tokens": 0, "reasoning_tokens": 5}
    for missing in (None, {}, "n/a"):  # nothing reported: null, never a guess
        assert set(ai_usage.normalize("openai", missing).values()) == {None}


def test_cost_uses_cached_and_output_prices():
    price = {"currency": "USD", "input": 0.1, "output": 0.5, "cached_input": 0.01}
    tokens = {"input_tokens": 1_000_000, "output_tokens": 200_000, "cached_tokens": 400_000}
    assert ai_usage.cost(tokens, price) == pytest.approx(0.6 * 0.1 + 0.4 * 0.01 + 0.2 * 0.5)
    assert ai_usage.cost(tokens, price | {"cached_input": None}) == pytest.approx(0.1 + 0.1)  # no cached price
    assert ai_usage.cost(tokens, None) is None
    assert ai_usage.cost({"input_tokens": None, "output_tokens": None}, price) is None


# --- one row per call -----------------------------------------------------------------------------

def _post(body, status=200):
    return lambda *a, **kw: httpx.Response(status, json=body, request=httpx.Request("POST", "http://x"))


def _settings(db, pid="azure"):
    return settings_store.provider_settings(db, pid)


def test_each_call_is_recorded_with_its_price(clean, monkeypatch):
    answer = {"choices": [{"message": {"content": json.dumps({"series": "X", "confidence": 0.9})}}],
              "usage": {"prompt_tokens": 2000, "completion_tokens": 500}}
    monkeypatch.setattr(httpx, "post", _post(answer))
    with session_scope() as db:
        ai_prices.set_manual(db, "azure", {"currency": "EUR", "input": 1, "output": 4})
        settings = _settings(db)
    with ai_usage.context(job="ai_fill", comic_id=7):
        ai._ask(settings, "p", None)
    with session_scope() as db:  # a later price change does not rewrite the call made before
        ai_prices.set_manual(db, "azure", {"currency": "EUR", "input": 100, "output": 400})
        (row,) = db.scalars(select(AiUsage)).all()
        assert (row.provider_id, row.model, row.job, row.comic_id, row.ok) == ("azure", "gpt-6-luna", "ai_fill", 7, True)
        assert (row.input_tokens, row.output_tokens) == (2000, 500)
        assert row.cost == pytest.approx(2000 * 1 / 1e6 + 500 * 4 / 1e6) and row.currency == "EUR"
        assert json.loads(row.price_json)["input"] == 1


def test_a_failed_call_and_a_call_without_usage(clean, monkeypatch):
    monkeypatch.setattr(httpx, "post", _post({"error": "quota"}, 429))
    with session_scope() as db:
        settings = _settings(db)
    with pytest.raises(AIError):
        ai._ask(settings, "p", None)
    no_usage = {"choices": [{"message": {"content": json.dumps({"series": "X"})}}]}
    monkeypatch.setattr(httpx, "post", _post(no_usage))
    ai._ask(settings, "p", None)
    with session_scope() as db:
        failed, ok = db.scalars(select(AiUsage).order_by(AiUsage.id)).all()
        assert not failed.ok and "Rate limit" in failed.error and failed.input_tokens is None
        assert ok.ok and ok.input_tokens is None and ok.output_tokens is None and ok.cost is None  # not estimated


def test_a_local_model_costs_nothing_and_unpriced_ones_say_so(clean, monkeypatch):
    answer = {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    monkeypatch.setattr(httpx, "post", _post(answer))
    with session_scope() as db:
        local, azure = _settings(db, "studio"), _settings(db, "azure")
    ai._ask(local, "p", None)
    ai._ask(azure, "p", None)
    with session_scope() as db:
        rows = {r.provider_id: r for r in db.scalars(select(AiUsage))}
        assert rows["studio"].cost == 0 and rows["azure"].cost is None
        report = ai_usage.report(db, "all")
        azure_row = next(r for r in report["rows"] if r["provider_id"] == "azure")
        assert azure_row["unpriced_calls"] == 1 and azure_row["label"] == "Azure"


def test_recording_never_breaks_an_answer(clean, monkeypatch):
    answer = {"choices": [{"message": {"content": json.dumps({"series": "Kept"})}}], "usage": {"prompt_tokens": 1}}
    monkeypatch.setattr(httpx, "post", _post(answer))
    monkeypatch.setattr(ai_prices, "price_for", lambda *a: 1 / 0)
    with session_scope() as db:
        settings = _settings(db)
    assert ai._ask(settings, "p", None)["series"] == "Kept"


# --- periods --------------------------------------------------------------------------------------

def test_report_per_period(clean):
    now = datetime(2026, 10, 31, 12, 0)
    with session_scope() as db:
        for days, tokens in ((0, 100), (3, 200), (20, 400), (60, 800)):
            db.add(AiUsage(at=now - timedelta(days=days), provider_id="azure", provider_kind="openai",
                           model="gpt-6-luna", input_tokens=tokens, output_tokens=tokens // 10, cost=tokens / 1000,
                           currency="USD"))
        db.add(AiUsage(at=now, provider_id="studio", provider_kind="local", model="m-local", ok=False))
        db.commit()
        seen = {p: ai_usage.report(db, p, now=now) for p in ("today", "7d", "30d", "all")}
    total = {p: sum(r["input_tokens"] for r in seen[p]["rows"]) for p in seen}
    assert total == {"today": 100, "7d": 300, "30d": 700, "all": 1500}
    usd = next(t for t in seen["30d"]["totals"] if t["currency"] == "USD")
    assert usd["cost"] == pytest.approx(0.7) and usd["calls"] == 3
    studio = next(r for r in seen["today"]["rows"] if r["provider_id"] == "studio")
    assert studio["failed"] == 1 and studio["no_usage_calls"] == 1 and studio["unpriced_calls"] == 0


def test_today_starts_at_local_midnight_on_the_days_the_clocks_change(monkeypatch):
    """Midnight had the other offset than the afternoon: the counter of the day must not miss or add an hour."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        assert ai_usage.today_start(datetime(2026, 3, 29, 15)) == datetime(2026, 3, 28, 23)  # summer time since 2:00
        assert ai_usage.today_start(datetime(2026, 10, 25, 15)) == datetime(2026, 10, 24, 22)  # winter time since 3:00
        assert ai_usage.today_start(datetime(2026, 7, 1, 15)) == datetime(2026, 6, 30, 22)
    finally:
        monkeypatch.undo()
        time.tzset()


# --- prices ---------------------------------------------------------------------------------------

def test_azure_meters_become_price_entries():
    options = {o["group"]: o for o in ai_prices.options(SAMPLE["Items"])}
    luna = options["6-luna ShortCo Std Gl"]
    assert (luna["input"], luna["output"], luna["cached_input"], luna["currency"], luna["region"]) == \
        (0.1, 0.5, 0.01, "USD", "westeurope")
    assert luna["meters"]["output"] == "6-luna ShortCo Opt Std Gl 1M Tokens"
    # old meters priced per 1K tokens, spelled two ways for one family
    old = options["gpt 4o 0806 glbl"]
    assert (old["input"], old["output"], old["cached_input"]) == (2.5, 10.0, 1.25)
    assert not any("Wr" in g for g in options)  # cache writes are not an entry
    assert ai_prices.parse_meter("4o 0806 ft hosting Dz Unit") is None
    assert ai_prices.search_term("gpt-6-luna") == "6-luna"


class FakeRetail:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return httpx.Response(200, json=self.pages.pop(0), request=httpx.Request("GET", url))


def test_fetch_follows_pages_and_filters_the_region():
    half = len(SAMPLE["Items"]) // 2
    client = FakeRetail([{"Items": SAMPLE["Items"][:half], "NextPageLink": "https://prices.azure.com/next"},
                         {"Items": SAMPLE["Items"][half:], "NextPageLink": None}])
    items = ai_prices.fetch("6-Luna", "WestEurope", "eur", client=client)
    assert len(items) == len(SAMPLE["Items"]) and len(client.calls) == 2
    first_params = client.calls[0][1]
    assert "armRegionName eq 'westeurope'" in first_params["$filter"]
    assert "contains(tolower(meterName), '6-luna')" in first_params["$filter"]
    assert first_params["currencyCode"] == "EUR" and client.calls[1] == ("https://prices.azure.com/next", None)
    with pytest.raises(ai_prices.PriceError):
        ai_prices.fetch("x' or 1 eq 1", "", client=client)


def test_an_azure_price_is_stored_with_its_source_and_refreshed(clean):
    with session_scope() as db:
        entry = ai_prices.set_azure(db, "azure", "6-luna", "westeurope", "USD", "6-luna shortco std gl",
                                    client=FakeRetail([SAMPLE]))
        assert entry["source"] == "azure" and entry["input"] == 0.1 and entry["fetched_at"]
        assert ai_prices.price_for(db, "azure", "openai")["output"] == 0.5
        cheaper = json.loads(json.dumps(SAMPLE))
        for item in cheaper["Items"]:
            item["retailPrice"] = item["retailPrice"] / 2
        out = ai_prices.refresh_azure(db, client=FakeRetail([cheaper]))
        assert out == {"refreshed": ["azure"], "failed": {}}
        assert ai_prices.price_for(db, "azure", "openai")["input"] == 0.05
        out = ai_prices.refresh_azure(db, client=FakeRetail([{"Items": [], "NextPageLink": None}]))
        assert out["failed"]["azure"] and ai_prices.price_for(db, "azure", "openai")["input"] == 0.05  # kept


def test_manual_prices_and_the_admin_endpoints(clean):
    from app.api import admin

    with session_scope() as db:
        user = db.scalar(select(User))
        out = admin.ai_price_manual("studio", admin.ManualPrice(currency="pln", input=1.5, output=3), db, user)
        studio = next(p for p in out["providers"] if p["provider_id"] == "studio")
        assert studio["in_force"]["currency"] == "PLN" and studio["in_force"]["input"] == 1.5
        admin.ai_price_manual("studio", admin.ManualPrice(), db, user)  # all empty: back to free
        assert ai_prices.price_for(db, "studio", "local")["source"] == "free"
        with pytest.raises(HTTPException):
            admin.ai_price_manual("studio", admin.ManualPrice(currency="dollars", input=1), db, user)
        with pytest.raises(HTTPException):
            admin.ai_price_manual("gone", admin.ManualPrice(input=1), db, user)
        assert "ai_prices" not in settings_store.PUBLIC_KEYS  # only through these endpoints
        listed = admin.ai_prices_list(db, user)["providers"]
        assert next(p for p in listed if p["provider_id"] == "azure")["azure_search"] == "6-luna"
