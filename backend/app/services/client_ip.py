"""0.70: where a request comes from, for keys that work only on the home network (a short password the user
chose, ``ApiKey.lan_only``), and a brake on repeated wrong passwords.

``is_lan(request)``: the connection's own address (``request.client.host``) is private (RFC 1918, loopback,
link-local, IPv6 unique-local; ``LAN_NETWORKS``) AND the request was not forwarded, i.e. it carries no ``X-Forwarded-For`` /
``X-Real-IP`` / ``Forwarded`` header. A forwarded request counts only when its direct peer is listed in the setting
``trusted_proxies`` (a reverse proxy the admin runs, e.g. one on a home server that forwards traffic from the internet):
then the client is the right-most ``X-Forwarded-For`` address that is not itself a trusted proxy, and it must be
private. Forwarding headers from any other host are never believed (anyone can send them), and such a request is
not LAN. A trusted proxy's own requests without a forwarding header are not LAN either: fail closed.

``Throttle``: after ``LIMIT`` wrong passwords from one address within ``WINDOW`` seconds, that address is refused
(HTTP 429) for ``WINDOW`` seconds; memory only (a restart forgets it).

0.74 (security hardening): uvicorn no longer rewrites the connection from forwarding headers (it believed them
from ANY peer, so anyone could pick their own address and dodge the throttle or the LAN check). ``ForwardedHeaders``
(an ASGI middleware, the outermost layer) does it instead, and only for a direct peer listed in ``trusted_proxies``:
the client becomes the right-most ``X-Forwarded-For`` hop that is not a trusted proxy, the scheme comes from
``X-Forwarded-Proto`` (https behind the proxy: Secure cookie, https links) and the host from ``X-Forwarded-Host``.
The real socket peer is kept in the scope (``PEER_KEY``) for ``client_address``. From any other peer the headers
change nothing and throttles count the socket peer."""

from __future__ import annotations

import ipaddress
import re
import threading
import time

from fastapi import Request
from starlette.datastructures import Headers

from .. import settings_store

FORWARD_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")
PEER_KEY = "reallibrary.peer"  # the socket peer, kept in the ASGI scope by ForwardedHeaders
_HOST_RE = re.compile(r"^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(:[0-9]{1,5})?$")


def _ip(value: str | None):
    try:
        return ipaddress.ip_address((value or "").strip().strip("[]"))
    except ValueError:
        return None


# home-network ranges only (Python's ``is_private`` also counts documentation and reserved ranges)
LAN_NETWORKS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10")]


def private(value: str | None) -> bool:
    ip = _ip(value)
    if ip is None:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in LAN_NETWORKS)


_proxies_cache: tuple[float, set[str]] | None = None
PROXIES_TTL = 30.0  # a saved list counts within half a minute (OPDS streams pages: no settings read per page)


def trusted_proxies() -> set[str]:
    global _proxies_cache
    now = time.monotonic()
    if _proxies_cache is not None and now - _proxies_cache[0] < PROXIES_TTL:
        return _proxies_cache[1]
    value = settings_store.read("trusted_proxies") or []
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    found = {str(_ip(v)) for v in value if _ip(v) is not None}
    _proxies_cache = (now, found)
    return found


def forget_proxies() -> None:
    global _proxies_cache
    _proxies_cache = None


def _forwarded_client(headers, proxies: set[str]) -> str | None:
    """The right-most X-Forwarded-For (or X-Real-IP) hop that is not a trusted proxy; None when the chain has a
    malformed hop before it or names only proxies (fail closed)."""
    chain = [p.strip() for p in (headers.get("x-forwarded-for") or "").split(",") if p.strip()]
    if not chain and headers.get("x-real-ip"):
        chain = [headers["x-real-ip"].strip()]
    for hop in reversed(chain):
        ip = _ip(hop)
        if ip is None:
            return None
        if str(ip) not in proxies:
            return str(ip)
    return None


def _trusted(peer: str | None, proxies: set[str]) -> bool:
    ip = _ip(peer)
    return ip is not None and str(ip) in proxies


def socket_peer(request: Request) -> str | None:
    """The address of the TCP connection itself (before ForwardedHeaders replaced ``request.client``)."""
    scope = getattr(request, "scope", None) or {}
    if PEER_KEY in scope:
        return scope[PEER_KEY]
    return request.client.host if request.client else None


def client_address(request: Request) -> str | None:
    """The address a request comes from as far as it can be told (None: a forwarded request from an untrusted
    host, or a trusted proxy that did not say for whom)."""
    peer = socket_peer(request)
    proxies = trusted_proxies()
    if not _trusted(peer, proxies):
        return None if any(request.headers.get(h) for h in FORWARD_HEADERS) else peer
    return _forwarded_client(request.headers, proxies)


def same_host(scheme: str, netloc: str, host: str) -> bool:
    """0.74: ``netloc`` (from a URL the client sent) names exactly the host of the request (its Host header,
    which ForwardedHeaders set from a trusted proxy): no user part, no odd characters, default ports ignored."""
    default = {"http": ":80", "https": ":443"}.get(scheme, "")

    def norm(value: str) -> str:
        value = value.strip().lower()
        return value[: -len(default)] if default and value.endswith(default) else value

    if not netloc or not host or not _HOST_RE.match(netloc) or not _HOST_RE.match(host):
        return False
    return norm(netloc) == norm(host)


def _last(value: str | None) -> str | None:
    parts = [p.strip() for p in (value or "").split(",") if p.strip()]
    return parts[-1] if parts else None


class ForwardedHeaders:
    """X-Forwarded-For / -Proto / -Host count only from a trusted proxy (see the module text)."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            peer = client[0] if client else None
            scope[PEER_KEY] = peer
            proxies = trusted_proxies() if _ip(peer) is not None else set()
            if _trusted(peer, proxies):
                headers = Headers(scope=scope)
                real = _forwarded_client(headers, proxies)
                if real:
                    scope["client"] = (real, 0)
                proto = (_last(headers.get("x-forwarded-proto")) or "").lower()
                if proto in ("http", "https"):
                    if scope["type"] == "websocket":
                        proto = "wss" if proto == "https" else "ws"
                    scope["scheme"] = proto
                host = _last(headers.get("x-forwarded-host"))
                if host and _HOST_RE.match(host):
                    scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"host"] + [
                        (b"host", host.encode("latin-1"))]
        await self.app(scope, receive, send)


def is_lan(request: Request) -> bool:
    return private(client_address(request))


class Throttle:
    LIMIT = 10
    WINDOW = 600.0

    def __init__(self) -> None:
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _key(self, request: Request) -> str:
        return client_address(request) or socket_peer(request) or "?"

    def blocked(self, request: Request) -> bool:
        now = time.monotonic()
        with self._lock:
            fails = [t for t in self._fails.get(self._key(request), []) if now - t < self.WINDOW]
            if fails:
                self._fails[self._key(request)] = fails
            else:
                self._fails.pop(self._key(request), None)
            return len(fails) >= self.LIMIT

    def failed(self, request: Request) -> None:
        with self._lock:
            self._fails.setdefault(self._key(request), []).append(time.monotonic())

    def clear(self) -> None:
        with self._lock:
            self._fails.clear()


throttle = Throttle()


class LoginThrottle:
    """0.74 (security hardening): a brake on wrong passwords at the sign-in form, without a hard account lock.

    * per address + user name: ``FREE`` wrong passwords, then each further one doubles the wait (``BASE`` seconds,
      at most ``WINDOW``); a successful sign-in from that address clears it. This is what a guesser meets first.
    * per address (any user name): ``ADDRESS_LIMIT`` wrong passwords within ``WINDOW`` refuse that address until the
      oldest falls out of the window (one host spraying many names).
    * per user name (any address): ``USER_LIMIT`` wrong passwords within ``WINDOW`` (a guesser spread over many
      addresses) refuse that name only from addresses that never signed in as it since the start; the user's own
      devices keep working, so an attacker cannot lock the user out.

    Refused attempts are answered before the password is checked (429 with Retry-After). Memory only.

    ``wait_for`` / ``count`` / ``forget``: the same free tries and growing wait for something that is no sign-in, counted
    by a key of its own (("password", a signed-in session)), so nobody else's tries are in it."""

    FREE = 5
    BASE = 30.0
    WINDOW = 900.0
    ADDRESS_LIMIT = 20
    USER_LIMIT = 50
    MAX_KEYS = 20000

    def __init__(self) -> None:
        self._pair: dict[tuple[str, str], list[float]] = {}
        self._address: dict[str, list[float]] = {}
        self._user: dict[str, list[float]] = {}
        self._known: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def address(request: Request) -> str:
        return client_address(request) or socket_peer(request) or "?"

    def _fresh(self, table: dict, key, now: float) -> list[float]:
        fails = [t for t in table.get(key, []) if now - t < self.WINDOW]
        if fails:
            table[key] = fails
        else:
            table.pop(key, None)
        return fails

    def _growing(self, key: tuple[str, str], now: float) -> float:
        tries = self._fresh(self._pair, key, now)
        if len(tries) < self.FREE:
            return 0.0
        return tries[-1] + min(self.BASE * 2 ** (len(tries) - self.FREE), self.WINDOW) - now

    def wait_for(self, key: tuple[str, str]) -> int:
        with self._lock:
            wait = self._growing(key, time.monotonic())
        return int(wait) + 1 if wait > 0 else 0

    def count(self, key: tuple[str, str]) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            self._pair.setdefault(key, []).append(now)

    def forget(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._pair.pop(key, None)

    def _prune(self, now: float) -> None:
        if len(self._pair) + len(self._address) + len(self._user) > self.MAX_KEYS:
            for table in (self._pair, self._address, self._user):
                for key in list(table):
                    self._fresh(table, key, now)

    def retry_after(self, request: Request, username: str) -> int:
        """Seconds until this address may try this user name again (0: go ahead)."""
        addr, name, now = self.address(request), username.strip().lower(), time.monotonic()
        waits = [0.0]
        with self._lock:
            waits.append(self._growing((addr, name), now))
            by_address = self._fresh(self._address, addr, now)
            if len(by_address) >= self.ADDRESS_LIMIT:
                waits.append(by_address[-self.ADDRESS_LIMIT] + self.WINDOW - now)
            by_user = self._fresh(self._user, name, now)
            if len(by_user) >= self.USER_LIMIT and addr not in self._known.get(name, set()):
                waits.append(by_user[-self.USER_LIMIT] + self.WINDOW - now)
        wait = max(waits)
        return int(wait) + 1 if wait > 0 else 0

    def failed(self, request: Request, username: str) -> None:
        addr, name, now = self.address(request), username.strip().lower(), time.monotonic()
        with self._lock:
            self._prune(now)
            self._pair.setdefault((addr, name), []).append(now)
            self._address.setdefault(addr, []).append(now)
            self._user.setdefault(name, []).append(now)

    def succeeded(self, request: Request, username: str) -> None:
        addr, name = self.address(request), username.strip().lower()
        with self._lock:
            self._pair.pop((addr, name), None)
            known = self._known.setdefault(name, set())
            if len(known) < 1000:
                known.add(addr)

    def clear(self) -> None:
        with self._lock:
            for table in (self._pair, self._address, self._user, self._known):
                table.clear()


login_throttle = LoginThrottle()
