"""Optional, out-of-process series catalogues. Only an administrator's click makes a request."""

import logging
from functools import lru_cache
from typing import Literal

import httpx
from pydantic import BaseModel, Field, HttpUrl, TypeAdapter

from . import service_alerts

log = logging.getLogger(__name__)


class Plugin(BaseModel, frozen=True):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["comic", "manga"]
    endpoint: HttpUrl
    site: str = Field(pattern=r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$", max_length=253)


@lru_cache(maxsize=1)
def parse_plugins(value: str) -> dict[str, Plugin]:
    plugins = {}
    for plugin in TypeAdapter(list[Plugin]).validate_json(value or "[]"):
        url = plugin.endpoint
        if plugin.id in plugins or url.username or url.password or url.query or url.fragment:
            raise ValueError("Invalid series plugin configuration")
        plugins[plugin.id] = plugin
    return plugins


def configured() -> dict[str, Plugin]:
    from ..config import get_config

    return parse_plugins(get_config().series_plugins)


def buttons(kind: str) -> list[dict]:
    return [{"id": p.id, "name": p.name, "site": p.site} for p in configured().values() if p.kind == kind]


class Match(BaseModel, strict=True):
    target: int = Field(ge=0)
    first: int = Field(ge=1, le=9999)
    last: int = Field(ge=1, le=9999)
    title: str = Field(min_length=1, max_length=300)
    # The plugin can only supply a page path on the site chosen by the operator.
    path: str = Field(pattern=r"^/[a-zA-Z0-9_~-][a-zA-Z0-9_~./%-]*$", max_length=1500)


class Result(BaseModel, strict=True):
    matches: list[Match] = Field(max_length=100)
    partial: bool


def _request(plugin: Plugin, series: str, targets: list[dict]) -> Result:
    payload = {"version": 1, "series": series, "targets": targets}
    with httpx.stream("POST", str(plugin.endpoint), json=payload, follow_redirects=False,
                      timeout=20, trust_env=False, headers={"Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        data = bytearray()
        for block in response.iter_raw():
            if len(data) + len(block) > 256 * 1024:
                raise ValueError("Oversized catalogue reply")
            data.extend(block)
    return Result.model_validate_json(data)


class LookupFailed(Exception):
    pass


def check(plugin: Plugin, series: str, targets: list[dict]) -> dict:
    key = f"series-plugin:{plugin.id}"
    try:
        result = _request(plugin, series, targets)
        matches = []
        for hit in result.matches:
            if hit.target >= len(targets):
                raise ValueError("Unknown lookup target")
            target = targets[hit.target]
            if not target["first"] <= hit.first <= hit.last <= target["last"]:
                raise ValueError("Outside requested interval")
            matches.append(target | {"first": hit.first, "last": hit.last, "title": hit.title,
                                     "url": f"https://{plugin.site}{hit.path}"})
    except (ValueError, httpx.HTTPError) as exc:
        log.warning("Series plugin %s failed (%s)", plugin.id, type(exc).__name__)
        service_alerts.record_failure(key, plugin.name, service_alerts.classify(exc), "Series lookup failed")
        raise LookupFailed from None
    service_alerts.record_ok(key)
    return {"matches": matches, "partial": result.partial}
