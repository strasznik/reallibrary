"""The licences go with the app: LICENSE in the image, and the notices of the libraries in the built interface as a text
file made by the build (vite.config.ts, build.license), which the footer links to."""

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import main

ROOT = Path(__file__).resolve().parents[2]
FRONT = ROOT / "frontend"


def _notices_file() -> str:
    return re.search(r'license: \{ fileName: "([^"]+)" \}', (FRONT / "vite.config.ts").read_text()).group(1)


def test_the_image_holds_the_licence_of_the_app():
    copied = " ".join(re.findall(r"^COPY (?!--from)(.*)$", (ROOT / "Dockerfile").read_text(), re.M))
    assert "LICENSE" in copied.split()
    assert "GNU GENERAL PUBLIC LICENSE" in (ROOT / "LICENSE").read_text()[:200]
    assert not re.search(r"^LICENSE", (ROOT / ".dockerignore").read_text(), re.M)


def test_the_footer_links_to_the_notices_the_build_makes():
    footer = (FRONT / "src" / "components" / "AppFooter.tsx").read_text()
    assert f'LIBRARY_LICENCES = "/{_notices_file()}"' in footer and "href={LIBRARY_LICENCES}" in footer


def test_the_notices_are_shown_as_text_without_signing_in(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<!doctype html><p>app</p>")
    (tmp_path / _notices_file()).write_text("# Licenses\n")
    monkeypatch.setattr(main, "_static", tmp_path)
    with TestClient(main.app) as client:
        page = client.get(f"/{_notices_file()}")
    assert page.status_code == 200 and page.text == "# Licenses\n"
    assert page.headers["content-type"].startswith("text/plain")
