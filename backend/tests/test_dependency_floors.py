"""Security floors of pinned dependencies.

`requirements.txt` is compiled by uv from `requirements.in`; a recompile without `--upgrade-package` keeps old pins, so
a transitive package with a published advisory can stay behind. Each floor here is the first patched version.
"""

from importlib import metadata
from pathlib import Path

import pytest

REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"

# package -> first version without the known advisory
FLOORS = {
    "opentelemetry-api": (1, 45, 2),  # GHSA-mf5v-w3w3-f6cg
}


def _pins() -> dict[str, str]:
    pins = {}
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].split(";", 1)[0].strip()
        if "==" in line:
            name, version = line.split("==", 1)
            pins[name.strip().lower()] = version.strip()
    return pins


def _parts(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split(".")[:3] if p.isdigit())


@pytest.mark.parametrize("package", sorted(FLOORS))
def test_requirements_pin_is_patched(package):
    pins = _pins()
    assert package in pins, f"{package} is no longer pinned in requirements.txt: drop its floor"
    assert _parts(pins[package]) >= FLOORS[package], f"{package}=={pins[package]} is below the patched version"


@pytest.mark.parametrize("package", sorted(FLOORS))
def test_installed_version_is_patched(package):
    assert _parts(metadata.version(package)) >= FLOORS[package]
