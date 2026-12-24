"""The one place the server fetches web content: a page a user saves as an article, and the pictures of that page
(services/articles.py). Only on that user's action (the address field, the bookmarklet's Save, "Store the pictures"),
never a link of the page, never again later; the setting ``article_fetch`` switches it off.

A guard against requests to the server's own network (SSRF), because the address comes from a user (or from a page):

* http and https only, no user name or password in the address, at most ``MAX_URL`` characters;
* the host name is resolved here and EVERY address it gives must be public (``check_ip``: no loopback, private,
  shared (CGNAT), link-local, multicast, reserved or unspecified address; IPv4-mapped, NAT64 and 6to4 IPv6 addresses
  are judged by the IPv4 address inside; Teredo is refused);
* the connection goes to the checked address itself (the address in the request is the IP, the name travels in the
  ``Host`` header and, for https, as the TLS server name, so the certificate is still checked against the name): a
  second DNS answer (rebinding) is never used;
* redirects are followed by hand, at most ``MAX_REDIRECTS``, each target checked again the same way; a page's
  ``<meta http-equiv="refresh">`` of at most ``article_html.REFRESH_MAX_DELAY`` seconds counts as one;
* a page's pictures are asked with the page's origin as the Referer (``referer_for``), as a browser does;
* the environment's proxy settings are ignored (``trust_env=False``): a proxy would make the check pointless;
* caps on the bytes received after decompression (a gzip bomb ends at the cap), on time per request and in total, and
  on the content type (a page must be HTML, a picture an image).
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

import httpcore
import httpx

log = logging.getLogger(__name__)

MAX_URL = 2048
MAX_REDIRECTS = 5
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 20.0
REQUEST_SECONDS = 60.0  # one request, its redirects included
USER_AGENT = "Mozilla/5.0 (compatible; RealLibrary article saver)"
PAGE_TYPES = ("text/html", "application/xhtml+xml")
ENCODINGS = ("", "identity", "gzip", "deflate")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_6TO4 = ipaddress.ip_network("2002::/16")
_TEREDO = ipaddress.ip_network("2001::/32")

Resolver = Callable[[str, int], list[str]]


class Refused(ValueError):
    """An address the server does not ask (not http/https, credentials, a non-public address)."""


class FetchError(Exception):
    """The request did not give what was asked (an error status, too big, too slow, another content type)."""


def default_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(f"The site's name could not be resolved: {host}") from exc
    return list(dict.fromkeys(info[4][0] for info in infos))


def _public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (addr.is_global and not addr.is_multicast and not addr.is_reserved and not addr.is_loopback
            and not addr.is_link_local and not addr.is_private and not addr.is_unspecified)


def check_ip(ip: str) -> None:
    """Raises Refused unless ``ip`` is a public address."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        raise Refused(f"Not an address: {ip}") from None
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr in _NAT64 or addr in _NAT64_LOCAL:
            addr = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        elif addr in _6TO4:
            addr = addr.sixtofour
        elif addr in _TEREDO:
            raise Refused(f"A tunnelled address is not fetched: {ip}")
    if not _public(addr):
        raise Refused(f"Not a public address: {ip}")


@dataclass
class Target:
    url: str
    scheme: str
    host: str  # IDNA (ASCII) form
    port: int


def check_url(url: str) -> Target:
    """The address's parts when it may be asked at all (scheme, no credentials, a host); raises Refused."""
    url = (url or "").strip()
    if len(url) > MAX_URL:
        raise Refused("The address is too long")
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise Refused("Not a valid address") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise Refused("Only web addresses (http or https) can be saved")
    if parts.username is not None or parts.password is not None:
        raise Refused("An address with a user name or password is not fetched")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise Refused("The address has no host")
    try:
        host = host.encode("idna").decode("ascii") if not _is_ip(host) else host
    except UnicodeError:
        raise Refused("The address's host name is not valid") from None
    return Target(url=url, scheme=scheme, host=host.lower(), port=port or (443 if scheme == "https" else 80))


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def referer_for(page_url: str | None) -> str | None:
    """The Referer a page's pictures are asked with: the page's origin ("https://example.com/"), as a browser sends
    it for a picture of another site by default (strict-origin-when-cross-origin). Sites that refuse pictures linked
    from elsewhere (hotlink protection) check it; the page's path is not needed for that and is not sent."""
    try:
        parts = urllib.parse.urlsplit(page_url or "")
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}/"


@dataclass
class Fetched:
    url: str  # after the redirects
    content_type: str
    charset: str | None
    body: bytes

    def text(self) -> str:
        from .article_html import decode_html

        return decode_html(self.body, self.charset)


class _TimedStream(httpcore.NetworkStream):
    """A connection whose every step ends when the request's time is up. httpx's own time limits start again with
    every byte that arrives, so a site that sends its header a byte at a time would never meet them."""

    def __init__(self, stream: httpcore.NetworkStream, left: Callable[[float | None], float]):
        self._stream, self._left = stream, left

    def read(self, max_bytes, timeout=None):
        return self._stream.read(max_bytes, self._left(timeout))

    def write(self, buffer, timeout=None):
        self._stream.write(buffer, self._left(timeout))

    def close(self):
        self._stream.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return _TimedStream(self._stream.start_tls(ssl_context, server_hostname, self._left(timeout)), self._left)

    def get_extra_info(self, info):
        return self._stream.get_extra_info(info)


class _TimedBackend(httpcore.SyncBackend):
    def __init__(self, left: Callable[[float | None], float]):
        self._left = left

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return _TimedStream(super().connect_tcp(host, port, self._left(timeout), local_address, socket_options),
                            self._left)


class Fetcher:
    """One saving's requests (a page and its pictures). ``resolver`` and ``transport``: tests pass their own (no
    network); ``deadline``: when the whole saving must end (time.monotonic)."""

    def __init__(self, *, resolver: Resolver | None = None, transport: httpx.BaseTransport | None = None,
                 deadline: float | None = None):
        self.resolver = resolver or default_resolver
        self.deadline = deadline
        self.requests = 0
        self._until = float("inf")  # when the request under way must end (``get``)
        if transport is None:
            transport = httpx.HTTPTransport(retries=0)
            transport._pool = httpcore.ConnectionPool(ssl_context=httpx.create_ssl_context(),
                                                      network_backend=_TimedBackend(self._left))
        self.client = httpx.Client(transport=transport, trust_env=False,
                                   follow_redirects=False, timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT))

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _resolve(self, target: Target) -> str:
        if _is_ip(target.host):
            ips = [target.host]
        else:
            ips = self.resolver(target.host, target.port)
        if not ips:
            raise FetchError(f"The site's name could not be resolved: {target.host}")
        for ip in ips:  # every address the name has: one private answer is enough to refuse
            check_ip(ip)
        return ips[0]

    def get(self, url: str, *, kind: str = "page", max_bytes: int, referer: str | None = None) -> Fetched:
        """GET ``url`` (``kind`` "page": HTML only, a ``<meta>`` refresh of at most ``REFRESH_MAX_DELAY`` seconds
        followed like a redirect; "image": an image type) through the checks above. ``referer``: sent as the Referer
        (a page's pictures: ``referer_for``), never to http from https (as browsers do)."""
        self._until = time.monotonic() + REQUEST_SECONDS
        if self.deadline is not None:
            self._until = min(self._until, self.deadline)
        for _hop in range(MAX_REDIRECTS + 1):
            self._check_time()
            target = check_url(url)
            ip = self._resolve(target)
            netloc = f"[{ip}]" if ":" in ip else ip
            default_port = 443 if target.scheme == "https" else 80
            if target.port != default_port:
                netloc += f":{target.port}"
            parts = urllib.parse.urlsplit(target.url)
            direct = urllib.parse.urlunsplit((target.scheme, netloc, parts.path or "/", parts.query, ""))
            host_header = target.host + (f":{target.port}" if target.port != default_port else "")
            headers = {"Host": host_header, "User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate",
                       "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5" if kind == "page"
                       else "image/avif,image/webp,image/png,image/jpeg,image/gif,image/svg+xml;q=0.8,*/*;q=0.1"}
            if referer and not (referer.startswith("https:") and target.scheme == "http"):
                headers["Referer"] = referer
            extensions = {"sni_hostname": target.host} if target.scheme == "https" else {}
            self.requests += 1
            try:
                with self.client.stream("GET", direct, headers=headers, extensions=extensions) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location")
                        if not loc:
                            raise FetchError(f"A redirect without a target (HTTP {resp.status_code})")
                        url = urllib.parse.urljoin(target.url, loc)
                        continue
                    if resp.status_code >= 400:
                        raise FetchError(f"The site answered HTTP {resp.status_code}")
                    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if kind == "page" and ctype not in PAGE_TYPES:
                        raise FetchError(f"Not a web page ({ctype or 'no content type'})")
                    if kind == "image" and ctype and not ctype.startswith("image/") \
                            and ctype not in ("application/octet-stream", "binary/octet-stream"):
                        raise FetchError(f"Not a picture ({ctype})")
                    declared = resp.headers.get("content-length")
                    if declared and declared.isdecimal() and int(declared) > max_bytes:
                        raise FetchError("The page is too big" if kind == "page" else "The picture is too big")
                    # one layer of gzip/deflate only: the cap below is checked per decoded chunk, and one chunk of
                    # brotli, zstd or a doubly packed answer can already unpack to gigabytes
                    if resp.headers.get("content-encoding", "").strip().lower() not in ENCODINGS:
                        raise FetchError("The site packed its answer in a way that is not supported")
                    body = bytearray()
                    for chunk in resp.iter_bytes():  # decoded: a compressed bomb stops at the cap
                        body += chunk
                        if len(body) > max_bytes:
                            raise FetchError("The page is too big" if kind == "page" else "The picture is too big")
                        self._check_time()
                    got = Fetched(url=target.url, content_type=ctype, charset=resp.charset_encoding,
                                  body=bytes(body))
            except httpx.TimeoutException as exc:
                raise FetchError("The site did not answer in time") from exc
            except httpx.HTTPError as exc:
                raise FetchError(f"The request failed: {exc.__class__.__name__}") from exc
            if kind == "page":
                from .article_html import REFRESH_MAX_DELAY, meta_refresh

                hit = meta_refresh(got.text())
                if hit is not None and hit[0] <= REFRESH_MAX_DELAY:
                    # "<meta http-equiv=refresh content='0; url=...'>": a redirect in the page, followed like one
                    # (the same checks, the same cap)
                    url = urllib.parse.urljoin(target.url, hit[1])
                    continue
            return got
        raise FetchError("Too many redirects")

    def _check_time(self) -> None:
        if time.monotonic() > self._until:
            raise FetchError("The site did not answer in time")

    def _left(self, timeout: float | None) -> float:
        """How long one step of the connection may take: ``timeout``, or what is left of the request's time."""
        left = self._until - time.monotonic()
        if left <= 0:
            raise httpcore.ReadTimeout("The request's time is up")
        return left if timeout is None else min(timeout, left)
