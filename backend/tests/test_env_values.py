"""The environment variables of the app: an empty value counts as not set, an invalid one never stops the start."""

import importlib
import logging
import re
from pathlib import Path

import pytest

from app import env_values
from app.config import Config

PORTS = {
    "RC_HTTP_LISTEN_PORT": lambda: env_values.listen_ports()[0],
    "RC_HTTPS_LISTEN_PORT": lambda: env_values.listen_ports()[1],
    "RC_PUBLIC_HTTP_PORT": lambda: env_values.public_ports()[0],
    "RC_HTTP_PORT": lambda: env_values.public_ports()[0],
    "RC_PORT": lambda: env_values.public_ports()[0],
    "RC_PUBLIC_HTTPS_PORT": lambda: env_values.public_ports()[1],
    "RC_HTTPS_PORT": lambda: env_values.public_ports()[1],
}
FIELDS = {f"RC_{name.upper()}": name for name in Config.model_fields}
# a value that cannot be used, for every variable that can have one (folders, keys and OCR languages take any text)
INVALID = {
    "RC_ALLOW_REGISTRATION": "maybe", "RC_WATCH_ENABLED": "on please", "RC_COOKIE_SECURE": "https",
    "RC_MAX_UPLOAD_MB": "20 GB", "RC_SESSION_DAYS": "0", "RC_LOG_LEVEL": "verbose", "RC_SEARCH_LINKS": "https://example.org",
    **{name: "eighty" for name in PORTS},
}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in (*PORTS, *FIELDS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(env_values, "_problems", {})


def value_of(name):
    return PORTS[name]() if name in PORTS else getattr(Config(), FIELDS[name])


@pytest.mark.parametrize("empty", ["", "  "])
@pytest.mark.parametrize("name", [*PORTS, *FIELDS])
def test_an_empty_value_counts_as_not_set(monkeypatch, name, empty):
    default = value_of(name)
    monkeypatch.setenv(name, empty)
    assert value_of(name) == default
    assert env_values.problems() == []


@pytest.mark.parametrize("name", INVALID)
def test_an_invalid_value_is_ignored_and_named(monkeypatch, name):
    default = value_of(name)
    monkeypatch.setenv(name, INVALID[name])
    assert value_of(name) == default
    [line] = env_values.problems()
    assert line.startswith(f"{name}: {INVALID[name]!r} is not a valid value") and line.endswith(f"uses {default!r}")


@pytest.mark.parametrize("value", ["0", "65536", "-1", "80.5", "٨٠٨٠", "9" * 5000])
def test_what_is_no_port(monkeypatch, value):
    monkeypatch.setenv("RC_HTTP_LISTEN_PORT", value)
    assert env_values.listen_ports() == (8080, 8443)


def test_good_values_are_taken(monkeypatch):
    good = {"RC_LOG_LEVEL": "WARNING", "RC_WATCH_ENABLED": "false", "RC_SESSION_DAYS": "7", "RC_MAX_UPLOAD_MB": "512",
            "RC_DUMP_DIR": "/somewhere/inbox", "RC_HTTPS_LISTEN_PORT": " 9443 ", "RC_SEARCH_LINKS": "[]"}
    for name, value in good.items():
        monkeypatch.setenv(name, value)
    cfg = Config()
    assert (cfg.log_level, cfg.watch_enabled, cfg.session_days, cfg.max_upload_mb) == ("WARNING", False, 7, 512)
    assert cfg.dump_dir == Path("/somewhere/inbox") and cfg.search_links == "[]"
    assert env_values.public_ports() == (8080, 9443)  # no public port named: the one the app listens on
    assert env_values.problems() == []


def test_an_invalid_public_port_gives_way_to_the_next_name(monkeypatch):
    monkeypatch.setenv("RC_PUBLIC_HTTPS_PORT", "https")
    monkeypatch.setenv("RC_HTTPS_PORT", "9443")
    assert env_values.public_ports() == (8080, 9443)
    assert env_values.problems() == ["RC_PUBLIC_HTTPS_PORT: 'https' is not a valid value and is ignored; the app uses 9443"]


def test_the_start_script_and_the_health_check_survive_empty_ports(monkeypatch):
    from app import healthcheck, serve

    for name in PORTS:
        monkeypatch.setenv(name, "")
    try:
        assert importlib.reload(healthcheck).HTTP_PORT == 8080
        reloaded = importlib.reload(serve)
        assert (reloaded.HTTP_PORT, reloaded.HTTPS_PORT, reloaded.PUBLIC_HTTPS_PORT) == (8080, 8443, 8443)
    finally:
        monkeypatch.undo()
        importlib.reload(healthcheck)
        importlib.reload(serve)


def test_every_log_level_the_app_takes_can_be_set():
    root = logging.Logger("levels")
    for name in ("debug", "INFO", "Warning", "warn", "error", "critical"):
        root.setLevel(Config(log_level=name).log_level.upper())


def test_no_other_module_reads_a_variable_of_its_own():
    """One rule in one place. RC_SUPERVISED is set by the start script itself, never by a person."""
    app = Path(env_values.__file__).parent
    reads = {(p.name, name) for p in app.rglob("*.py")
             for name in re.findall(r"environ(?:\.get\(|\[)\"(RC_\w+)\"", p.read_text("utf-8"))}
    assert reads == {("tls.py", "RC_SUPERVISED"), ("setup.py", "RC_SUPERVISED")}


def test_every_variable_is_documented():
    docs = Path(env_values.__file__).parents[2] / "docs" / "settings.md"
    if not docs.is_file():
        pytest.skip("the docs are not here")
    text = docs.read_text("utf-8")
    assert [name for name in (*PORTS, *FIELDS) if f"`{name}`" not in text] == []
