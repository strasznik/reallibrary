"""AI-assisted matching: an LLM suggests missing metadata, the user confirms each field.

Providers (Admin → Metadata and AI):
* ``anthropic`` — Claude via the official SDK and an API key
* ``openai``    — OpenAI Chat Completions with an API key
* ``local``     — any OpenAI-compatible server at home (Ollama, LM Studio, llama.cpp):
                  nothing leaves the network

Sent to the provider: file name, folder, page count, the metadata already known
and — if enabled — the cover image. Nothing is applied automatically.
"""

import base64
import io
import json
import logging
import math
import re
import threading
import time
from pathlib import Path

import anthropic
import httpx

from ..models import Comic
from . import images, pages
from .book_types import ORDER_RULE
from .library import unsure_fields

log = logging.getLogger(__name__)

DEFAULT_MODELS = {"anthropic": "claude-opus-5-5"}
DEFAULT_LOCAL_URL = "http://host.docker.internal:11434/v1"


def openai_base_url(settings: dict, *, local: bool) -> str:
    """The OpenAI-compatible endpoint of a provider. LM Studio, Ollama, llama.cpp and vLLM all serve it under
    /v1, and a bare "http://pc:1234" answers 200 with an error object there: a URL without a path gets /v1."""
    from urllib.parse import urlsplit

    url = (settings.get("ai_base_url") or (DEFAULT_LOCAL_URL if local else "https://api.openai.com/v1")).rstrip("/")
    if urlsplit(url).path in ("", "/"):
        url += "/v1"
    return url


# Azure AI Foundry / Azure OpenAI (kind "foundry"): the OpenAI-compatible v1 API of the resource,
# "https://<resource>.openai.azure.com/openai/v1" (also "<resource>.services.ai.azure.com"), the deployment name as the
# model, the key in Azure's own "api-key" header. The admin pastes the resource's endpoint; a bare host or one ending
# in "/openai" gets the rest of the v1 path, a full address is used as it is.
OPENAI_KINDS = ("openai", "local", "foundry", "openrouter")
# OpenRouter (kind "openrouter"): one fixed OpenAI-compatible endpoint, a key and a model id
# ("vendor/model", ":free" variants cost nothing but have low rate limits). Attribution: only the app's name, never
# an address of the user (openrouter.ai/docs/api-reference/overview: X-OpenRouter-Title, X-Title also accepted)
OPENROUTER_URL = "https://openrouter.ai/api/v1"
OPENROUTER_HEADERS = {"X-Title": "RealLibrary", "X-OpenRouter-Title": "RealLibrary"}


def foundry_base_url(settings: dict) -> str:
    from urllib.parse import urlsplit

    url = (settings.get("ai_base_url") or "").strip().rstrip("/")
    if not url:
        raise ProviderUnavailable("Enter the endpoint of the Azure AI Foundry resource (Admin → Metadata and AI)")
    path = urlsplit(url).path
    if path in ("", "/"):
        return url + "/openai/v1"
    if path.endswith("/openai"):
        return url + "/v1"
    return url


def compatible_base_url(settings: dict) -> str:
    """The OpenAI-compatible endpoint of an ``OPENAI_KINDS`` provider."""
    kind = settings.get("ai_provider")
    if kind == "foundry":
        return foundry_base_url(settings)
    if kind == "openrouter":
        return (settings.get("_openrouter_url") or OPENROUTER_URL).rstrip("/")  # _openrouter_url: tests only
    return openai_base_url(settings, local=kind == "local")


def auth_headers(settings: dict) -> dict:
    """The key of an ``OPENAI_KINDS`` provider: Azure's "api-key" header for Foundry, else a Bearer token."""
    key = settings.get("ai_api_key")
    extra = dict(OPENROUTER_HEADERS) if settings.get("ai_provider") == "openrouter" else {}
    if not key:
        return extra
    return extra | ({"api-key": key} if settings.get("ai_provider") == "foundry" else {"Authorization": f"Bearer {key}"})


def _per_million(value) -> float | None:
    """USD per token (OpenRouter's text) as USD per 1M tokens. A negative or non-finite price
    (OpenRouter's "openrouter/auto" router says "-1": decided per request) is unknown (None), never "free"."""
    price = _usd(value)
    return None if price is None else round(price * 1_000_000, 4)


def _usd(value) -> float | None:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if math.isfinite(price) and price >= 0 else None  # "-1" = decided per request


def openrouter_models(settings: dict, *, client=None) -> list[dict]:
    """OpenRouter's public model list (GET /models; schema: openrouter.ai/docs/guides/overview/models, prices in USD
    per token as strings, "0" = free) in the picker's shape: id, name, context length, USD per 1M input/output
    tokens, image input, free (a ":free" variant or both prices 0), the price of a web search."""
    client = client or httpx
    url = compatible_base_url(settings | {"ai_provider": "openrouter"})
    if settings.get("ai_api_key"):  # the list itself needs no key: GET /key checks it (docs: api-reference/limits)
        try:
            check = client.get(f"{url}/key", headers=auth_headers(settings | {"ai_provider": "openrouter"}), timeout=30)
        except httpx.HTTPError as exc:
            raise AIError(f"Cannot reach {url}: {exc}") from exc
        if check.status_code in (401, 403):
            raise AIError("The API key was rejected")
    try:
        resp = client.get(f"{url}/models", headers=auth_headers(settings | {"ai_provider": "openrouter"}), timeout=30)
    except httpx.HTTPError as exc:
        raise AIError(f"Cannot reach {url}: {exc}") from exc
    if resp.status_code in (401, 403):
        raise AIError("The API key was rejected")
    if resp.status_code >= 400:
        raise AIError(f"AI server error {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        body = None
    data = body.get("data") if isinstance(body, dict) else None  # a list or text body was a 500
    if not isinstance(data, list):
        raise AIError(f"{url}/models did not return a model list")
    out = []
    for m in data:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:  # a number id: skipped
            continue
        pricing = m.get("pricing") if isinstance(m.get("pricing"), dict) else {}
        arch = m.get("architecture") if isinstance(m.get("architecture"), dict) else {}
        modalities = arch.get("input_modalities") if isinstance(arch.get("input_modalities"), list) else []
        p_in, p_out = _per_million(pricing.get("prompt")), _per_million(pricing.get("completion"))
        name = m.get("name") if isinstance(m.get("name"), str) and m.get("name") else m["id"]
        out.append({"id": m["id"], "name": name, "context_length": m.get("context_length"),
                    "input_per_m": p_in, "output_per_m": p_out,
                    "image": "image" in modalities,
                    "free": m["id"].endswith(":free") or (p_in == 0 and p_out == 0),
                    "web_search_price": _usd(pricing.get("web_search"))})
    return sorted(out, key=lambda x: x["id"])


# Claude models that accept server-side refusal fallbacks ("default" routing)
FALLBACK_MODELS = {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}

FIELDS = ("series", "number", "volume", "year", "month", "title", "publisher", "format", "kind",
          "language", "summary", "tags", "collected", "writer", "artist", "isbn")
LIST_FIELDS = ("tags", "collected", "writer", "artist")


class AIError(Exception):
    pass


# the ``usage`` object of the response being handled in this thread (services/ai_usage.py records it)
_last = threading.local()


def _got_usage(shape: str, raw) -> None:
    _last.usage = (shape, raw)


class ProviderUnavailable(AIError):
    """The provider itself cannot answer right now (connection refused or timed out, key rejected, rate limit or
    quota, a server error, no model set): any other comic would fail the same way. Background jobs move on to the
    next switched-on provider in the priority order (ProviderChain); an error about one answer (bad JSON) stays a
    plain AIError, a refusal of one question is Refused.

    0.90: ``transient`` marks a fault that may pass in seconds (no connection, TLS, a timeout, HTTP 5xx): ``_ask``
    asks the same provider again (TRANSIENT_DELAYS) before anyone moves on to a fallback."""

    def __init__(self, *args, transient: bool = False):
        super().__init__(*args)
        self.transient = transient


# 0.90 (one TLS error of a cloud provider must not stop many AI jobs with "Local model is unavailable"):
# a passing fault of a provider is asked again twice, after these pauses (seconds; cut short by an application stop
# or a job that must step aside); a provider that failed within DOWN_FOR is asked once only (no retries) and is
# skipped as a fallback; a job that moved to a fallback goes back to the provider before it RETURN_AFTER its failure
TRANSIENT_DELAYS: tuple[float, ...] = (5.0, 20.0)
DOWN_FOR = 600.0
RETURN_AFTER = 120.0
PROBE_TIMEOUT = 5.0
_TRANSIENT_HTTPX = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)
_down: dict[str, float] = {}  # provider key -> time.monotonic() of its last ProviderUnavailable
_down_lock = threading.Lock()


def _provider_key(settings: dict) -> str:
    return str(settings.get("_provider_id") or
               f"{settings.get('ai_provider')}|{settings.get('ai_base_url')}|{settings.get('ai_model')}")


def mark_down(settings: dict) -> None:
    with _down_lock:
        _down[_provider_key(settings)] = time.monotonic()


def mark_up(settings: dict) -> None:
    if _down:  # a success costs a dict lookup
        with _down_lock:
            _down.pop(_provider_key(settings), None)


def since_failure(settings: dict) -> float | None:
    """Seconds since the provider's last ProviderUnavailable in this process, None when it has none (or answered
    after it)."""
    at = _down.get(_provider_key(settings))
    return None if at is None else time.monotonic() - at


def recently_down(settings: dict) -> bool:
    since = since_failure(settings)
    return since is not None and since < DOWN_FOR


def _probe(settings: dict) -> bool:
    """0.90: does the provider answer at all? One cheap GET of the model list of an OpenAI-compatible server (no
    tokens, PROBE_TIMEOUT): any answer but a server error or a rejected key counts (a 404 too: Azure's paths differ).
    Other kinds are not probed (True)."""
    kind = settings.get("ai_provider")
    if kind not in OPENAI_KINDS:
        return True
    try:
        base_url = compatible_base_url(settings)
    except ProviderUnavailable:
        return False
    headers = auth_headers(settings)
    try:
        resp = httpx.get(f"{base_url}/models", headers=headers, timeout=PROBE_TIMEOUT)
    except httpx.HTTPError as exc:
        log.info("AI provider %s does not answer a probe: %s", settings.get("_provider_label"), type(exc).__name__)
        return False
    return resp.status_code < 500 and resp.status_code not in (401, 403)


PROBE_OK_FOR = 30.0
_probed_ok: dict[str, float] = {}  # provider key -> when a probe last found it answering (one probe per decision)


def usable_fallback(settings: dict) -> bool:
    """0.90: may a job or a request move to this provider now? Not when it failed within DOWN_FOR (no request at
    all), nor when a probe finds it unreachable (remembered as a failure)."""
    if recently_down(settings):
        return False
    key = _provider_key(settings)
    if time.monotonic() - _probed_ok.get(key, -PROBE_OK_FOR) < PROBE_OK_FOR:
        return True
    if not _probe(settings):
        mark_down(settings)
        return False
    _probed_ok[key] = time.monotonic()
    return True


def _retry_wait(seconds: float) -> bool:
    """False when the pause was cut short (the application stops, the job must step aside)."""
    from .. import jobs

    return jobs.retry_wait(seconds)


# 0.47: Azure OpenAI's content filter can refuse a comic because of its cover
CONTENT_FILTER_MESSAGE = "Refused by the AI provider's content filter"
# Azure: HTTP 400 {"error": {"code": "content_filter", "innererror": {"code": "ResponsibleAIPolicyViolation"}}}
CONTENT_FILTER_CODES = ("content_filter", "responsibleaipolicyviolation")
CONTENT_FILTER_TEXT = "content management policy"


DECLINED_MESSAGE = "The model declined this request"
UNEXPECTED = "Unexpected response from the AI server"


class Refused(AIError):
    """This question was refused. A refusal belongs to the item, never to the provider: ``with_fallback`` /
    ``ProviderChain`` ask the next provider for this one question only (no switch, no streak towards "the provider is
    down", no ai_fill back-off). ``str()`` is the plain message a failed item shows."""


class Declined(Refused):
    """The model itself said no (``stop_reason`` "refusal", a ``refusal`` in the message)."""

    def __init__(self):
        super().__init__(DECLINED_MESSAGE)


class ContentFiltered(Refused):
    """0.47: the provider's content filter refused the question (Azure's HTTP 400 ``content_filter``, or an answer
    cut with ``finish_reason`` / ``incomplete_details.reason`` "content_filter"). ``_ask`` asks the same provider once
    more without the cover (when one was sent) before anyone else is asked. ``reason`` adds the details for the usage
    row and the log."""

    def __init__(self, detail: str = ""):
        super().__init__(CONTENT_FILTER_MESSAGE)
        self.reason = CONTENT_FILTER_MESSAGE + (f" ({detail})" if detail else "")


def error_text(exc: Exception) -> str:
    """The text a usage row keeps for a failed call (0.47: a refusal with its details)."""
    return exc.reason if isinstance(exc, ContentFiltered) else str(exc)


def content_filter_error(resp: httpx.Response) -> str | None:
    """0.47: what marks ``resp`` as a content-filter refusal ("HTTP 400 content_filter"), or None. Read from the
    whole error body (the message comes first and pushes the code past a 200-character excerpt)."""
    if resp.status_code != 400:
        return None
    try:
        body = resp.json()
    except ValueError:
        return f"HTTP 400 {CONTENT_FILTER_TEXT}" if CONTENT_FILTER_TEXT in resp.text.lower() else None
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return f"HTTP 400 {CONTENT_FILTER_TEXT}" if CONTENT_FILTER_TEXT in str(err or "").lower() else None
    inner = err.get("innererror") or err.get("inner_error")
    for code in (err.get("code"), inner.get("code") if isinstance(inner, dict) else None):
        if isinstance(code, str) and code.lower() in CONTENT_FILTER_CODES:
            return f"HTTP 400 {code}"
    if CONTENT_FILTER_TEXT in str(err.get("message") or "").lower():
        return f"HTTP 400 {CONTENT_FILTER_TEXT}"
    return None


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [*FIELDS, "confidence", "notes"],
    "properties": {
        "series": _nullable({"type": "string", "description": "Series name, e.g. 'The Amazing Spider-Man'"}),
        "number": _nullable({"type": "string", "description": "Issue or volume number, e.g. '1', '12.5'"}),
        "volume": _nullable({"type": "integer", "description": "Series volume / start year if known"}),
        "year": _nullable({"type": "integer", "description": "Cover/release year"}),
        "month": _nullable({"type": "integer"}),
        "title": _nullable({"type": "string", "description": "Story/issue title, not the series"}),
        "publisher": _nullable({"type": "string"}),
        "format": _nullable({"type": "string", "enum": ["issue", "one_shot", "annual", "tpb", "omnibus", "manga", "artbook", "book"]}),
        "kind": _nullable({"type": "string", "enum": ["comic", "manga", "artbook", "book"]}),
        "language": _nullable({"type": "string", "description": "ISO 639-1 code of the comic's text: en, pl, ja, ..."}),
        "summary": _nullable({"type": "string", "description": "At least 5 spoiler-light sentences: premise, main characters, setting, tone"}),
        "tags": {"type": "array", "items": {"type": "string"}, "description": "Main characters, teams, genres"},
        "collected": {"type": "array", "items": {"type": "string"},
                      "description": "For TPB/omnibus: collected issues like 'Saga #1-6'"},
        "writer": {"type": "array", "items": {"type": "string"},
                   "description": "Main writer(s) (for manga: the author); at most 4, empty if unknown"},
        "artist": {"type": "array", "items": {"type": "string"},
                   "description": "Main artist(s); at most 4, empty if unknown"},
        "isbn": _nullable({"type": "string", "description": "Only one of known_metadata.isbn_candidates (ISBNs found "
                           "in the file), the one of this edition; null when there are none. Never any other number"}),
        "confidence": {"type": "number", "description": "0..1 overall confidence"},
        "notes": _nullable({"type": "string", "description": "One sentence: what the guess is based on"}),
    },
}

# 0.47: one sentence of plain context first in the system text of every AI call (``_send``, the web step's
# ``web_search.call``): what the data is. Context only, never wording about the provider's safety filters; a
# content filter's refusal is handled by ContentFiltered.
CONTEXT = ("You are cataloguing published comic books, manga and books in a private library; covers and pages are "
           "published artwork.")


def with_context(system: str) -> str:
    """``system`` with the CONTEXT sentence first (once)."""
    return system if system.startswith(CONTEXT) else f"{CONTEXT}\n{system}"


SYSTEM = (
    "You help catalogue a private comic, manga and artbook collection. From the file name, folder, "
    "the metadata already known and the cover (if provided), identify the publication and fill in its "
    "metadata. Use what you can read on the cover and what you reliably know about the publication. "
    "If you are not sure about a field, return null (or an empty list) instead of guessing; never invent "
    "issue numbers, years, ISBNs or collected issues (an ISBN only from isbn_candidates). Keep series names in their usual English form unless the "
    "file is clearly a local edition (e.g. Polish), then keep the edition's own title. "
    "Never put 'Omnibus' (or 'Omnibus Edition') into a comic's or manga's series name: an omnibus belongs to the "
    "series of its trade paperbacks and the format says omnibus ('X-Men Omnibus Vol. 2' is series 'X-Men', number "
    "2, format omnibus); a title that only contains the letters ('Venomnibus', 'Marvel Zomnibus') stays. "
    "Write the summary in {language}. Answer with JSON matching the schema."
)


def isbn_evidence(comic: Comic) -> list[str]:
    from .isbn import evidence

    try:
        return evidence(comic)
    except Exception:  # noqa: BLE001 - a comic object without the 0.31 columns (tests' stand-ins)
        return [comic.isbn] if getattr(comic, "isbn", None) else []


def _context(comic: Comic) -> str:
    from .language import known as known_language

    try:
        rel = Path(comic.path).relative_to(comic.library.path)
        folder = str(rel.parent)
    except ValueError:
        folder = ""
    known = {
        "series": comic.series_name, "number": comic.number, "volume": comic.volume, "year": comic.year,
        "title": comic.title, "publisher": comic.publisher_name, "format": comic.format,
        "language": comic.language if known_language(comic) else None, "isbn": getattr(comic, "isbn", None),
        # 0.31: every ISBN the app read from the file (metadata, copyright or indicia page): the AI may only pick
        # among them (services/isbn.accept_ai drops anything else)
        "isbn_candidates": isbn_evidence(comic),
        "summary": comic.summary, "tags": [t.name for t in comic.tags][:20],
        "collected": [c.get("label") for c in json.loads(comic.collected_json or "[]")],
        "creators": json.loads(comic.creators_json or "{}"),
        "comicvine_match": comic.meta_status,
        "guesses": sorted(unsure_fields(comic)),  # a book's names only a guess of its file name gave
    }
    return json.dumps({
        "file_name": comic.file_name,
        "folder": folder,
        "library_type": comic.library.kind if not comic.library.is_dump else "unsorted (Dump)",
        "page_count": comic.page_count,
        "file_size_mb": round(comic.file_size / 1024 / 1024, 1),
        "known_metadata": {k: v for k, v in known.items() if v not in (None, "", [])},
    }, ensure_ascii=False, indent=1)


def _cover_jpeg(comic: Comic) -> bytes | None:
    try:
        data = pages.cover_bytes(comic)
        img = images.open_image(data).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        return buf.getvalue()
    except Exception:  # noqa: BLE001 - the cover is optional context
        return None


def _finite(number: str) -> float | None:
    value = float(number)
    return value if math.isfinite(value) else None


# "Infinity", "NaN" and 1e400 are no answer: read as an empty field, never as a year or as full confidence
_DECODER = json.JSONDecoder(parse_float=_finite, parse_constant=lambda _name: None)


def _parse_json(text: str) -> dict:
    """The answer's JSON object. What a reasoning model thinks aloud before it (``<think>...</think>``, some servers cut
    the opening tag) is not part of the answer. ``_web`` is the app's own mark for what a web search returned
    (web_search.second_step), never the model's word."""
    text = text.rpartition("</think>")[2].strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise AIError("The model did not return JSON")
    try:
        answer, _end = _DECODER.raw_decode(text, start)
    except (ValueError, RecursionError) as exc:
        raise AIError("The model returned invalid JSON") from exc
    answer.pop("_web", None)
    return answer


def _names(value) -> list[str]:
    """A list field: only the plain Chat Completions with a schema force the type, so one name may come as text."""
    value = [value] if isinstance(value, str) else value
    return [v.strip() for v in value if isinstance(v, str) and v.strip()][:30] if isinstance(value, list) else []


def _clean(data: dict) -> dict:
    out: dict = {}
    for key in FIELDS:
        value = data.get(key)
        if key in LIST_FIELDS:
            out[key] = _names(value)
        elif key in ("volume", "year", "month"):
            try:
                out[key] = int(value) if value not in (None, "") else None
            except (TypeError, ValueError, OverflowError):
                out[key] = None
        else:
            out[key] = str(value).strip() if value not in (None, "") else None
    if out.get("year") and not 1900 <= out["year"] <= 2100:
        out["year"] = None
    if out.get("month") and not 1 <= out["month"] <= 12:
        out["month"] = None
    try:
        out["confidence"] = max(0.0, min(1.0, float(data.get("confidence") or 0)))
    except (TypeError, ValueError):
        out["confidence"] = 0.0
    out["notes"] = (str(data.get("notes")).strip() or None) if data.get("notes") else None
    if isinstance(data.get("_web"), dict):  # 0.43: fields a web search filled and its sources
        out["_web"] = data["_web"]
    if "book_type" in data:  # 0.53: a book's type (checked against the admin's list where it is applied)
        value = data.get("book_type")
        out["book_type"] = str(value).strip()[:64] or None if isinstance(value, str) else None
    if "cycle_total" in data:  # 0.56: volumes of a book's cycle (book_cycles.apply_ai_total)
        try:
            total = int(data.get("cycle_total") or 0)
        except (TypeError, ValueError, OverflowError):
            total = 0
        out["cycle_total"] = total if 1 <= total <= 500 else None
    if "universe" in data:  # 0.79: a book's universe (book_universes.apply_ai: a proposal, known names first)
        value = data.get("universe")
        out["universe"] = " ".join(value.split())[:120] or None if isinstance(value, str) else None
    return out


# --- providers -----------------------------------------------------------------------------

NO_CREDIT = "The Anthropic account has no credit left: add credits in the Anthropic console"


def _anthropic(settings: dict, prompt: str, cover: bytes | None, system: str | None = None,
               schema: dict | None = None) -> dict:
    model = settings.get("ai_model") or DEFAULT_MODELS["anthropic"]
    # ``_timeout`` (0.37): a call on the request path (search) waits seconds, not minutes, and is not retried
    quick = settings.get("_timeout")
    if not settings.get("ai_api_key"):
        raise ProviderUnavailable(NO_KEY)
    # max_retries=0: ``_ask`` asks again itself (TRANSIENT_DELAYS); both together sent one question nine times
    client = anthropic.Anthropic(api_key=settings["ai_api_key"], timeout=float(quick or 180), max_retries=0)
    content: list[dict] = []
    if cover:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                     "data": base64.standard_b64encode(cover).decode()}})
    content.append({"type": "text", "text": prompt})
    request = {
        "model": model,
        "max_tokens": 16000,
        "system": system or SYSTEM.format(language=settings.get("_language", "English")),
        "messages": [{"role": "user", "content": content}],
        "output_config": {"format": {"type": "json_schema", "schema": schema or SCHEMA}},
    }
    try:
        if model in FALLBACK_MODELS:
            # if a safety classifier declines, the API retries on Anthropic's recommended fallback model
            response = client.beta.messages.create(**request, betas=["server-side-fallback-2026-07-01"],
                                                   fallbacks="default")
        else:
            response = client.messages.create(**request)
    except anthropic.AuthenticationError as exc:
        raise ProviderUnavailable("The Anthropic API key was rejected") from exc
    except anthropic.PermissionDeniedError as exc:
        raise ProviderUnavailable("The Anthropic API key has no access to this model") from exc
    except anthropic.NotFoundError as exc:
        raise ProviderUnavailable(f"Unknown Anthropic model: {model}") from exc
    except anthropic.RateLimitError as exc:
        raise ProviderUnavailable("Anthropic rate limit reached — try again later") from exc
    except anthropic.BadRequestError as exc:
        # an empty balance comes as a 400 like a bad request does; only its text tells the two apart
        if "credit balance" in str(exc.message).lower():
            raise ProviderUnavailable(NO_CREDIT) from exc
        raise AIError(f"Anthropic rejected the request: {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        if exc.status_code == 402:  # billing_error
            raise ProviderUnavailable(NO_CREDIT) from exc
        if exc.status_code >= 500:  # 529: overloaded
            raise ProviderUnavailable(f"Anthropic error {exc.status_code}", transient=True) from exc
        raise AIError(f"Anthropic error {exc.status_code}") from exc
    except anthropic.APIConnectionError as exc:  # also a timeout
        raise ProviderUnavailable("Cannot reach the Anthropic API", transient=True) from exc
    usage = getattr(response, "usage", None)
    _got_usage("anthropic", usage.model_dump() if hasattr(usage, "model_dump") else None)
    if response.stop_reason == "refusal":
        raise Declined()
    text = "".join(block.text for block in response.content if block.type == "text")
    return _parse_json(text)


def _error_text(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return resp.text.lower()
    err = body.get("error")
    return str(err.get("message") if isinstance(err, dict) else err).lower()


def _content(message: dict) -> str:
    """The text of a Chat Completions message: a string, or (some servers) a list of parts."""
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(p["text"] for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return content if isinstance(content, str) else ""


def _rejects_images(resp: httpx.Response) -> bool:
    text = _error_text(resp)
    return "image" in text or "vision" in text


def _rejects_schema(resp: httpx.Response) -> bool:
    text = _error_text(resp)
    return ("response_format" in text or "json_schema" in text or "schema" in text) and "json_object" not in text


def _openai_compatible(settings: dict, prompt: str, cover: bytes | None, *, local: bool,
                       system: str | None = None, schema: dict | None = None) -> dict:
    base_url = compatible_base_url(settings) if settings.get("ai_provider") in ("foundry", "openrouter") \
        else openai_base_url(settings, local=local)
    model = settings.get("ai_model")
    if not model:
        raise ProviderUnavailable("Choose a model in Admin → Metadata and AI")
    headers = {"Content-Type": "application/json"} | auth_headers(settings)
    user: list[dict] = [{"type": "text", "text": prompt}]
    if cover:
        user.append({"type": "image_url",
                     "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(cover).decode()}})
    schema = schema or SCHEMA
    timeout = float(settings.get("_timeout") or 300)  # 0.37: short for a call on the request path (search)
    body = {
        "model": model,
        "messages": [
            # 0.45: the schema goes in response_format only (it was sent twice); the system text gets it only
            # when a server falls back to plain JSON mode below
            {"role": "system", "content": system or SYSTEM.format(language=settings.get("_language", "English"))},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_schema", "json_schema": {"name": "comic_metadata", "schema": schema}},
    }
    if settings.get("_reasoning_effort"):  # 0.45: only when an admin set it for this provider
        body["reasoning_effort"] = settings["_reasoning_effort"]
    try:
        resp = httpx.post(f"{base_url}/chat/completions", json=body, headers=headers, timeout=timeout)
        if (refused := content_filter_error(resp)) is not None:  # 0.47: before the image/schema guesses below
            raise ContentFiltered(refused + (", cover sent" if cover else ""))
        if resp.status_code == 400 and cover and _rejects_images(resp):
            # a text-only model (LM Studio: "does not support image inputs"): ask again without the cover
            body["messages"][1]["content"] = [{"type": "text", "text": prompt}]
            resp = httpx.post(f"{base_url}/chat/completions", json=body, headers=headers, timeout=timeout)
        if resp.status_code == 400 and _rejects_schema(resp):
            # older servers: plain JSON mode instead of a schema. Servers that know only json_schema/text
            # (LM Studio) never get here, so their own error stays the one the user sees.
            body["response_format"] = {"type": "json_object"}
            body["messages"][0]["content"] += "\nJSON schema:\n" + json.dumps(schema)  # no schema field now
            resp = httpx.post(f"{base_url}/chat/completions", json=body, headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:  # refused, timed out, DNS, TLS
        raise ProviderUnavailable(f"Cannot reach {base_url}: {exc}",
                                  transient=isinstance(exc, _TRANSIENT_HTTPX)) from exc
    if resp.status_code in (401, 403):
        raise ProviderUnavailable("The API key was rejected")
    if resp.status_code == 402:  # out of credits (OpenRouter): the next provider, and the alert
        raise ProviderUnavailable("OpenRouter: not enough credits" if settings.get("ai_provider") == "openrouter"
                                  else "The AI service asks for payment (HTTP 402): add credits to the account")
    if resp.status_code == 429:
        raise ProviderUnavailable("Rate limit or quota reached — try again later")
    if resp.status_code == 404 or resp.status_code >= 500:  # 404: a wrong address or an unknown model/deployment
        raise ProviderUnavailable(f"AI server error {resp.status_code}: {resp.text[:200]}",
                                  transient=resp.status_code >= 500)
    if (refused := content_filter_error(resp)) is not None:  # 0.47: the retries above met the filter
        raise ContentFiltered(refused + (", cover sent" if cover else ""))
    if resp.status_code >= 400:
        raise AIError(f"AI server error {resp.status_code}: {resp.text[:200]}")
    try:
        answer = resp.json()
        _got_usage("openai", answer.get("usage") if isinstance(answer, dict) else None)
        choice = answer["choices"][0]
        message = choice["message"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIError(UNEXPECTED) from exc
    if message.get("refusal"):
        raise Declined()
    if choice.get("finish_reason") == "content_filter":
        # 0.47: the answer was filtered (Azure: no content; rarely a cut-off part, which cannot be read either)
        why = "finish_reason content_filter" + (", cover sent" if cover else "")
        if not _content(message).strip():
            raise ContentFiltered(why)
        try:
            return _parse_json(_content(message))
        except AIError as exc:
            raise ContentFiltered(why) from exc
    return _parse_json(_content(message))


def _chatgpt(settings: dict, prompt: str, cover: bytes | None, system: str | None = None,
             schema: dict | None = None) -> dict:
    """EXPERIMENTAL — ChatGPT plan usage (see services/chatgpt.py)."""
    from ..db import session_scope
    from .chatgpt import ChatGPTError, respond

    model = settings.get("ai_model")
    if not model:
        raise ProviderUnavailable("Choose a model in Admin → Metadata and AI")
    instructions = (system or SYSTEM.format(language=settings.get("_language", "English"))) + \
        "\nReturn only a JSON object with these keys:\n" + json.dumps(schema or SCHEMA)
    usage: dict = {}
    try:
        with session_scope() as db:
            text = respond(db, model, instructions, prompt, cover, usage_out=usage)
        _got_usage("responses", usage)
    except ChatGPTError as exc:
        # sign-in missing or rejected, plan limit, unreachable: the provider is out; an unfinished answer is not
        text = str(exc)
        error = AIError if "did not finish" in text or "ended before" in text or "rejected the request" in text \
            else ProviderUnavailable
        raise error(text) from exc
    return _parse_json(text)


SWITCHED_OFF = "This AI provider is switched off (Admin → Metadata and AI)"
NO_KEY = "No API key for this AI provider (Admin → Metadata and AI)"


def _as_now(settings: dict) -> dict:
    """The provider of these settings as it is stored now (settings_store.provider_chain marks them ``_stored``). A job
    takes its settings when it starts and may run for hours: a provider switched off, deleted or left without its key
    since then is not asked any more (ProviderUnavailable, so the next one is), and a new key or a switch of the
    provider applies from the next question on."""
    if not settings.get("_stored"):
        return settings
    from ..db import session_scope
    from ..settings_store import _settings_of, enabled_ai_providers

    with session_scope() as db:
        provider = next((p for p in enabled_ai_providers(db) if p["id"] == settings["_provider_id"]), None)
        now = _settings_of(db, provider) if provider is not None else None
    if now is None:
        raise ProviderUnavailable(SWITCHED_OFF)
    if settings.get("ai_api_key") and not now["ai_api_key"]:
        raise ProviderUnavailable(NO_KEY)
    return settings | now


def _ask_web(settings: dict, prompt: str, cover: bytes | None, system: str | None, schema: dict | None,
             web) -> dict:
    """0.43: ``_ask``, then, when the answer leaves one of the fields ``web`` names empty (a WebPlan / ListPlan
    of services/web_search.py) and the provider may search, a second call with the web search fills them
    (``_web`` in the answer)."""
    from .web_search import second_step

    settings = _as_now(settings)
    # the plain call as the callers made it before 0.43 (no system/schema: the defaults)
    result = _ask(settings, prompt, cover, system, schema) if system or schema else _ask(settings, prompt, cover)
    return second_step(settings, prompt, system or SYSTEM.format(language=settings.get("_language", "English")),
                       schema or SCHEMA, result, web)


def _ask(settings: dict, prompt: str, cover: bytes | None, system: str | None = None,
         schema: dict | None = None) -> dict:
    """One AI call; every call, answered or not, leaves a usage row (services/ai_usage.py). 0.46: the cover
    goes only to a provider whose "Send the cover image" is on (``ai_send_cover`` of these settings), whatever the
    caller prepared: a cover made for the first provider of a chain never reaches a fallback that does not want it."""
    from . import ai_usage, service_alerts

    settings = _as_now(settings)
    if cover is not None and not sends_cover(settings):
        cover = None

    def once(cover):
        _last.usage = None
        try:
            try:
                result = _send(settings, prompt, cover, system, schema)
            except AIError:
                raise
            except Exception as exc:  # noqa: BLE001 - an answer nobody thought of costs this question, not the job
                log.exception("AI provider %s: an answer the app cannot read",
                              settings.get("_provider_label") or settings.get("ai_provider"))
                raise AIError(UNEXPECTED) from exc
        except AIError as exc:
            shape, raw = _last.usage or ("", None)
            ai_usage.record(settings, shape, raw, ok=False, error=error_text(exc))
            if isinstance(exc, ProviderUnavailable):  # the admins' banner (services/service_alerts.py)
                mark_down(settings)
                service_alerts.ai_failure(settings, exc)
            raise
        shape, raw = _last.usage or ("", None)
        ai_usage.record(settings, shape, raw, ok=True)
        mark_up(settings)
        service_alerts.ai_ok(settings)
        return result

    # 0.90: a passing fault (TLS, a timeout, 5xx) is asked again, unless the provider failed within DOWN_FOR (it is
    # down, not blinking) or the call is on the request path (``_timeout``: seconds, not minutes)
    delays = () if settings.get("_timeout") or recently_down(settings) else TRANSIENT_DELAYS

    def attempts(cover):
        for delay in (*delays, None):
            try:
                return once(cover)
            except ProviderUnavailable as exc:
                if not exc.transient or delay is None:
                    raise
                log.warning("AI provider %s: %s; asking it again in %.0f s",
                            settings.get("_provider_label") or settings.get("ai_provider"), exc, delay)
                if not _retry_wait(delay):
                    raise
        raise AssertionError("unreachable")

    try:
        return attempts(cover)
    except ContentFiltered as exc:
        if cover is None:
            raise
        # 0.47: most refusals come from the cover: the same provider once without it
        log.info("AI provider %s refused the question with the cover (%s): asked again without it",
                 settings.get("_provider_label") or settings.get("ai_provider"), exc.reason)
        return attempts(None)


def sends_cover(settings: dict) -> bool:
    """0.46: the provider of these settings may get the cover (its own switch; missing = on)."""
    return settings.get("ai_send_cover", True) is not False


def _send(settings: dict, prompt: str, cover: bytes | None, system: str | None = None,
          schema: dict | None = None) -> dict:
    provider = settings.get("ai_provider") or "off"
    if provider == "off":
        raise ProviderUnavailable("AI is not configured (Admin → Metadata and AI)")
    system = with_context(system or SYSTEM.format(language=settings.get("_language", "English")))  # 0.47
    if provider == "anthropic":
        return _anthropic(settings, prompt, cover, system, schema)
    if provider in OPENAI_KINDS:
        return _openai_compatible(settings, prompt, cover, local=provider == "local", system=system, schema=schema)
    if provider == "chatgpt":
        return _chatgpt(settings, prompt, cover, system, schema)
    raise ProviderUnavailable(f"Unknown AI provider: {provider}")


# --- priority order and fallback ------------------------------------------------------------------

def with_fallback(chain: list[dict], call, *, job: str | None = None, comic_id: int | None = None):
    """``call(settings)`` with the first provider of ``chain`` (settings_store.provider_chain: the providers in
    the admin's priority order, or the one the user picked); when a provider is unavailable the next one is
    asked. ``job`` / ``comic_id`` label the usage rows (services/ai_usage.py; a UI action is "manual:<action>").
    Returns (result, settings used). Raises the last error when every provider failed, and a plain
    AIError (an answer the model got wrong) at once: another provider is not asked for it. 0.47: a refusal (Refused; a
    content filter's after ``_ask`` tried without the cover) asks the next provider too."""
    from . import ai_usage

    if not chain:
        raise ProviderUnavailable("AI is not configured (Admin → Metadata and AI)")
    with ai_usage.context(job=job, comic_id=comic_id):
        return _first_answer(chain, call)


def _first_answer(chain: list[dict], call):
    i = 0
    while True:
        settings = chain[i]
        try:
            return call(settings), settings
        except (ProviderUnavailable, Refused) as exc:
            # 0.90: a fallback that failed a moment ago or does not answer a probe is skipped (a refusal moves on
            # to the next one as before: the provider is fine)
            nxt = next((j for j in range(i + 1, len(chain))
                        if isinstance(exc, Refused) or usable_fallback(chain[j])), None)
            if nxt is None:
                raise
            log.warning("AI provider %s %s (%s): trying %s", settings.get("_provider_label"),
                        "refused" if isinstance(exc, Refused) else "unavailable", error_text(exc),
                        chain[nxt].get("_provider_label"))
            if isinstance(exc, ProviderUnavailable):
                from . import service_alerts

                service_alerts.ai_fallback(settings, chain[nxt])
            i = nxt


class ProviderChain:
    """The providers a background job may use, in the admin's priority order (switched-off ones are never in
    it). The job asks with ``settings`` and reports each answer:

    * ``ok()`` after an answer;
    * ``failed(exc)`` after an AIError, returning what to do with the comic:
      - "retry": the provider is unavailable (ProviderUnavailable) and the job switched to the next one: ask
        again for the same comic;
      - "skip": an error about this answer; the comic fails, the job goes on. The third such error in a row
        means the provider is not working after all: the next comic goes to the next provider;
      - "stop": no switched-on provider left (the last one failed three times in a row: one timeout of the
        last provider does not end the job).

    0.47: a refusal (Refused: a content filter's or the model's own) is about this item, not the provider:
    ``failed`` answers "retry" with the next provider for this one item (``detour``; ``settings`` gives it until
    ``ok()`` or ``end_detour()``), counting no streak and switching nothing; when no provider is left it answers "skip"
    (the item fails with the refusal's message). A provider unavailable during a detour moves the detour on as well; a
    wrong answer there fails the item and counts against nobody.

    Each switch is logged and kept in ``switches`` for the job's summary. The order is read again at every job
    start, so a provider that was down is first again the next time."""

    STREAK = 3

    def __init__(self, chain: list[dict]):
        self.chain = list(chain)
        self.index = 0
        self.streak = 0
        self.switches: list[str] = []
        self.stopped = False  # failed() said "stop"
        self.detour: int | None = None  # 0.47: the provider asked for this item after a refusal
        self.refused: str | None = None  # 0.47: what the first provider that refused this item said (``item_error``)

    @property
    def settings(self) -> dict:
        return self.chain[self.index if self.detour is None else self.detour]

    @property
    def detouring(self) -> bool:
        return self.detour is not None

    def end_detour(self) -> None:
        """0.47: the next item starts with the job's provider again. 0.90: and with the first provider of the order
        again once its failure is RETURN_AFTER old (a passing fault no longer leaves the rest of a job on a slow
        fallback)."""
        self.detour = None
        self.refused = None
        self._back_to_first()

    def _back_to_first(self) -> None:
        if self.index == 0:
            return
        for j in range(self.index):
            since = since_failure(self.chain[j])
            if since is None or since >= RETURN_AFTER:
                old = self.label()
                self.index, self.streak = j, 0
                note = f"{old} -> {self.label()} (back to the provider before it)"
                self.switches.append(note)
                log.info("AI job switched provider: %s", note)
                return

    def _next_usable(self) -> int | None:
        """0.90: the next provider after the job's one that may be asked now (``usable_fallback``)."""
        return next((j for j in range(self.index + 1, len(self.chain)) if usable_fallback(self.chain[j])), None)

    def has_fallback(self) -> bool:
        """0.90: a provider after the job's one that answers (a job stops when the last usable one is out)."""
        return self._next_usable() is not None

    def item_error(self, exc: AIError) -> str:
        """0.47: what a failed item shows: the refusal, when a provider refused it and the providers after it
        refused too or could not answer."""
        return self.refused or str(exc)

    def label(self, settings: dict | None = None) -> str:
        s = settings or self.settings
        return str(s.get("_provider_label") or s.get("_provider_id") or s.get("ai_provider"))

    def ok(self) -> None:
        self.streak = 0
        self.end_detour()

    def _switch(self, why: str, nxt: int | None = None) -> bool:
        old, before = self.label(), self.settings
        nxt = self._next_usable() if nxt is None else nxt
        if nxt is None:
            self.switches.append(f"{old}: {why}")
            return False
        mark_down(before)  # 0.90: the job comes back to it RETURN_AFTER from now (_back_to_first)
        self.index = nxt
        self.streak = 0
        note = f"{old} -> {self.label()} ({why})"
        self.switches.append(note)
        log.warning("AI job switched provider: %s", note)
        from . import service_alerts  # the banner says where the work went

        service_alerts.ai_fallback(before, self.settings)
        return True

    def failed(self, exc: AIError) -> str:
        if isinstance(exc, Refused) or (self.detour is not None and isinstance(exc, ProviderUnavailable)):
            # 0.47: this question only: the next provider asks it, nothing counts against the job's provider
            here = self.index if self.detour is None else self.detour
            self.refused = self.refused or (str(exc) if isinstance(exc, Refused) else None)
            if here + 1 < len(self.chain):
                self.detour = here + 1
                log.info("AI: %s %s (%s): %s asks this one", self.label(self.chain[here]),
                         "refused" if isinstance(exc, Refused) else "unavailable", error_text(exc),
                         self.label(self.chain[here + 1]))
                return "retry"
            self.detour = None
            return "skip"
        if self.detour is not None:  # the provider asked for a refused item got it wrong
            self.detour = None
            return "skip"
        if isinstance(exc, ProviderUnavailable) and (nxt := self._next_usable()) is not None:
            self._switch(str(exc), nxt)
            return "retry"
        # the last provider (or an error about one answer): the rule of 0.21, three in a row stop it
        self.streak += 1
        if self.streak >= self.STREAK and not self._switch(f"{self.STREAK} AI errors in a row: {exc}"):
            self.stopped = True
            return "stop"
        return "skip"

    def summary(self) -> str:
        """"; switched AI: A -> B (why)" for the job's result, or ""."""
        moves = [s for s in self.switches if " -> " in s]
        return ("; switched AI: " + "; ".join(moves)) if moves else ""

    def stop_message(self, exc: AIError) -> str:
        if len(self.chain) == 1:
            return f"Stopped after {self.STREAK} AI errors in a row: {exc}"
        return f"Stopped: every switched-on AI provider failed ({'; '.join(self.switches)})"


def book_prompt() -> str:
    """The question about a book (``suggest``): its tags in the install language (services/book_tags.py)."""
    from .book_tags import prompt_rule

    return _BOOK_PROMPT_HEAD + prompt_rule() + _BOOK_PROMPT_TAIL


_BOOK_PROMPT_HEAD = (
    "This file is an e-book in a Books library (no comic). Identify the book and fill in its metadata. Evidence: "
    "the file name, its reading below (file_name_reading: author, title, series, number, year as the name says "
    "them; a name may write the surname first, put the author last, or cut the title short), and known_metadata, "
    "which comes from the book file itself (EPUB/PDF metadata: title, author, language, description, publisher; "
    "an 'isbn' there or in file_name_reading identifies the edition: use it as evidence, never as the title; "
    "'isbn' in your answer only from known_metadata.isbn_candidates, never another number). "
    "Put the author(s) in 'writer' (full names, given name first; when the file name wrote a surname first, "
    "reorder it only when the book's metadata or what you reliably know confirms which part is the given name, "
    "else keep it as written). known_metadata.guesses lists fields ('title', 'creators') the app only guessed from the "
    "file name, which may have them the wrong way round: decide yourself which part is the title and which the author. "
    "Give the full title when the file name cut it "
    "short. 'series' and 'number' only for a real book series (a cycle: 'Wiedźmin', number 3); when the book belongs "
    "to one of existing_cycles (the owner's library), write that name exactly as there; 'cycle_total': how many "
    "volumes that series has in all when you reliably know it, else null. "
)
_BOOK_PROMPT_TAIL = (
    "'book_type': exactly one name from book_types (the owner's list), "
    "written as there, the one that fits the book best; null when none fits or the list is empty, never another "
    "name. 'universe': only when the book belongs to a shared fictional world that spans several cycles or authors "
    "(e.g. 'Uniwersum Metro 2033': Glukhovsky's Metro novels and other authors' novels set in that world): write a "
    "name of known_universes exactly as there when one fits; a name not on that list only when you are certain; "
    "null for a standalone book, a plain cycle of one author, non-fiction, or when unsure. " + ORDER_RULE + " Use format 'book' and kind 'book'. When file_name_reading has 'slug': true, the file "
    "name is a shop's URL slug: Polish letters, capitals and punctuation were removed and the author(s) and the shop "
    "come last; give the real title with Polish letters restored ('zrozumiec-fizyke-poradnik-ucznia' -> 'Zrozumieć "
    "fizykę. Poradnik ucznia'), never the slug, and without the edition ('Wydanie II' is file_name_reading's "
    "'edition'), the author or the shop. A title never ends in 'eBook', 'ePub' or 'Pdf'.\n\n"
)


def book_schema(types: list[str]) -> dict:
    """0.53: the answer schema for a book: SCHEMA plus 'book_type' (one of the admin's ``types`` or null)."""
    import copy

    schema = copy.deepcopy(SCHEMA)
    schema["required"] = [*SCHEMA["required"], "book_type"]
    from .book_tags import schema_description

    schema["properties"]["tags"]["description"] = schema_description()
    schema["properties"]["book_type"] = (
        {"anyOf": [{"type": "string", "enum": list(types)}, {"type": "null"}],
         "description": "One name of book_types, or null"} if types else {"type": "null"})
    # 0.56: the number of volumes of the book's cycle (services/book_cycles.py), when known
    schema["required"] = [*schema["required"], "cycle_total"]
    schema["properties"]["cycle_total"] = {"anyOf": [{"type": "integer"}, {"type": "null"}],
                                           "description": "Volumes of the series in all, or null"}
    # 0.79: the shared world the book belongs to (services/book_universes.py), when it belongs to one
    schema["required"] = [*schema["required"], "universe"]
    schema["properties"]["universe"] = {"anyOf": [{"type": "string"}, {"type": "null"}],
                                        "description": "A name of known_universes, a new one only when certain, or null"}
    return schema


# 0.43: what a web search may fill when the model does not know it (null, or the whole answer under the
# confidence the fill accepts): the fields the AI fill writes into a comic
SUGGEST_WEB_FIELDS = ("title", "year", "publisher", "summary", "writer", "artist")
# 0.45: what makes the search run: these empty, or the whole answer unsure. Not a missing title (most single
# issues have none), writer or artist alone
SUGGEST_WEB_TRIGGER = ("year", "publisher", "summary")


def suggest_web_plan(fields: tuple[str, ...] | None = None, trigger: tuple[str, ...] | None = None):
    """``fields`` / ``trigger`` (0.46, job fill_after_ban): a plan aimed at some fields only (default: the AI
    fill's own)."""
    from .ai_fill import MIN_CONFIDENCE
    from .web_search import WebPlan

    # 0.45: step 2's fields count only for the book step 1 named (series and number)
    return WebPlan(SUGGEST_WEB_FIELDS if fields is None else fields, min_confidence=MIN_CONFIDENCE,
                   trigger=SUGGEST_WEB_TRIGGER if trigger is None else trigger, identity=("series", "number"))


def suggest(settings: dict, comic: Comic, plan=None) -> dict:
    """``plan`` (0.46): the web step's WebPlan, default ``suggest_web_plan()``."""
    plan = plan or suggest_web_plan()
    cover = _cover_jpeg(comic) if sends_cover(settings) else None
    if comic.library is not None and comic.library.kind == "book" and not comic.library.is_dump:
        from .books import file_stem, parse_book_filename

        from .book_types import hints_for

        context = json.loads(_context(comic))
        context["file_name_reading"] = {k: v for k, v in parse_book_filename(file_stem(comic.file_name)).items() if v}
        types, in_use = hints_for(comic)  # 0.53: the admin's book types and the tags Books use
        context["book_types"] = types
        from .book_cycles import cycles_for_prompt

        if (cycles := cycles_for_prompt(comic)):  # 0.56: the library's own cycles first
            context["existing_cycles"] = cycles
        if in_use:
            context["tags_in_use"] = in_use
        from .book_tags import starter_tags

        context["starter_tags"] = starter_tags()  # the install language's general genres and subjects
        from .book_universes import for_prompt

        context["known_universes"] = for_prompt(comic)  # 0.79: the library's universes of books
        return _clean(_ask_web(settings, book_prompt() + json.dumps(context, ensure_ascii=False, indent=1), cover,
                               None, book_schema(types), plan))
    prompt = "Identify this file and fill in its metadata.\n\n" + _context(comic)
    out = _clean(_ask_web(settings, prompt, cover, None, None, plan))
    library = comic.library
    return out if library is not None and not library.is_dump and library.kind not in ("comic", "manga") \
        else without_omnibus(out)


def without_omnibus(out: dict) -> dict:
    """0.67: a comic's or manga's series name never carries "Omnibus" (the format does): "X Omnibus Vol. 2"
    -> series "X", number 2 when none was given, format omnibus when none or "tpb" was given. Artbooks and books
    keep their titles."""
    from .filename_parser import split_omnibus

    if out.get("kind") in ("artbook", "book") or out.get("format") in ("artbook", "book"):
        return out
    name, number, found = split_omnibus(out.get("series"))
    if found:
        out["series"] = name
        out["number"] = out.get("number") or number
        if out.get("format") in (None, "tpb"):
            out["format"] = "omnibus"
    return out


DESCRIBE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["description", "notes"],
    "properties": {
        "description": _nullable({"type": "string", "description": "At least 5 (5-7) spoiler-light "
                                   "sentences, then 1-2 sentences of publication history when it is reliably known"}),
        "notes": _nullable({"type": "string", "description": "One sentence: what the text is based on"}),
    },
}

DESCRIBE_SYSTEM = (
    "You write catalogue descriptions for a private comic and manga collection. Describe {what} in at least "
    "5 (5-7) spoiler-light sentences: premise, main characters or team, setting, central conflict, tone and "
    "what makes it stand out. Then add a short historical note of "
    "1-2 sentences: when and where it was first published, who created it, and its place in the series or "
    "franchise (a new volume, a relaunch, a crossover tie-in) - only what you reliably know; leave the note "
    "out rather than guess a date or a name. Base everything on the data given and on what you reliably know "
    "about this publication; if you do not know the publication at all, return null rather than invent plot "
    "details. No marketing language, no ratings. Write in {language}. Answer with JSON matching the schema."
)


def last_web() -> dict | None:
    """0.43: the web search behind this thread's last ``describe`` ({"fields", "sources"}), once; None when it did
    not search. Read right after the call (callers keep ``describe``'s plain text answer)."""
    web, _last.web = getattr(_last, "web", None), None
    return web


def describe(settings: dict, context: dict, what: str, cover: bytes | None = None) -> str | None:
    """A short description for a comic or a whole series. Nothing is saved: the UI shows it for approval.
    0.43: a description the model could not write may come from a web search (``last_web``)."""
    from .web_search import WebPlan, web_of

    _last.web = None
    system = DESCRIBE_SYSTEM.format(what=what, language=settings.get("_language", "English"))
    prompt = "Write the description.\n\n" + json.dumps(context, ensure_ascii=False, indent=1)
    data = _ask_web(settings, prompt, cover, system, DESCRIBE_SCHEMA, WebPlan(("description",)))
    text = data.get("description")
    _last.web = web_of(data)
    return text.strip() if isinstance(text, str) and text.strip() else None


def comic_describe_context(comic: Comic) -> dict:
    return json.loads(_context(comic))


def comic_cover(settings: dict, comic: Comic) -> bytes | None:
    return _cover_jpeg(comic) if sends_cover(settings) else None


def list_models(settings: dict) -> list[str]:
    provider = settings.get("ai_provider") or "off"
    if provider == "chatgpt":
        from ..db import session_scope
        from .chatgpt import ChatGPTError, list_models as chatgpt_models

        try:
            with session_scope() as db:
                return chatgpt_models(db)
        except ChatGPTError as exc:
            raise AIError(str(exc)) from exc
    if provider == "anthropic":
        client = anthropic.Anthropic(api_key=settings.get("ai_api_key") or None, timeout=30)
        try:
            return [m.id for m in client.models.list()]
        except anthropic.AuthenticationError as exc:
            raise AIError("The Anthropic API key was rejected") from exc
        except anthropic.APIError as exc:
            raise AIError(f"Cannot list Anthropic models: {exc}") from exc
    if provider == "openrouter":
        return [m["id"] for m in openrouter_models(settings)]
    if provider in OPENAI_KINDS:
        try:
            base_url = compatible_base_url(settings)
        except ProviderUnavailable as exc:
            raise AIError(str(exc)) from exc
        headers = auth_headers(settings)
        try:
            resp = httpx.get(f"{base_url}/models", headers=headers, timeout=30)
        except httpx.HTTPError as exc:
            raise AIError(f"Cannot reach {base_url}: {exc}") from exc
        if resp.status_code in (401, 403):
            raise AIError("The API key was rejected")
        if resp.status_code >= 400:
            raise AIError(f"AI server error {resp.status_code}")
        try:
            data = resp.json().get("data")
        except ValueError:
            data = None
        if not isinstance(data, list) and provider == "foundry":
            # the resource answered but lists nothing: the deployment name is typed by hand (Foundry portal)
            return []
        if not isinstance(data, list):  # e.g. LM Studio's {"error": "Unexpected endpoint"} for a wrong path
            raise AIError(f"{base_url}/models did not return a model list: is this the OpenAI-compatible "
                          "endpoint (usually ending in /v1)?")
        return sorted(m.get("id") for m in data if m.get("id"))
    raise AIError("AI is not configured (Admin → Metadata and AI)")


_ROLES = ("author", "writer", "penciller", "artist", "inker", "colorist", "letterer", "cover", "editor")
CREATORS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["creators", "notes"],
    "properties": {
        "creators": {
            "type": "object",
            "additionalProperties": False,
            "required": list(_ROLES),
            "properties": {r: _nullable({"type": "array", "items": {"type": "string"}}) for r in _ROLES},
        },
        "notes": _nullable({"type": "string", "description": "One sentence: what you changed and why"}),
    },
}

CREATORS_SYSTEM = (
    "You review the creator credits of one comic or collected edition for a private catalogue. You get the "
    "comic's data, the proposed credits (usually from ComicVine, which for a collection lists everyone who worked "
    "on any collected issue) and maybe an instruction from the owner. Return the corrected credits: the main "
    "writer(s) and artist(s) of this book first; for a collection with many contributors keep the principal ones "
    "(at most 4 names per role) unless the instruction says otherwise. Use only names from the proposal or names "
    "you reliably know for this publication; never invent a name. A role nobody fills is null. The owner's "
    "instruction wins over these rules. Answer with JSON matching the schema."
)


def refine_proposal(settings: dict, comic: Comic, kind: str, draft: dict, instruction: str) -> dict:
    """The AI's version of a pending proposal (Admin -> Updates review). Nothing is saved here."""
    context = comic_describe_context(comic)
    if kind == "description":
        context |= {"draft_description": draft.get("text") or "",
                    "owner_instruction": instruction or "Improve the draft: keep what is right, fix what is not."}
        text = describe(settings, context, "this comic (one issue or one collected edition), rewriting the draft "
                        "description given in the data and following the owner's instruction")
        if not text:
            raise AIError("The AI has no better text for this comic")
        return {"text": text}
    prompt = "Correct these credits.\n\n" + json.dumps(
        {"comic": context, "proposed_credits": draft, "owner_instruction": instruction or None},
        ensure_ascii=False, indent=1)
    data = _ask(settings, prompt, None, CREATORS_SYSTEM, CREATORS_SCHEMA)
    creators = data.get("creators") if isinstance(data.get("creators"), dict) else {}
    return {r: v for r, v in creators.items() if r in _ROLES and isinstance(v, list) and v}


SERIES_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["universe", "publisher", "notes"],
    "properties": {
        "universe": _nullable({"type": "string", "description": "The fictional universe or continuity, e.g. "
                               "'Marvel Universe', 'Ultimate Universe', 'Absolute Universe', 'Star Wars'"}),
        "publisher": _nullable({"type": "string", "description": "The publisher of this edition"}),
        "notes": _nullable({"type": "string", "description": "One sentence: what the answer is based on"}),
    },
}

SERIES_SYSTEM = (
    "You help catalogue a private comic and manga collection. For the series described, name the fictional "
    "universe or continuity it belongs to, as readers usually call it (e.g. 'Marvel Universe', 'Ultimate "
    "Universe', 'Absolute Universe', 'DC Universe', 'Star Wars', 'Hellboy Universe'; a standalone work or a "
    "manga is its own universe: use its title), and the publisher of this edition. Return null for what you do "
    "not reliably know. Answer with JSON matching the schema."
)


def suggest_series(settings: dict, context: dict) -> dict:
    """Universe and publisher proposals for the series editor. Nothing is saved here."""
    prompt = "Identify this series.\n\n" + json.dumps(context, ensure_ascii=False, indent=1)
    from .web_search import WebPlan, web_of

    data = _ask_web(settings, prompt, None, SERIES_SYSTEM, SERIES_SCHEMA, WebPlan(("universe", "publisher")))
    out = {k: (str(data.get(k)).strip() or None) if data.get(k) else None for k in ("universe", "publisher", "notes")}
    web = web_of(data)
    return out | ({"web": web} if web else {})
