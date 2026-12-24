"""0.56: send a book to an e-reader.

Kindle: Amazon's Send to Kindle takes a document by e-mail at the user's own ``...@kindle.com`` address, only from
a sender on the account's "Approved Personal Document E-mail List". Amazon's help pages (at the time of writing) list
the accepted types as EPUB, PDF, TXT, RTF, HTML and images (MOBI/AZW are no longer listed: EPUB is how a book
goes), and for e-mail "a total size of 50 MB or less" and up to 25 attachments. So a book goes as its EPUB, else its
PDF (another format of the same book counts); a MOBI/AZW3/FB2-only book is converted to EPUB first, only when
calibre's ``ebook-convert`` is installed (it is not in the image: ~800 MB). The mail is sent through the SMTP server
the admin set up (setting ``send_smtp``, its own endpoints; the password never leaves the server); ``max_mb``
(default 25: what common mail servers accept, Amazon's 50 at most) is the size of the whole e-mail, a third more than the
file; it is checked before the job is queued and again before the mail goes.

Kobo: no e-mail delivery. "Download for Kobo" converts the EPUB to KEPUB (Kobo's own reader: page numbers,
statistics) with kepubify (a static binary pinned in the Dockerfile); without it the plain EPUB is offered. A Kobo
running KOReader needs none of this: KOReader reads EPUB and has the app's OPDS catalogue and KOReader sync.

Both run as jobs on the main lane (they read a whole library file, the user's tier 2): ``send_to_kindle`` (never
resumed by itself after a restart: a mail is not sent twice unasked) and ``convert_book`` (side-effect free).
Converted files are kept in ``<data>/cache/convert/`` (``<id>-<size>-<mtime>.<target>``: a changed file never gets
an old copy), at most ``CACHE_MAX_BYTES``, unused ones removed after ``CACHE_DAYS``; the library file itself is
only read."""

from __future__ import annotations

import logging
import os
import re
import shutil
import smtplib
import ssl
import subprocess
import tempfile
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import iostats, settings_store
from ..config import get_config
from ..models import FMT_ATTACHMENT, KIND_BOOK, ROLE_FORMAT, Comic, ReaderPrefs, User

log = logging.getLogger(__name__)

SETTING = "send_smtp"
SECURITY = ("starttls", "ssl", "none")
DEFAULT_SMTP = {"host": "", "port": 587, "security": "starttls", "user": "", "password": "", "from_addr": "",
                "max_mb": 25}
AMAZON_MAX_MB = 50  # Amazon: "Send a total size of 50 MB or less" per e-mail
# Amazon's list of Send to Kindle types (help page "Learn About Sending Documents to Your Kindle Library")
KINDLE_EXTS = (".epub", ".pdf", ".txt", ".rtf", ".htm", ".html")
KINDLE_PREFERRED = (".epub", ".pdf", ".txt", ".rtf", ".html", ".htm")
CONVERTIBLE = (".mobi", ".azw3", ".azw", ".fb2", ".docx", ".odt", ".lit", ".pdb", ".prc")  # by ebook-convert only
SMTP_TIMEOUT = 60
CONVERT_TIMEOUT = 600
CACHE_DAYS = 14
CACHE_MAX_BYTES = 2 * 1024 ** 3
EMAIL = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[A-Za-z]{2,}$")

MANY_WAITING = "20 of your books are still waiting to be sent. Try again when some of them are out."

TARGET_EXT = {"kepub": ".kepub.epub", "epub": ".epub"}


class SendError(Exception):
    """A reason shown to the user (English, translated in the UI)."""


# --- SMTP settings ---------------------------------------------------------------------------------------------------

def smtp_settings(db: Session) -> dict:
    stored = settings_store.get_setting(db, SETTING)
    return DEFAULT_SMTP | (stored if isinstance(stored, dict) else {})


def configured(cfg: dict) -> bool:
    return bool(cfg.get("host") and cfg.get("from_addr"))


def public_smtp(db: Session) -> dict:
    """What the admin panel sees: everything but the password (``password_set`` only)."""
    cfg = smtp_settings(db)
    out = {k: v for k, v in cfg.items() if k != "password"}
    return out | {"password_set": bool(cfg.get("password")), "configured": configured(cfg),
                  "amazon_max_mb": AMAZON_MAX_MB, "tools": tools()}


def save_smtp(db: Session, body: dict) -> dict:
    """Stores the admin's SMTP settings. ``password`` empty or absent keeps the stored one; ``clear_password: true``
    removes it. ValueError with a reason for a bad value."""
    settings_store.set_setting(db, SETTING, checked_smtp(smtp_settings(db), body))
    db.commit()
    return public_smtp(db)


def checked_smtp(cfg: dict, body: dict) -> dict:
    """``cfg`` with the values of ``body`` checked, nothing saved (the setup wizard checks before Finish
    and tests a server it has not saved). ValueError with a reason."""
    new = dict(cfg)
    if "host" in body:
        host = str(body.get("host") or "").strip()
        if host and not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", host):
            raise ValueError("SMTP server: a host name or an IP address")
        new["host"] = host
    if "port" in body:
        try:
            port = int(body.get("port"))
        except (TypeError, ValueError):
            raise ValueError("SMTP port: a number from 1 to 65535") from None
        if not 1 <= port <= 65535:
            raise ValueError("SMTP port: a number from 1 to 65535")
        new["port"] = port
    if "security" in body:
        if body.get("security") not in SECURITY:
            raise ValueError("SMTP security: starttls, ssl or none")
        new["security"] = body["security"]
    if "user" in body:
        new["user"] = str(body.get("user") or "").strip()[:254]
    if "from_addr" in body:
        sender = str(body.get("from_addr") or "").strip()
        if sender and not EMAIL.match(sender):
            raise ValueError("Sender address: an e-mail address")
        new["from_addr"] = sender
    if "max_mb" in body:
        try:
            max_mb = int(body.get("max_mb"))
        except (TypeError, ValueError):
            raise ValueError("Largest e-mail: a number of MB") from None
        new["max_mb"] = min(AMAZON_MAX_MB, max(1, max_mb))
    if body.get("clear_password"):
        new["password"] = ""
    password = body.get("password")
    if isinstance(password, str) and password:
        new["password"] = password
    return new


# --- the user's own Kindle address -----------------------------------------------------------------------------------

def kindle_address(db: Session, user_id: int) -> str:
    prefs = db.get(ReaderPrefs, user_id)
    return (prefs.kindle_email or "") if prefs else ""


def set_kindle_address(db: Session, user_id: int, address: str) -> str:
    address = (address or "").strip()
    if address and not EMAIL.match(address):
        raise ValueError("Kindle address: an e-mail address (it ends with @kindle.com)")
    prefs = db.get(ReaderPrefs, user_id)
    if prefs is None:
        prefs = ReaderPrefs(user_id=user_id)
        db.add(prefs)
    prefs.kindle_email = address or None
    db.commit()
    return address


def mask(address: str) -> str:
    """"name@kindle.com" -> "na…@kindle.com" (for messages; the full address only on the user's own page)."""
    if "@" not in address:
        return ""
    local, domain = address.split("@", 1)
    return f"{local[:2]}…@{domain}"


# --- tools ---------------------------------------------------------------------------------------------------------

def _which(name: str) -> str | None:
    return shutil.which(name)


def tools() -> dict:
    return {"kepubify": bool(_which("kepubify")), "ebook_convert": bool(_which("ebook-convert"))}


# --- which file goes ---------------------------------------------------------------------------------------------------

def book_files(db: Session, comic: Comic) -> list[Comic]:
    """The book's own row and its other formats (never attachments), the book first. 0.59: of each format only its
    default quality version (services/book_versions.served): Send to Kindle and Kobo send that one."""
    from .book_versions import served

    main = db.get(Comic, comic.book_id) if comic.book_id else comic
    if main is None:
        main = comic
    rows = [main] + list(db.scalars(select(Comic).where(Comic.book_id == main.id, Comic.file_role == ROLE_FORMAT,
                                                        Comic.missing.is_(False), Comic.trashed.is_(False))))
    return served([c for c in rows if not c.missing and not c.trashed and c.format != FMT_ATTACHMENT], main.id)


def _pick(files: list[Comic], exts: tuple[str, ...]) -> Comic | None:
    for ext in exts:
        for c in files:
            if c.file_ext == ext:
                return c
    return None


def is_book(comic: Comic) -> bool:
    return comic.library is not None and comic.library.kind == KIND_BOOK and comic.format != FMT_ATTACHMENT


def plan_kindle(db: Session, comic: Comic) -> dict:
    """{"file": Comic, "convert": None|"epub"} or {"reason": ...}."""
    files = book_files(db, comic)
    direct = _pick(files, KINDLE_PREFERRED)
    if direct is not None:
        return {"file": direct, "convert": None}
    other = _pick(files, CONVERTIBLE)
    if other is not None:
        if tools()["ebook_convert"]:
            return {"file": other, "convert": "epub"}
        return {"reason": "Kindle takes EPUB or PDF; this book has neither, and converting needs calibre (not installed)"}
    return {"reason": "Kindle takes EPUB or PDF; this book has neither"}


def plan_kobo(db: Session, comic: Comic) -> dict:
    """{"file", "convert": "kepub"|None, "ext"} or {"reason"}. KEPUB from an EPUB with kepubify; without kepubify the
    EPUB as it is; another format: EPUB by ebook-convert first (only when installed)."""
    files = book_files(db, comic)
    t = tools()
    epub = _pick(files, (".epub", ".kepub"))
    if epub is not None:
        if epub.file_ext == ".kepub" or not t["kepubify"]:
            return {"file": epub, "convert": None, "ext": epub.file_ext}
        return {"file": epub, "convert": "kepub", "ext": TARGET_EXT["kepub"]}
    other = _pick(files, CONVERTIBLE)
    if other is not None and t["ebook_convert"]:
        return {"file": other, "convert": "kepub" if t["kepubify"] else "epub",
                "ext": TARGET_EXT["kepub" if t["kepubify"] else "epub"]}
    pdf = _pick(files, (".pdf",))
    if pdf is not None:
        return {"file": pdf, "convert": None, "ext": ".pdf"}  # Kobo opens PDF itself
    return {"reason": "Kobo needs an EPUB (or a PDF); this book has neither"}


# --- conversion cache -------------------------------------------------------------------------------------------------

def cache_root() -> Path:
    return get_config().cache_dir / "convert"


def cached_path(comic: Comic, target: str) -> Path:
    stamp = f"{comic.file_size}-{int(comic.file_mtime or 0)}"
    return cache_root() / f"{comic.id}-{stamp}{TARGET_EXT[target]}"


def ready(comic: Comic, target: str) -> Path | None:
    path = cached_path(comic, target)
    return path if path.is_file() and path.stat().st_size > 0 else None


def prune(now: float | None = None) -> int:
    """Removes converted copies unused for CACHE_DAYS, then the oldest until the folder is under CACHE_MAX_BYTES,
    and half-written temporary files older than a day. Only this folder is touched."""
    root = cache_root()
    if not root.is_dir():
        return 0
    now = now or time.time()
    entries = []
    removed = 0
    for path in root.iterdir():
        try:
            st = path.stat()
        except OSError:
            continue
        if not path.is_file():
            if path.name.startswith(".rc-convert-") and st.st_mtime < now - 86400 and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)  # the work folder of a conversion that was cut off
                removed += 1
            continue
        if path.name.startswith(".rc-") and st.st_mtime < now - 86400 or \
                not path.name.startswith(".rc-") and st.st_atime < now - CACHE_DAYS * 86400 and st.st_mtime < now - CACHE_DAYS * 86400:
            path.unlink(missing_ok=True)
            removed += 1
            continue
        if not path.name.startswith(".rc-"):
            entries.append((max(st.st_atime, st.st_mtime), st.st_size, path))
    total = sum(e[1] for e in entries)
    for _used, size, path in sorted(entries):
        if total <= CACHE_MAX_BYTES:
            break
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


def _drop_older(comic: Comic, keep: Path) -> None:
    for old in cache_root().glob(f"{comic.id}-*"):
        if old != keep:
            old.unlink(missing_ok=True)


def _run(cmd: list[str]) -> None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=CONVERT_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SendError("The conversion took too long") from None
    except OSError as exc:
        raise SendError(f"The converter could not start: {exc.strerror or exc}") from None
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or [""]
        raise SendError(f"The conversion failed: {tail[0][:200]}")


def convert(comic: Comic, target: str) -> Path:
    """The converted copy of ``comic`` ("kepub" or "epub"), from the cache or made now. The library file is only
    read; the work happens in a hidden temporary file in the cache folder, renamed when complete."""
    hit = ready(comic, target)
    if hit is not None:
        os.utime(hit)  # used now: the cleanup keeps it
        return hit
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True)
    dest = cached_path(comic, target)
    source = Path(comic.path)
    if not source.is_file():
        raise SendError("The file is missing from disk")
    iostats.record("file_read")
    with tempfile.TemporaryDirectory(prefix=".rc-convert-", dir=root) as tmp:
        work = Path(tmp)
        epub = source
        if comic.file_ext not in (".epub", ".kepub"):
            tool = _which("ebook-convert")
            if not tool:
                raise SendError("Converting this format needs calibre (not installed)")
            epub = work / "book.epub"
            _run([tool, str(source), str(epub)])
        if target == "kepub":
            tool = _which("kepubify")
            if not tool:
                raise SendError("kepubify is not installed")
            out = work / "book.kepub.epub"
            _run([tool, "-o", str(out), str(epub)])
        else:
            out = epub if epub != source else None
        if out is None or not out.is_file() or out.stat().st_size == 0:
            raise SendError("The conversion gave no file")
        part = root / f".rc-{dest.name}"
        shutil.copyfile(out, part)
        os.replace(part, dest)
    _drop_older(comic, dest)
    return dest


def download_name(comic: Comic, ext: str) -> str:
    stem = comic.file_name
    for known in (comic.file_ext, ".kepub.epub"):
        if known and stem.lower().endswith(known):
            stem = stem[: -len(known)]
    return f"{stem}{ext}"


# --- e-mail ---------------------------------------------------------------------------------------------------------

def _smtp(cfg: dict) -> smtplib.SMTP:
    host, port = cfg["host"], int(cfg.get("port") or 0)
    context = ssl.create_default_context()
    if cfg.get("security") == "ssl":
        server = smtplib.SMTP_SSL(host, port or 465, timeout=SMTP_TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(host, port or 587, timeout=SMTP_TIMEOUT)
        if cfg.get("security", "starttls") == "starttls":
            server.ehlo()
            server.starttls(context=context)
    server.ehlo()
    if cfg.get("user"):
        server.login(cfg["user"], cfg.get("password") or "")
    return server


def _reason(exc: Exception) -> str:
    """A reason for the user, never the password (smtplib never puts it in a message; checked anyway)."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "The mail server refused the user name or password"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the recipient address"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "The mail server refused the sender address"
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "The mail server does not support this security setting (try another one)"
    if isinstance(exc, ssl.SSLError):
        return "The secure connection to the mail server failed (check the port and the security setting)"
    if isinstance(exc, smtplib.SMTPResponseException):
        text = exc.smtp_error.decode("utf-8", "replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        return f"The mail server answered: {exc.smtp_code} {text[:200]}"
    if isinstance(exc, (TimeoutError, OSError)):
        return "The mail server cannot be reached (check the server name and port)"
    return f"Sending failed: {type(exc).__name__}"


def send_mail(cfg: dict, to: str, subject: str, body: str, attachment: Path | None = None,
              attachment_name: str | None = None, mime: tuple[str, str] = ("application", "octet-stream")) -> None:
    if not configured(cfg):
        raise SendError("E-mail is not set up: Admin → System → E-mail")
    msg = EmailMessage()
    msg["From"] = formataddr(("RealLibrary", cfg["from_addr"]))
    msg["To"] = to
    msg["Subject"] = " ".join(subject.split())  # a header is one line, a title may hold a line break
    msg["Message-ID"] = make_msgid(domain=cfg["from_addr"].split("@", 1)[1])
    msg.set_content(body)
    if attachment is not None:
        msg.add_attachment(attachment.read_bytes(), maintype=mime[0], subtype=mime[1],
                           filename=attachment_name or attachment.name)
    try:
        with _smtp(cfg) as server:
            server.send_message(msg)
    except SendError:
        raise
    except Exception as exc:  # noqa: BLE001 - every failure becomes a reason the user can act on
        reason = _reason(exc)
        if cfg.get("password") and cfg["password"] in reason:
            reason = "Sending failed"
        log.warning("E-mail to %s via %s:%s failed: %s", mask(to), cfg.get("host"), cfg.get("port"), reason)
        raise SendError(reason) from None


def send_test(db: Session, to: str, cfg: dict | None = None) -> None:
    """A test e-mail with the saved settings, or with ``cfg`` (the wizard's unsaved ones)."""
    to = (to or "").strip()
    if not EMAIL.match(to):
        raise SendError("Test address: an e-mail address")
    send_mail(cfg if cfg is not None else smtp_settings(db), to, "RealLibrary: test e-mail",
              "This is a test e-mail from RealLibrary. The e-mail settings work.\n")
    log.info("Test e-mail sent to %s", mask(to))


MIME = {".epub": ("application", "epub+zip"), ".pdf": ("application", "pdf"), ".txt": ("text", "plain"),
        ".rtf": ("application", "rtf"), ".htm": ("text", "html"), ".html": ("text", "html")}


def kindle_check(db: Session, comic: Comic, user: User) -> dict:
    """Why "Send to Kindle" cannot be used now (``reason``), else the file that would go."""
    cfg = smtp_settings(db)
    if not configured(cfg):
        return {"ok": False, "reason": "E-mail is not set up yet (an administrator does it in Admin → System → E-mail)",
                "setup": "smtp"}
    if not kindle_address(db, user.id):
        return {"ok": False, "reason": "Add your Kindle address in My account first", "setup": "address"}
    plan = plan_kindle(db, comic)
    if "reason" in plan:
        return {"ok": False, "reason": plan["reason"]}
    file: Comic = plan["file"]
    limit = int(cfg.get("max_mb") or DEFAULT_SMTP["max_mb"])
    if not plan["convert"] and _mailed(file.file_size) > limit * 1024 * 1024:
        return {"ok": False, "reason": too_big(file.file_size, limit), "too_big": True,
                "ext": file.file_ext, "size": file.file_size, "mailed": _mailed(file.file_size),
                "max_mb": limit}
    return {"ok": True, "ext": ".epub" if plan["convert"] else file.file_ext, "size": file.file_size,
            "convert": plan["convert"], "max_mb": limit}


def _mailed(size: int) -> int:
    """The size of a file in an e-mail, where three bytes are written as four characters in lines of 76 and a line
    break of two: what a mail server compares with its limit."""
    return size * 4 // 3 * 78 // 76


def too_big(size: int, limit_mb: int) -> str:
    """"<reason>: <numbers>" (the UI translates the part before ": "); the sizes are those of the e-mail."""
    return f"Too big for e-mail delivery: {_mailed(size) / 1024 / 1024:.1f} MB, at most {limit_mb} MB"


def kobo_check(db: Session, comic: Comic) -> dict:
    plan = plan_kobo(db, comic)
    if "reason" in plan:
        return {"ok": False, "reason": plan["reason"]}
    file: Comic = plan["file"]
    hit = ready(file, plan["convert"]) if plan["convert"] else None
    return {"ok": True, "ext": plan["ext"], "convert": plan["convert"], "ready": plan["convert"] is None or hit is not None,
            "file_id": file.id, "kepubify": tools()["kepubify"]}


# --- jobs ---------------------------------------------------------------------------------------------------------------

def article_kindle_check(db: Session, article, user: User) -> dict:
    """"Send to Kindle" for a saved article (its EPUB, made when it is sent): why not now, else its size (the EPUB
    once it has been made)."""
    cfg = smtp_settings(db)
    if not configured(cfg):
        return {"ok": False, "reason": "E-mail is not set up yet (an administrator does it in Admin → System → E-mail)",
                "setup": "smtp"}
    if not kindle_address(db, user.id):
        return {"ok": False, "reason": "Add your Kindle address in My account first", "setup": "address"}
    return {"ok": True, "ext": ".epub", "max_mb": int(cfg.get("max_mb") or DEFAULT_SMTP["max_mb"])}


def _send_article(db: Session, ctx, params: dict) -> str:
    from ..models import Article
    from . import articles

    a = db.get(Article, int(params.get("article_id") or 0))
    user = db.get(User, int(params.get("user_id") or 0))
    if a is None or a.trashed or a.missing or user is None:
        raise SendError("The article or the user is gone")
    address = kindle_address(db, user.id)
    if not address:
        raise SendError("No Kindle address in My account")
    cfg = smtp_settings(db)
    ctx.update(total=2, progress=0, message=a.title)
    path = articles.epub_for(db, a)
    size = path.stat().st_size
    limit = int(cfg.get("max_mb") or DEFAULT_SMTP["max_mb"])
    if _mailed(size) > limit * 1024 * 1024:
        raise SendError(too_big(size, limit))
    ctx.update(progress=1, message="Sending the e-mail")
    send_mail(cfg, address, a.title, f"{a.title}\n\nSent from RealLibrary.\n", path, a.epub_name or "article.epub",
              MIME[".epub"])
    ctx.update(progress=2)
    log.info("Send to Kindle: article=%s size=%s user=%s", a.id, size, user.username)
    return f"Sent to Kindle: {a.title} ({size / 1024 / 1024:.1f} MB)"


def run_send_kindle(db: Session, ctx, params: dict) -> str:
    from ..library_access import bind_user

    owner = db.get(User, int(params.get("user_id") or 0))
    if owner:
        bind_user(db, owner)  # a grant may have changed since the user queued delivery
    if params.get("article_id"):  # a saved article (services/articles.py): its EPUB
        return _send_article(db, ctx, params)
    comic = db.get(Comic, int(params.get("comic_id") or 0))
    user = db.get(User, int(params.get("user_id") or 0))
    if comic is None or comic.trashed or comic.missing or user is None:
        raise SendError("The book or the user is gone")
    address = kindle_address(db, user.id)
    if not address:
        raise SendError("No Kindle address in My account")
    cfg = smtp_settings(db)
    plan = plan_kindle(db, comic)
    if "reason" in plan:
        raise SendError(plan["reason"])
    file: Comic = plan["file"]
    db.commit()  # nothing written below: the read transaction ends before the slow part
    ctx.update(total=3, progress=0, message=file.file_name)
    prune()
    if plan["convert"]:
        ctx.update(progress=1, message="Converting to EPUB")
        path, ext = convert(file, "epub"), ".epub"
    else:
        path, ext = Path(file.path), file.file_ext
        if not path.is_file():
            raise SendError("The file is missing from disk")
        iostats.record("file_read", read=file.file_size)
    size = path.stat().st_size
    limit = int(cfg.get("max_mb") or DEFAULT_SMTP["max_mb"])
    if _mailed(size) > limit * 1024 * 1024:
        raise SendError(too_big(size, limit))
    ctx.update(progress=2, message="Sending the e-mail")
    title = comic.title or comic.series_name or file.file_name
    send_mail(cfg, address, title, f"{title}\n\nSent from RealLibrary.\n", path, download_name(file, ext),
              MIME.get(ext, ("application", "octet-stream")))
    ctx.update(progress=3)
    log.info("Send to Kindle: comic=%s file=%s size=%s user=%s", comic.id, file.id, size, user.username)
    return f"Sent to Kindle: {title} ({size / 1024 / 1024:.1f} MB)"


def run_convert(db: Session, ctx, params: dict) -> str:
    comic = db.get(Comic, int(params.get("comic_id") or 0))
    if comic is None or comic.trashed or comic.missing:
        raise SendError("The book is gone")
    plan = plan_kobo(db, comic)
    if "reason" in plan:
        raise SendError(plan["reason"])
    file: Comic = plan["file"]
    db.commit()
    if not plan["convert"]:
        return f"Nothing to convert: {file.file_name}"
    ctx.update(total=1, progress=0, message=file.file_name)
    prune()
    path = convert(file, plan["convert"])
    ctx.update(progress=1)
    return f"Ready for Kobo: {download_name(file, plan['ext'])} ({path.stat().st_size / 1024 / 1024:.1f} MB)"
