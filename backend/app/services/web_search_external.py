"""External web search for AI providers without a search of their own.

The setting ``web_search_external`` = {kind: "searxng" | "brave" | "off", url, api_key, max_results} is ONE search
service for the whole instance; each AI provider chooses "web search: native / external / off"
(``settings_store.save_ai_providers`` ``web_search_mode``; kinds without a native search: external / off). The web step
of ``services/web_search.second_step`` then asks the model for a search query, runs it here, and hands the results
(title, address, snippet; no page is downloaded) to the model as quoted, untrusted data (``web_search.ask_external``).

Checked against the official documentation at the time of writing:

* SearXNG (docs.searxng.org/dev/search_api.html): ``GET /search?q=...&format=json``; "Requesting an unset format will
  return a 403 Forbidden error", and the default ``search: formats:`` of settings.yml is only ``html``
  (docs.searxng.org/admin/settings/settings_search.html), so ``json`` must be added there. Results: ``results[]`` with
  ``url``, ``title`` and ``content`` ("Extract or description of the result item",
  docs.searxng.org/dev/result_types/main/mainresult.html). No key.
* Brave Search API (api-dashboard.search.brave.com/app/documentation/web-search/get-started): ``GET
  https://api.search.brave.com/res/v1/web/search?q=...&count=N`` (count: max 20), the key in the header
  ``X-Subscription-Token``; results in ``web.results[]`` with ``title``, ``url``, ``description``.

The key is a secret like the ComicVine key: never sent to the browser (``api_key_set`` / ``api_key_hint``), never logged.
"""

import logging
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

SETTING = "web_search_external"
KINDS = ("off", "searxng", "brave")
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
DEFAULT = {"kind": "off", "url": "", "api_key": "", "max_results": 5}
MAX_RESULTS = (1, 10)
TIMEOUT = 20
SNIPPET_CHARS = 400
TITLE_CHARS = 200
TEST_QUERY = "Saga comic Brian K. Vaughan Fiona Staples publisher"
SEARXNG_JSON_HINT = ("SearXNG refused the JSON answer (HTTP 403): its JSON format is off. Add \"json\" under "
                     "search: formats: in SearXNG's settings.yml and restart SearXNG.")


class ExternalSearchError(Exception):
    """A reason for the admin (English; the UI translates the known ones)."""


def normalized(value) -> dict:
    """A stored value with every key (an older or broken one: the defaults)."""
    out = dict(DEFAULT)
    if isinstance(value, dict):
        out.update({k: value[k] for k in DEFAULT if k in value})
    if out["kind"] not in KINDS:
        out["kind"] = "off"
    try:
        out["max_results"] = min(MAX_RESULTS[1], max(MAX_RESULTS[0], int(out["max_results"])))
    except (TypeError, ValueError):
        out["max_results"] = DEFAULT["max_results"]
    out["url"] = str(out.get("url") or "").strip()
    out["api_key"] = str(out.get("api_key") or "").strip()
    return out


def config(db) -> dict:
    from ..settings_store import get_setting

    return normalized(get_setting(db, SETTING))


def configured(cfg: dict) -> bool:
    """The service can be asked: SearXNG with an address, Brave with a key."""
    cfg = normalized(cfg)
    if cfg["kind"] == "searxng":
        return bool(cfg["url"])
    if cfg["kind"] == "brave":
        return bool(cfg["api_key"])
    return False


def public(cfg: dict) -> dict:
    """What the admin panel sees: no key, only whether one is saved (and its last characters)."""
    cfg = normalized(cfg)
    key = cfg.pop("api_key")
    return cfg | {"api_key_set": bool(key), "api_key_hint": f"…{key[-4:]}" if len(key) > 8 else ""}


def _check_url(url: str) -> str:
    url = url.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("SearXNG address: http:// or https:// and a host, e.g. http://searxng:8080")
    return url


def merged(value, stored: dict) -> dict:
    """The value the panel or the wizard sends, checked; an empty ``api_key`` keeps the stored one, ``clear_key``
    removes it. ValueError with a reason."""
    if not isinstance(value, dict):
        raise ValueError("Web search: an object is required")
    stored = normalized(stored)
    kind = value.get("kind", stored["kind"])
    if kind not in KINDS:
        raise ValueError("Web search service: searxng, brave or off")
    out = dict(stored) | {"kind": kind}
    if "url" in value:
        out["url"] = str(value.get("url") or "").strip()
    if "max_results" in value:
        try:
            out["max_results"] = int(value["max_results"])
        except (TypeError, ValueError):
            raise ValueError("Web search results: a number from 1 to 10") from None
        if not MAX_RESULTS[0] <= out["max_results"] <= MAX_RESULTS[1]:
            raise ValueError("Web search results: a number from 1 to 10")
    if value.get("clear_key") is True:
        out["api_key"] = ""
    key = value.get("api_key")
    if key is not None and not isinstance(key, str):
        raise ValueError("Web search key: text is required")
    if key and key.strip():
        out["api_key"] = key.strip()
    if kind == "searxng":
        out["url"] = _check_url(out["url"])
    if kind == "brave" and not out["api_key"]:
        raise ValueError("Brave Search needs an API key")
    return out


def _clip(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _result(url, title, snippet) -> dict | None:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    return {"url": url[:500], "title": _clip(title, TITLE_CHARS), "snippet": _clip(snippet, SNIPPET_CHARS)}


def parse_searxng(data) -> list[dict]:
    items = data.get("results") if isinstance(data, dict) else None
    out = [_result(r.get("url"), r.get("title"), r.get("content")) for r in items or [] if isinstance(r, dict)]
    return [r for r in out if r]


def parse_brave(data) -> list[dict]:
    web = data.get("web") if isinstance(data, dict) else None
    items = web.get("results") if isinstance(web, dict) else None
    out = [_result(r.get("url"), r.get("title"), r.get("description")) for r in items or [] if isinstance(r, dict)]
    return [r for r in out if r]


def search(cfg: dict, query: str, *, client=None) -> list[dict]:
    """Up to ``max_results`` results [{url, title, snippet}] for ``query``. ExternalSearchError with a reason."""
    cfg = normalized(cfg)
    query = " ".join(str(query or "").split())[:400]
    if not query:
        raise ExternalSearchError("Empty search query")
    if not configured(cfg):
        raise ExternalSearchError("No web search service is set up (Admin → Metadata and AI → Web search)")
    get = (client or httpx).get
    if cfg["kind"] == "searxng":
        url = cfg["url"].rstrip("/") + "/search"
        params = {"q": query, "format": "json"}
        headers = {"Accept": "application/json"}
        name = "SearXNG"
    else:
        url, name = BRAVE_URL, "Brave Search"
        params = {"q": query, "count": cfg["max_results"]}
        headers = {"Accept": "application/json", "X-Subscription-Token": cfg["api_key"]}
    try:
        resp = get(url, params=params, headers=headers, timeout=TIMEOUT, follow_redirects=True)
    except httpx.HTTPError as exc:
        raise ExternalSearchError(f"Cannot reach {name} ({type(exc).__name__})") from None
    if cfg["kind"] == "searxng" and resp.status_code == 403:
        raise ExternalSearchError(SEARXNG_JSON_HINT)
    if cfg["kind"] == "brave" and resp.status_code in (401, 403):
        raise ExternalSearchError("Brave Search rejected the API key")
    if resp.status_code == 429:
        raise ExternalSearchError(f"{name}: rate limit or quota reached — try again later")
    if resp.status_code >= 400:
        raise ExternalSearchError(f"{name} answered with HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        hint = " (is the address the SearXNG page, with the JSON format on?)" if cfg["kind"] == "searxng" else ""
        raise ExternalSearchError(f"{name} did not answer with JSON{hint}") from None
    results = parse_searxng(data) if cfg["kind"] == "searxng" else parse_brave(data)
    return results[: cfg["max_results"]]


def test(cfg: dict, *, client=None) -> dict:
    """The panel's and the wizard's "Test": {ok, error, count, titles} of one fixed query."""
    try:
        results = search(cfg, TEST_QUERY, client=client)
    except ExternalSearchError as exc:
        return {"ok": False, "error": str(exc), "count": 0, "titles": []}
    if not results:
        return {"ok": False, "error": "The search answered without results", "count": 0, "titles": []}
    return {"ok": True, "error": None, "count": len(results), "titles": [r["title"] or r["url"] for r in results[:5]]}
