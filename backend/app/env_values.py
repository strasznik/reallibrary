"""How the app reads its environment variables: one rule for every ``RC_*`` name (``docs/settings.md``).

* An empty or blank value (``RC_X=`` in a ``.env``) counts as not set.
* A value that cannot be used (a word where a port, a number, a switch or a log level belongs) never stops the start:
  it is ignored, the next name or the default is taken, and ``problems()`` names the variable. ``main.lifespan`` writes
  them to the log as warnings once the log is set up.

The ports are read here; everything else by ``config.Config``, whose validator follows the same rule. Standard library
only: the container's health check imports this every 30 seconds.
"""

import os
from collections.abc import Mapping

HTTP_PORT, HTTPS_PORT = 8080, 8443  # the ports the image exposes

_problems: dict[str, str] = {}


def is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def ignored(name: str, value: object, used: object) -> None:
    """Notes a value that cannot be used and what the app takes instead."""
    _problems[name] = f"{name}: {str(value)[:80]!r} is not a valid value and is ignored; the app uses {used!r}"


def port(*names: str, default: int, env: Mapping[str, str] | None = None) -> int:
    """The first of ``names`` that holds a port number (1-65535)."""
    env = os.environ if env is None else env
    wrong = {}
    found = default
    for name in names:
        raw = env.get(name)
        if is_empty(raw):
            continue
        text = raw.strip()
        if text.isascii() and text.isdigit() and 0 < int(text[:6]) < 65536:
            found = int(text)
            break
        wrong[name] = raw
    for name, raw in wrong.items():
        ignored(name, raw, found)
    return found


def listen_ports(env: Mapping[str, str] | None = None) -> tuple[int, int]:
    """(HTTP, HTTPS) ports the app listens on INSIDE the container: 8080/8443, the ones the image exposes.
    Deliberately not RC_HTTP_PORT / RC_HTTPS_PORT: deployments use those names in their .env for the HOST ports
    (``"${RC_HTTPS_PORT}:8443"`` with ``env_file: .env``), and listening on the host port inside the container
    would leave the mapped 8443 dead and lock the user out as soon as HTTPS is on."""
    return port("RC_HTTP_LISTEN_PORT", default=HTTP_PORT, env=env), port("RC_HTTPS_LISTEN_PORT", default=HTTPS_PORT, env=env)


def public_ports(env: Mapping[str, str] | None = None) -> tuple[int, int]:
    """(HTTP, HTTPS) ports browsers reach (the host side of the mappings); without any of these names the ports the app
    listens on. RC_PORT, the host port docker-compose.yml maps to the app's 8080 (the container gets it too through
    ``env_file: .env``), is the last name of the HTTP one, so a .env with only RC_PORT=9000 shows http://<host>:9000."""
    http, https = listen_ports(env)
    return (port("RC_PUBLIC_HTTP_PORT", "RC_HTTP_PORT", "RC_PORT", default=http, env=env),
            port("RC_PUBLIC_HTTPS_PORT", "RC_HTTPS_PORT", default=https, env=env))


def problems() -> list[str]:
    """One line for every variable whose value was ignored: the ports, and what ``Config`` met when it was made."""
    public_ports()
    return [_problems[name] for name in sorted(_problems)]
