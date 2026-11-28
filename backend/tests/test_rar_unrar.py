"""0.39: RAR archives bsdtar cannot decode (solid RAR4, old compression: "Prefix found") are read with RARLAB's
unrar; bsdtar stays the first choice and unar is never used."""
from types import SimpleNamespace

import pytest

from app.services import archive


def _container(tmp_path):
    c = archive.RarContainer.__new__(archive.RarContainer)
    c.path = tmp_path / "x.cbr"
    return c


def _write_members(cmd, data=b"x"):
    """What a real extractor does: the listed members appear in the destination."""
    if cmd[0].endswith("bsdtar") and "-C" in cmd:
        dest = cmd[cmd.index("-C") + 1]
        names = open(cmd[cmd.index("-T") + 1], encoding="utf-8").read().splitlines()
        names = [n.replace("\\", "") for n in names]
    elif cmd[0].endswith("unrar") and cmd[1] == "x":
        dest = cmd[-1]
        listed = [a for a in cmd if a.startswith("-n@")]
        names = open(listed[0][3:], encoding="utf-8").read().splitlines() if listed else []
    else:
        return
    import os

    for n in names:
        os.makedirs(os.path.dirname(os.path.join(dest, n)) or dest, exist_ok=True)
        with open(os.path.join(dest, n), "wb") as fh:
            fh.write(data)


@pytest.fixture
def both_tools(monkeypatch):
    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")


def test_rarfile_never_prefers_unrar_or_unar_when_bsdtar_is_there(monkeypatch, both_tools):
    seen = {}
    monkeypatch.setattr(archive.rarfile, "tool_setup", lambda **kw: seen.update(kw))
    archive._prefer_bsdtar()
    assert seen["bsdtar"] is True and seen["unrar"] is False and seen["unar"] is False
    assert seen["sevenzip"] is False and seen["sevenzip2"] is False


def test_unrar_alone_is_rarfiles_tool_without_bsdtar_but_never_unar(monkeypatch):
    monkeypatch.setattr(archive, "BSDTAR", None)
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    seen = {}
    monkeypatch.setattr(archive.rarfile, "tool_setup", lambda **kw: seen.update(kw))
    archive._prefer_bsdtar()
    assert seen["unrar"] is True and seen["unar"] is False


def test_bsdtar_is_tried_first_and_unrar_only_after_it_fails(monkeypatch, tmp_path, both_tools):
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd[0])
        if cmd[0].endswith("bsdtar"):
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"bsdtar: RAR solid archive support unavailable.")
        return SimpleNamespace(returncode=0, stdout=b"page bytes", stderr=b"")

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    c = _container(tmp_path)
    assert c.read("001.jpg") == b"page bytes"
    assert calls == ["/usr/bin/bsdtar", "/usr/bin/unrar"]
    assert c.read("002.jpg") == b"page bytes"  # the same archive: straight to unrar, not decompressed twice
    assert calls == ["/usr/bin/bsdtar", "/usr/bin/unrar", "/usr/bin/unrar"]


def test_a_file_bsdtar_reads_never_touches_unrar(monkeypatch, tmp_path, both_tools):
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd[0])
        _write_members(cmd)
        return SimpleNamespace(returncode=0, stdout=b"ok", stderr=b"")

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    c = _container(tmp_path)
    assert c.read("001.jpg") == b"ok"
    c.extract_pages(tmp_path / "out", ["001.jpg", "002.jpg"])
    assert calls == ["/usr/bin/bsdtar", "/usr/bin/bsdtar"]


def test_unrar_extract_uses_a_utf8_include_list_and_ends_switches(monkeypatch, tmp_path, both_tools):
    cmds = []

    def fake_run(cmd, **_kw):
        cmds.append(cmd)
        if cmd[0].endswith("bsdtar"):
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"Prefix found")
        listed = [a for a in cmd if a.startswith("-n@")]
        cmds.append(open(listed[0][3:], encoding="utf-8").read() if listed else "")
        _write_members(cmd)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    c = _container(tmp_path)
    c.extract_pages(tmp_path / "out", ["Wiedźmin/001.jpg", "-rf.jpg"])
    unrar = cmds[1]
    assert unrar[:2] == ["/usr/bin/unrar", "x"] and "-p-" in unrar and "-cfg-" in unrar and "-scfl" in unrar
    assert unrar.index("--") < unrar.index(str(c.path))  # "-rf.jpg" can never be read as a switch
    assert unrar[-1].endswith("/out/")
    assert cmds[2] == "Wiedźmin/001.jpg\n-rf.jpg\n"


def test_unrar_failure_is_an_archive_error(monkeypatch, tmp_path, both_tools):
    monkeypatch.setattr(archive.subprocess, "run",
                        lambda cmd, **_kw: SimpleNamespace(returncode=3, stdout=b"", stderr=b"CRC failed"))
    with pytest.raises(archive.ArchiveError, match="unrar"):
        _container(tmp_path).read("001.jpg")


def test_without_unrar_a_bsdtar_failure_stays_the_error(monkeypatch, tmp_path):
    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", None)
    monkeypatch.setattr(archive.subprocess, "run",
                        lambda cmd, **_kw: SimpleNamespace(returncode=1, stdout=b"", stderr=b"solid unavailable"))
    with pytest.raises(archive.ArchiveError, match="solid unavailable"):
        _container(tmp_path).read("001.jpg")


def test_unar_is_never_called_anywhere():
    import pathlib

    src = pathlib.Path(archive.__file__).read_text()
    assert 'which("unar")' not in src and "unar=True" not in src


def test_extractors_run_with_a_timeout_scaled_to_the_file(monkeypatch, tmp_path, both_tools):
    """0.45: bsdtar and unrar had no timeout; a hung extractor held the main lane. 120 s + 60 s per GB."""
    seen = []

    def fake_run(cmd, **kw):
        seen.append(kw.get("timeout"))
        return SimpleNamespace(returncode=0, stdout=b"page bytes", stderr=b"")

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    c = _container(tmp_path)
    with open(c.path, "wb") as fh:  # a sparse 2 GB file: only its size counts
        fh.truncate(2 * 1024 ** 3)
    assert archive.tool_timeout(c.path) == pytest.approx(archive.TOOL_TIMEOUT_FLOOR + 2 * archive.TOOL_TIMEOUT_PER_GB)
    assert archive.tool_timeout(tmp_path / "gone.cbr") == archive.TOOL_TIMEOUT_FLOOR
    c.read("001.jpg")
    c._unrar(["p", "-inul"], ["001.jpg"])
    assert seen and all(t == pytest.approx(240.0) for t in seen)


@pytest.mark.parametrize("tool", ["bsdtar", "unrar"])
def test_a_timeout_is_no_unreadable_file_and_no_bsdtar_failure(monkeypatch, tmp_path, both_tools, tool):
    """A timeout (the tool is killed) is an OSError of this machine or moment (ETIMEDOUT), never "unreadable": the
    file is read again later, and a bsdtar timeout does not mark the archive as one only unrar reads."""
    import errno
    import subprocess

    from app.services import unreadable

    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(archive.subprocess, "run", fake_run)
    c = _container(tmp_path)
    with pytest.raises(OSError) as exc:
        if tool == "bsdtar":
            c._extract_with_bsdtar(tmp_path / "out", ["001.jpg"])
        else:
            c._extract_with_unrar(tmp_path / "out", ["001.jpg"])
    assert exc.value.errno == errno.ETIMEDOUT and not isinstance(exc.value, archive.ArchiveError)
    assert not unreadable.is_read_error(exc.value)
    assert "_bsdtar_state" not in c.__dict__  # not remembered as a file bsdtar cannot read
