"""The project's public address is the same in the backend (User-Agent of online lookups), the web app's footer and
frontend/package.json."""

import json
from pathlib import Path

from app.config import REPO_URL
from app.services import isbn_lookup

ROOT = Path(__file__).resolve().parents[2]


def test_one_public_address_everywhere():
    assert REPO_URL == "https://github.com/strasznik/reallibrary"
    assert REPO_URL in isbn_lookup.USER_AGENT
    footer = (ROOT / "frontend/src/components/AppFooter.tsx").read_text(encoding="utf-8")
    assert f'const REPO_URL = "{REPO_URL}";' in footer
    package = json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    assert package["repository"]["url"] == REPO_URL and package["homepage"] == REPO_URL
