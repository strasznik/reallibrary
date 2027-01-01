"""Catalogue lookups are explicit, scoped to one series, and never trust a plugin's links or numbers."""

import json
from contextlib import nullcontext

import httpx
import pytest
from app.config import Config, get_config
from app.db import session_scope
from app import env_values
from app.services import series_plugins as plugins
from app.services.missing import missing_numbers
from tests.test_fast_accept import H, _admin_client
from tests.test_missing import _add, libs  # noqa: F401

CONFIG = {"kind": "comic", "id": "sample", "name": "Sample", "site": "catalogue.example", "endpoint": "http://plugin.example/check"}
HIT = {"target": 0, "title": "Example #4", "first": 4, "last": 4, "path": "/issues/4/"}


def test_invalid_config_disables_plugins_without_logging_the_value(monkeypatch):
    monkeypatch.setattr(env_values, "_problems", {})
    assert Config(series_plugins=json.dumps([CONFIG, CONFIG])).series_plugins == ""
    assert CONFIG["site"] not in str(env_values.problems())


def test_explicit_series_lookup(libs, monkeypatch):
    from app.main import app

    client = _admin_client(app)
    try:
        folder = libs / "Comics" / "Lookup"
        with session_scope() as db:
            sid = _add(db, folder, "Example 001 (2020).cbz", 1, fmt="issue").series_id
            _add(db, folder, "Example 003 (2020).cbz", 3, fmt="issue")
        url = f"/api/series/{sid}"
        lookup = url + "/plugins/sample"
        assert client.get(url).json()["series_plugins"] == []
        assert client.post(lookup, headers=H).status_code == 404
        monkeypatch.setattr(get_config(), "series_plugins", json.dumps([CONFIG, CONFIG | {"kind": "manga", "id": "second"}]))
        calls = []

        def request(plugin, name, targets):
            calls.append((name, targets))
            return plugins.Result(matches=[plugins.Match(**HIT)], partial=True)

        monkeypatch.setattr(plugins, "_request", request)
        assert client.get(url).json()["series_plugins"] == [{k: CONFIG[k] for k in ("name", "site", "id")}]
        assert client.post(url + "/plugins/second", headers=H).status_code == 404
        assert not calls
        result = client.post(lookup, headers=H).json()
        assert len(calls) == 1
        assert calls[0][1] == [{"format": "issue", "year": 2020, "first": n, "last": n, "next": n == 4}
                               for n in (4, 2)]
        assert result["partial"] and result["matches"][0]["url"] == "https://catalogue.example/issues/4/"
        client.cookies.clear()
        assert client.post(lookup, headers=H).status_code == 401
        assert len(calls) == 1
    finally:
        client.__exit__(None, None, None)


def test_ranges_and_collections(libs):
    folder = libs / "Comics" / "Lookup"
    with session_scope() as db:
        issues = [_add(db, folder, f"Sample Run {n:03} (2020).cbz", n, fmt="issue") for n in (1, 15, 40)]
        volume = _add(db, folder, "Sample Run v01 (2020).cbz", 1)
        volume.collected_json = json.dumps([{"title": "Sample Run", "start": "2", "end": "5"}])
        volume.collected_status = "found"
        volume.number_last = "3"
        targets = missing_numbers(issues[0].series, issues + [volume], lookup=True)
        assert [(t["format"], t["first"], t["last"], t["next"]) for t in targets] == [
            ("issue", 41, 41, True), ("issue", 6, 14, False), ("issue", 16, 39, False), ("tpb", 4, 4, True)]


@pytest.mark.parametrize("change", [{"path": "//other.example"}, {"path": "javascript:alert(1)"},
                                    {"target": 1}, {"last": 5}, {"first": 2}])
def test_bad_result_is_a_failure(monkeypatch, change):
    plugin = plugins.Plugin(**CONFIG)
    monkeypatch.setattr(plugins.service_alerts, "record_failure", lambda *args: None)
    data = json.dumps({"partial": False, "matches": [HIT | change]}).encode()
    response = httpx.Response(200, request=httpx.Request("POST", str(plugin.endpoint)), stream=httpx.ByteStream(data))
    monkeypatch.setattr(httpx, "stream", lambda *args, **kw: nullcontext(response))
    with pytest.raises(plugins.LookupFailed):
        plugins.check(plugin, "Example", [{"first": 4, "last": 4}])


def test_manga_volumes_and_chapters_are_checked_separately():
    from types import SimpleNamespace
    from tests.test_run_numbering import _c

    series = SimpleNamespace(name="Example", library=SimpleNamespace(kind="manga"), run_start=None, cv_volume_id=None)
    comics = [_c(1, 1, fmt="manga"), _c(2, 3, fmt="manga"), _c(3, 25), _c(4, 27)]
    targets = missing_numbers(series, comics, lookup=True)
    assert {(t["format"], t["first"], t["next"]) for t in targets} == {
        ("manga", 2, False), ("manga", 4, True), ("issue", 26, False), ("issue", 28, True)}
