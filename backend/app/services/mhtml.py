"""MHTML (RFC 2557, "Web archive, single file"): read one the user dropped into the Articles inbox, and write the copy
of a saved page, with the Python standard library's ``email`` package only.

A browser saves a page as a ``multipart/related`` message: the page's HTML (the part whose ``Content-Location`` is the
page's address, also named in ``Snapshot-Content-Location``) and every picture, style sheet and frame as further
parts, each found by its ``Content-Location`` (or ``Content-ID``). ``build`` writes the same shape: the page's HTML
(scripts already taken out by ``article_html.prepare``) plus the pictures the article stored, each under the address
the page uses for it, so a browser that opens the file from disk shows the page with its pictures. Browsers open MHTML
only from a local file, never from a web address: the app serves the copy as a download, and shows the original in a
sandboxed page of its own (``api/articles.py``).
"""

from __future__ import annotations

import email
import email.encoders
import email.header
import email.policy
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import Message
from email.utils import format_datetime

MAX_BYTES = 80 * 1024 * 1024  # an MHTML file read at most this big
MAX_PARTS = 2000


class MhtmlError(ValueError):
    """Not an MHTML file the app can read."""


@dataclass
class Archive:
    html: str
    url: str | None = None
    title: str | None = None
    date: datetime | None = None
    # address (Content-Location, also "cid:<id>") -> (content type, bytes)
    resources: dict[str, tuple[str, bytes]] = field(default_factory=dict)


def _text(part: Message) -> str:
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def parse(data: bytes) -> Archive:
    """The page and its parts. Raises MhtmlError for a file that is no MHTML (or too big)."""
    if len(data) > MAX_BYTES:
        raise MhtmlError("The MHTML file is too big")
    msg = email.message_from_bytes(data, policy=email.policy.compat32)
    if not msg.is_multipart():
        if (msg.get_content_type() or "") == "text/html":
            return Archive(html=_text(msg), url=msg.get("Content-Location"))
        raise MhtmlError("Not an MHTML file (no multipart/related message)")
    snapshot = (msg.get("Snapshot-Content-Location") or "").strip() or None
    main: Message | None = None
    resources: dict[str, tuple[str, bytes]] = {}
    parts = [p for p in msg.walk() if not p.is_multipart()]
    if len(parts) > MAX_PARTS:
        raise MhtmlError("The MHTML file has too many parts")
    for part in parts:
        ctype = (part.get_content_type() or "application/octet-stream").lower()
        location = (part.get("Content-Location") or "").strip()
        if ctype == "text/html" and main is None and (snapshot is None or location == snapshot or not location):
            main = part
            continue
        payload = part.get_payload(decode=True) or b""
        if location:
            resources.setdefault(location, (ctype, payload))
        cid = (part.get("Content-ID") or "").strip().strip("<>")
        if cid:
            resources.setdefault("cid:" + cid, (ctype, payload))
    if main is None:
        main = next((p for p in parts if (p.get_content_type() or "") == "text/html"), None)
    if main is None:
        raise MhtmlError("The MHTML file holds no page")
    date = None
    if msg.get("Date"):
        from .article_html import parse_date

        date = parse_date(msg.get("Date"))
    title = None
    if msg.get("Subject"):
        title = str(email.header.make_header(email.header.decode_header(msg.get("Subject")))).strip() or None
    return Archive(html=_text(main), url=snapshot or (main.get("Content-Location") or "").strip() or None,
                   title=title, date=date, resources=resources)


def _boundary() -> str:
    import secrets

    return "----MultipartBoundary--" + secrets.token_hex(16)


def build(html: str, url: str | None, title: str | None, saved: datetime,
          resources: list[tuple[str, str, bytes]]) -> bytes:
    """An MHTML file of the page: its HTML and ``resources`` (address, content type, bytes) as parts found by their
    ``Content-Location``. ``saved`` (naive UTC) is its Date."""
    from email import charset as cs
    from email.mime.base import MIMEBase
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    msg = MIMEMultipart("related", boundary=_boundary(), type="text/html")
    msg["From"] = "<Saved by RealLibrary>"
    if url:
        msg["Snapshot-Content-Location"] = url
    msg["Subject"] = str(email.header.Header(re.sub(r"[\r\n]+", " ", title or "")[:300], "utf-8"))
    msg["Date"] = format_datetime(saved.replace(tzinfo=UTC))
    qp = cs.Charset("utf-8")
    qp.body_encoding = cs.QP
    page = MIMEText(html, "html", qp)
    if url:
        page["Content-Location"] = url
    msg.attach(page)
    seen: set[str] = set()
    for location, ctype, data in resources:
        if not location or location in seen:
            continue
        seen.add(location)
        maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
        part = MIMEBase(maintype or "application", subtype or "octet-stream")
        part.set_payload(data)
        email.encoders.encode_base64(part)
        part["Content-Location"] = location
        msg.attach(part)
    return msg.as_bytes(policy=email.policy.compat32.clone(linesep="\r\n", max_line_length=78))
