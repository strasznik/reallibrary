"""0.56: send to reader. The SMTP settings keep their password on the server, "Send to Kindle" mails the book's EPUB
(else PDF) through a real SMTP conversation with a local fake server, the size limit is checked before the job and
in it, a KEPUB for Kobo comes from kepubify (a stand-in script here: the real binary is in the image only), and the
conversion cache keeps one copy per file version."""

import base64
import email
import logging
import os
import smtplib
import socketserver
import sys
import threading
import time
from email import policy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs, settings_store
from app.db import session_scope
from app.models import Comic, Library, ReaderPrefs, User
from app.services import send_reader
from tests.test_regressions_0_04 import H, _signed_in, _user
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

PASSWORD = "smtp-secret-pa55word-0056"


# --- a fake SMTP server (plain socket, the real smtplib talks to it) ----------------------------------------------------

class _Handler(socketserver.StreamRequestHandler):
    def reply(self, line: str):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        srv = self.server
        self.reply("220 fake ESMTP")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            cmd = line.split(" ", 1)[0].upper()
            if cmd in ("EHLO", "HELO"):
                self.wfile.write(b"250-fake\r\n250-AUTH PLAIN LOGIN\r\n250 SIZE 100000000\r\n")
            elif cmd == "AUTH":
                parts = line.split(" ")
                creds = base64.b64decode(parts[2]).decode() if len(parts) > 2 else ""
                user, pw = creds.split("\0")[1:3] if creds.count("\0") == 2 else ("", "")
                if (user, pw) == (srv.user, srv.password):
                    srv.logins.append(user)
                    self.reply("235 ok")
                else:
                    self.reply("535 5.7.8 Authentication credentials invalid")
            elif cmd == "MAIL":
                srv.envelope = {"from": line, "to": []}
                self.reply("250 ok")
            elif cmd == "RCPT":
                srv.envelope["to"].append(line)
                self.reply("250 ok")
            elif cmd == "DATA":
                self.reply("354 go")
                data = []
                while True:
                    chunk = self.rfile.readline()
                    if chunk in (b".\r\n", b".\n", b""):
                        break
                    data.append(chunk[1:] if chunk.startswith(b"..") else chunk)
                srv.messages.append((srv.envelope, b"".join(data)))
                self.reply("250 queued")
            elif cmd == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


class FakeSMTP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.user, self.password = "mailer", PASSWORD
        self.messages: list = []
        self.logins: list = []
        self.envelope: dict = {}


@pytest.fixture()
def smtp():
    server = FakeSMTP()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    with session_scope() as db:
        send_reader.save_smtp(db, {"host": "127.0.0.1", "port": server.server_address[1], "security": "none",
                                   "user": "mailer", "password": PASSWORD, "from_addr": "library@example.org",
                                   "max_mb": 25})
    yield server
    server.shutdown()
    server.server_close()
    with session_scope() as db:
        settings_store.set_setting(db, send_reader.SETTING, None)
        db.commit()


def _books(db, libs):  # noqa: F811
    books = db.scalar(select(Library).where(Library.kind == "book"))
    if books is None:
        books = Library(name="Books", path=str(libs / "Books"), kind="book", sort_order=3)
        db.add(books)
        db.flush()
    return books


def _epub(db, libs, name, author="Ann Author"):  # noqa: F811
    books = _books(db, libs)
    path = Path(books.path) / author / name / f"{name}.epub"
    path.parent.mkdir(parents=True, exist_ok=True)
    bookfiles.make_epub(path, name, [author], chapters=3)
    return import_file(db, path)


class Ctx:
    job_id = 0

    def __init__(self):
        self.updates = []

    def update(self, **kw):
        self.updates.append(kw)

    def fail_item(self, *_a):
        pass


# --- SMTP settings -------------------------------------------------------------------------------------------------------

def test_smtp_password_never_leaves_the_server():
    from app.main import app

    _user("smtp-admin", "admin-pass-0056", admin=True)
    _user("smtp-reader", "reader-pass-0056")
    with TestClient(app) as client:
        _signed_in(client, "smtp-admin", "admin-pass-0056")
        r = client.put("/api/admin/smtp", headers=H, json={
            "host": "smtp.example.org", "port": 465, "security": "ssl", "user": "me@example.org",
            "password": PASSWORD, "from_addr": "me@example.org", "max_mb": 80})
        assert r.status_code == 200
        out = r.json()
        assert PASSWORD not in r.text and "password" not in out
        assert out["password_set"] is True and out["configured"] is True
        assert out["max_mb"] == 50  # never above Amazon's limit
        # saving without a password keeps it; an empty one too
        assert client.put("/api/admin/smtp", headers=H, json={"port": 587, "security": "starttls", "password": ""}).json()["password_set"]
        assert PASSWORD not in client.get("/api/admin/smtp").text
        assert PASSWORD not in client.get("/api/admin/settings").text  # not in the generic settings either
        with session_scope() as db:
            assert send_reader.smtp_settings(db)["password"] == PASSWORD
        # bad values: 400 with a reason
        assert client.put("/api/admin/smtp", headers=H, json={"port": 0}).status_code == 400
        assert client.put("/api/admin/smtp", headers=H, json={"security": "tls13"}).status_code == 400
        assert client.put("/api/admin/smtp", headers=H, json={"from_addr": "not an address"}).status_code == 400
        # the generic settings API cannot write it
        client.put("/api/admin/settings", headers=H, json={"send_smtp": {"host": "evil"}})
        with session_scope() as db:
            assert send_reader.smtp_settings(db)["host"] == "smtp.example.org"
        assert client.put("/api/admin/smtp", headers=H, json={"clear_password": True}).json()["password_set"] is False

        # other users: no SMTP settings at all
        client.cookies.clear()
        _signed_in(client, "smtp-reader", "reader-pass-0056")
        assert client.get("/api/admin/smtp").status_code == 403
        assert client.post("/api/admin/smtp/test", headers=H, json={"to": "x@example.org"}).status_code == 403
        me = client.get("/api/me/reader").json()
        assert "password" not in me and PASSWORD not in repr(me)
    with session_scope() as db:
        settings_store.set_setting(db, send_reader.SETTING, None)
        db.commit()


def test_test_email_goes_through_smtp_with_login(smtp):
    with session_scope() as db:
        send_reader.send_test(db, "someone@example.org")
    assert smtp.logins == ["mailer"]
    env, raw = smtp.messages[-1]
    assert "someone@example.org" in env["to"][0]
    msg = email.message_from_bytes(raw, policy=policy.default)
    assert msg["Subject"] == "RealLibrary: test e-mail" and "library@example.org" in msg["From"]


def test_wrong_password_is_a_reason_not_a_leak(smtp, caplog):
    with session_scope() as db:
        send_reader.save_smtp(db, {"password": "wrong-" + PASSWORD})
    caplog.set_level(logging.DEBUG)
    with session_scope() as db, pytest.raises(send_reader.SendError) as err:
        send_reader.send_test(db, "someone@example.org")
    assert "refused the user name or password" in str(err.value)
    assert PASSWORD not in caplog.text and PASSWORD not in str(err.value)
    assert "someone@example.org" not in caplog.text  # addresses are masked in the log


def test_not_configured_says_so():
    with session_scope() as db:
        settings_store.set_setting(db, send_reader.SETTING, None)
        db.commit()
        with pytest.raises(send_reader.SendError, match="not set up"):
            send_reader.send_test(db, "a@example.org")


def test_starttls_and_ssl_are_used_as_set(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, host, port, timeout=None, context=None):
            calls.append(("open", type(self).__name__, host, port))

        def ehlo(self):
            calls.append("ehlo")

        def starttls(self, context=None):
            calls.append("starttls")

        def login(self, user, password):
            calls.append(("login", user))

        def send_message(self, msg):
            calls.append("send")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class SMTP(Fake):
        pass

    class SMTP_SSL(Fake):  # noqa: N801
        pass

    monkeypatch.setattr(smtplib, "SMTP", SMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", SMTP_SSL)
    cfg = send_reader.DEFAULT_SMTP | {"host": "mail.example.org", "from_addr": "a@example.org", "user": "a"}
    send_reader.send_mail(cfg | {"security": "starttls", "port": 587}, "b@example.org", "s", "b")
    assert calls[0] == ("open", "SMTP", "mail.example.org", 587) and "starttls" in calls and ("login", "a") in calls
    calls.clear()
    send_reader.send_mail(cfg | {"security": "ssl", "port": 465}, "b@example.org", "s", "b")
    assert calls[0] == ("open", "SMTP_SSL", "mail.example.org", 465) and "starttls" not in calls
    calls.clear()
    send_reader.send_mail(cfg | {"security": "none", "port": 25, "user": ""}, "b@example.org", "s", "b")
    assert "starttls" not in calls and not any(isinstance(c, tuple) and c[0] == "login" for c in calls)


# --- Send to Kindle ---------------------------------------------------------------------------------------------------------

def test_send_to_kindle_mails_the_epub(libs, smtp):  # noqa: F811
    uid = _user("kindle-reader", "reader-pass-0056")
    with session_scope() as db:
        book = _epub(db, libs, "Mailed Novel")
        db.commit()
        book_id = book.id
        assert send_reader.kindle_check(db, book, db.get(User, uid))["setup"] == "address"
        send_reader.set_kindle_address(db, uid, "reader_123@kindle.com")
        check = send_reader.kindle_check(db, book, db.get(User, uid))
        assert check["ok"] and check["ext"] == ".epub"
    out = jobs.HANDLERS["send_to_kindle"](Ctx(), {"comic_id": book_id, "user_id": uid, "by": "kindle-reader"})
    assert out.startswith("Sent to Kindle: Mailed Novel")
    assert "reader_123" not in out  # the address stays out of job messages
    env, raw = smtp.messages[-1]
    assert "reader_123@kindle.com" in env["to"][0]
    msg = email.message_from_bytes(raw, policy=policy.default)
    parts = [p for p in msg.iter_attachments()]
    assert len(parts) == 1
    assert parts[0].get_filename() == "Mailed Novel.epub" and parts[0].get_content_type() == "application/epub+zip"
    with session_scope() as db:
        assert parts[0].get_content() == Path(db.get(Comic, book_id).path).read_bytes()


def test_send_to_kindle_api_and_size_limit(libs, smtp, monkeypatch):  # noqa: F811
    from app.main import app

    uid = _user("kindle-api", "reader-pass-0056")
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, p=None, **kw: queued.append((t, p, kw)) or 4242)
    with session_scope() as db:
        book_id = _epub(db, libs, "Sized Novel").id
        db.commit()
    with TestClient(app) as client:
        _signed_in(client, "kindle-api", "reader-pass-0056")
        info = client.get(f"/api/comics/{book_id}/send-info").json()
        assert info["kindle"]["ok"] is False and info["kindle"]["setup"] == "address"
        assert client.post(f"/api/comics/{book_id}/send/kindle", headers=H).status_code == 409
        assert client.put("/api/me/reader", headers=H, json={"kindle_email": "nope"}).status_code == 400
        assert client.put("/api/me/reader", headers=H, json={"kindle_email": "reader@kindle.com"}).json()["kindle_email"] == "reader@kindle.com"
        r = client.post(f"/api/comics/{book_id}/send/kindle", headers=H)
        assert r.status_code == 200 and r.json() == {"job_id": 4242}
        assert queued[-1][0] == "send_to_kindle" and queued[-1][1] == {"comic_id": book_id, "user_id": uid, "by": "kindle-api"}
        assert queued[-1][2] == {"by_owner": True}  # the owner's tier on the main lane
        assert "reader@kindle.com" not in repr(queued)  # never in job params

        # a file over the limit: refused before the job, with the sizes
        with session_scope() as db:
            send_reader.save_smtp(db, {"max_mb": 1})
            db.get(Comic, book_id).file_size = 3 * 1024 * 1024
            db.commit()
        r = client.post(f"/api/comics/{book_id}/send/kindle", headers=H)
        assert r.status_code == 413 and "at most 1 MB" in r.json()["detail"]
        kindle = client.get(f"/api/comics/{book_id}/send-info").json()["kindle"]
        assert kindle["too_big"] is True and kindle["max_mb"] == 1
        # the limit is about the e-mail, in which a file takes a third more
        with session_scope() as db:
            db.get(Comic, book_id).file_size = 800_000
        kindle = client.get(f"/api/comics/{book_id}/send-info").json()["kindle"]
        assert kindle["too_big"] is True and kindle["size"] == 800_000 and kindle["mailed"] > 1024 * 1024
        with session_scope() as db:
            db.get(Comic, book_id).file_size = 760_000
        assert client.get(f"/api/comics/{book_id}/send-info").json()["kindle"]["ok"] is True
    # and in the job (the file may have grown since)
    with session_scope() as db:
        path = Path(db.get(Comic, book_id).path)
    big = path.read_bytes() + os.urandom(1_200_000)
    path.write_bytes(big)
    with pytest.raises(send_reader.SendError, match="at most 1 MB"):
        jobs.HANDLERS["send_to_kindle"](Ctx(), {"comic_id": book_id, "user_id": uid})


def test_mails_wait_in_a_limited_number(libs, smtp):  # noqa: F811
    from app.main import app

    _user("kindle-many", "reader-pass-0056")
    with session_scope() as db:
        send_reader.save_smtp(db, {"max_mb": 25})
        books = [_epub(db, libs, f"Many Novel {n}").id for n in range(21)]
        db.commit()
    try:
        with TestClient(app) as client:
            _signed_in(client, "kindle-many", "reader-pass-0056")
            assert client.put("/api/me/reader", headers=H, json={"kindle_email": "many@kindle.com"}).status_code == 200
            answers = [client.post(f"/api/comics/{id_}/send/kindle", headers=H) for id_ in books]
            assert [r.status_code for r in answers] == [200] * 20 + [429]
            assert answers[-1].json()["detail"] == send_reader.MANY_WAITING
    finally:
        with session_scope() as db:
            for job in db.scalars(select(jobs.Job).where(jobs.Job.type == "send_to_kindle", jobs.Job.status == "queued")):
                job.status = "done"


@pytest.mark.parametrize("size", [1, 56, 57, 58, 1000, 100_001])
def test_the_size_of_a_file_in_an_e_mail(size):
    encoded = len(base64.encodebytes(b"x" * size).replace(b"\n", b"\r\n"))
    assert 0 <= encoded - send_reader._mailed(size) <= 6  # the last line


def test_a_title_with_a_line_break_is_sent(smtp):
    with session_scope() as db:
        cfg = send_reader.smtp_settings(db)
    send_reader.send_mail(cfg, "reader@example.org", "A Title\nIn Two\r\n Lines", "body")
    assert email.message_from_bytes(smtp.messages[-1][1], policy=policy.default)["Subject"] == "A Title In Two Lines"


def test_kindle_takes_epub_then_pdf_and_says_why_not(libs):  # noqa: F811
    with session_scope() as db:
        books = _books(db, libs)
        folder = Path(books.path) / "Mo Author" / "Mobi Only"
        folder.mkdir(parents=True, exist_ok=True)
        bookfiles.make_mobi(folder / "Mobi Only.mobi", "Mobi Only", "Mo Author")
        mobi = import_file(db, folder / "Mobi Only.mobi")
        db.commit()
        plan = send_reader.plan_kindle(db, mobi)
        if send_reader.tools()["ebook_convert"]:
            assert plan["convert"] == "epub"
        else:
            assert "neither" in plan["reason"] and "calibre" in plan["reason"]


def test_reader_job_status_is_the_users_own(libs, monkeypatch):  # noqa: F811
    from app.main import app
    from app.models import Job

    a = _user("job-owner", "reader-pass-0056")
    _user("job-other", "reader-pass-0056")
    with session_scope() as db:
        job = Job(type="send_to_kindle", params_json=f'{{"comic_id": 1, "user_id": {a}}}', status="failed",
                  message="E-mail is not set up")
        db.add(job)
        db.flush()
        jid = job.id
    with TestClient(app) as client:
        _signed_in(client, "job-owner", "reader-pass-0056")
        assert client.get(f"/api/reader/jobs/{jid}").json()["message"] == "E-mail is not set up"
        client.cookies.clear()
        _signed_in(client, "job-other", "reader-pass-0056")
        assert client.get(f"/api/reader/jobs/{jid}").status_code == 404


# --- Kobo: KEPUB ---------------------------------------------------------------------------------------------------------------

@pytest.fixture()
def fake_kepubify(tmp_path, monkeypatch):
    """A stand-in for kepubify (the real one is a pinned binary in the image): `kepubify -o OUT IN` writes OUT."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "kepubify"
    script.write_text('#!/bin/sh\n[ "$1" = "-o" ] || exit 2\n{ printf "KEPUB:"; cat "$3"; } > "$2"\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    yield script


def test_kobo_without_kepubify_offers_the_epub(libs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(send_reader, "_which", lambda name: None)
    with session_scope() as db:
        book = _epub(db, libs, "Plain Kobo")
        db.commit()
        check = send_reader.kobo_check(db, book)
        assert check["ok"] and check["ready"] and check["ext"] == ".epub" and check["convert"] is None


def test_kobo_kepub_is_converted_cached_and_served(libs, fake_kepubify):  # noqa: F811
    from app.main import app

    _user("kobo-reader", "reader-pass-0056")
    with session_scope() as db:
        book = _epub(db, libs, "Kobo Novel")
        db.commit()
        book_id = book.id
        check = send_reader.kobo_check(db, book)
        assert check == {"ok": True, "ext": ".kepub.epub", "convert": "kepub", "ready": False, "file_id": book_id,
                         "kepubify": True}
        original = Path(book.path).read_bytes()
    out = jobs.HANDLERS["convert_book"](Ctx(), {"comic_id": book_id, "user_id": 1})
    assert out.startswith("Ready for Kobo: Kobo Novel.kepub.epub")
    with session_scope() as db:
        book = db.get(Comic, book_id)
        cached = send_reader.ready(book, "kepub")
        assert cached is not None and cached.parent == send_reader.cache_root()
        assert cached.read_bytes() == b"KEPUB:" + original
        assert Path(book.path).read_bytes() == original  # the library file is only read
    with TestClient(app) as client:
        _signed_in(client, "kobo-reader", "reader-pass-0056")
        assert client.get(f"/api/comics/{book_id}/send-info").json()["kobo"]["ready"] is True
        assert client.post(f"/api/comics/{book_id}/convert/kobo", headers=H).json() == {"ready": True}
        r = client.get(f"/api/comics/{book_id}/converted/kobo")
        assert r.status_code == 200 and r.content == b"KEPUB:" + original
        assert "Kobo%20Novel.kepub.epub" in r.headers["content-disposition"] or "Kobo Novel.kepub.epub" in r.headers["content-disposition"]
    # the file changed: its old copy is not used, and goes when the new one is made
    with session_scope() as db:
        book = db.get(Comic, book_id)
        book.file_mtime = book.file_mtime + 10
        db.commit()
        assert send_reader.ready(book, "kepub") is None
        new = send_reader.convert(book, "kepub")
        assert new != cached and not cached.exists()


def test_conversion_cache_prunes_old_and_oversized(monkeypatch, tmp_path):
    root = tmp_path / "cache" / "convert"
    root.mkdir(parents=True)
    monkeypatch.setattr(send_reader, "cache_root", lambda: root)
    old = root / "999001-1-1.kepub.epub"
    old.write_bytes(b"x" * 10)
    stale = time.time() - (send_reader.CACHE_DAYS + 1) * 86400
    os.utime(old, (stale, stale))
    fresh = [root / f"999002-{i}-1.kepub.epub" for i in range(3)]
    for i, p in enumerate(fresh):
        p.write_bytes(b"y" * 100)
        os.utime(p, (time.time() - 100 + i, time.time() - 100 + i))
    leftover = root / ".rc-999003-1-1.kepub.epub"
    leftover.write_bytes(b"z")
    os.utime(leftover, (stale, stale))
    cut_off, running = root / ".rc-convert-999004", root / ".rc-convert-999005"
    for folder in (cut_off, running):
        folder.mkdir()
        (folder / "book.epub").write_bytes(b"w")
    os.utime(cut_off, (stale, stale))
    outside = root.parent / "keep-me.txt"
    outside.write_text("not ours")
    monkeypatch.setattr(send_reader, "CACHE_MAX_BYTES", 250)
    send_reader.prune()
    assert not old.exists() and not leftover.exists() and not cut_off.exists()
    assert (running / "book.epub").exists()  # a conversion of today
    assert not fresh[0].exists() and fresh[1].exists() and fresh[2].exists()  # the oldest went first
    assert outside.exists()


def test_only_library_books_can_be_sent(libs):  # noqa: F811
    from app.main import app
    from tests.test_trash_and_dump import make_cbz

    _user("send-comic", "reader-pass-0056")
    path = make_cbz(libs / "Comics" / "Marvel" / "Sendable" / "Sendable 001 (2020).cbz")
    with session_scope() as db:
        comic_id = import_file(db, path).id
        db.commit()
    with TestClient(app) as client:
        _signed_in(client, "send-comic", "reader-pass-0056")
        assert client.get(f"/api/comics/{comic_id}/send-info").status_code == 400
        assert client.post(f"/api/comics/{comic_id}/send/kindle", headers=H).status_code == 400


def test_reader_prefs_go_with_the_user():
    uid = _user("prefs-gone", "reader-pass-0056")
    with session_scope() as db:
        send_reader.set_kindle_address(db, uid, "gone@kindle.com")
        db.delete(db.get(User, uid))
        db.commit()
        assert db.get(ReaderPrefs, uid) is None
