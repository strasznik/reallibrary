"""``services/ocr.py``: how tesseract is started (its reading is tesseract's own)."""

import subprocess
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services import collected, language, ocr


@pytest.fixture
def started(monkeypatch):
    calls = []

    def run(command, **kw):
        calls.append((command, kw))
        picture = next(x for x in command if x.endswith((".pgm", ".png")))
        with Image.open(picture) as img:  # the picture is there and whole while tesseract runs
            calls[-1] += ((img.size, img.mode),)
        return SimpleNamespace(stdout="Collects Example Hero #1-6 ż".encode())

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("OMP_THREAD_LIMIT", raising=False)
    ocr._command.cache_clear()
    yield calls
    ocr._command.cache_clear()


def test_one_thread_and_a_low_priority(started, monkeypatch, tmp_path):
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    assert collected._tesseract(Image.new("RGB", (40, 60)), "eng", "11") == "Collects Example Hero #1-6 ż"
    command, kw, picture = started[0]
    assert command[:4] == ["nice", "-n", "10", "tesseract"] and command[5:] == ["stdout", "-l", "eng", "--psm", "11"]
    assert kw["env"]["OMP_THREAD_LIMIT"] == "1" and kw["timeout"] == 120 and "PATH" in kw["env"]
    assert picture == ((40, 60), "L")
    page = tmp_path / "page.png"
    Image.new("L", (10, 10)).save(page)
    language._tesseract(page, ["--psm", "0"])
    assert started[1][0][3:] == ["tesseract", str(page), "stdout", "--psm", "0"]
    assert started[1][1]["env"]["OMP_THREAD_LIMIT"] == "1"


def test_the_installation_may_give_it_more_threads_and_nice_may_be_missing(started, monkeypatch):
    monkeypatch.setenv("OMP_THREAD_LIMIT", "3")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    collected._tesseract(Image.new("L", (10, 10)), "eng", "3")
    assert started[0][0][0] == "tesseract" and started[0][1]["env"]["OMP_THREAD_LIMIT"] == "3"


@pytest.mark.parametrize("error", [subprocess.TimeoutExpired("tesseract", 1), FileNotFoundError("tesseract")])
def test_a_run_that_fails_reads_nothing(monkeypatch, error):
    def run(*_a, **_kw):
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    assert ocr.text("page.pgm", [], 1) == ""


@pytest.mark.parametrize("language, configured, used", [
    ("en", "eng+pol", "eng"), ("en", "pol+eng", "eng"), ("en", "eng", "eng"),
    ("en", "pol", "pol"),  # English was not chosen for this library
    ("pl", "eng+pol", "eng+pol"), (None, "eng+pol", "eng+pol"), ("ja", "eng+jpn", "eng+jpn"),
])
def test_an_english_book_is_read_with_english_alone(language, configured, used):
    assert collected.langs_for(SimpleNamespace(language=language), configured) == used
