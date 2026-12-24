"""Process entry point in the container: starts uvicorn over HTTP or HTTPS.

    python -m app.serve

* HTTPS off (default): the app listens on 8080 (RC_HTTP_LISTEN_PORT) over plain HTTP.
* HTTPS on and a certificate stored (``app.tls``): the app listens on 8443 (RC_HTTPS_LISTEN_PORT)
  with that certificate, and a tiny redirect server on the HTTP port sends browsers to the
  https:// address (RC_PUBLIC_HTTPS_PORT — the port published on the host).
* Switching in the admin panel writes a restart flag and stops the app; this loop starts it
  again in the new mode. If HTTPS cannot start (broken or missing certificate), HTTPS is
  switched off and the app comes back over HTTP, so the user is never locked out.
"""

import http.server
import logging
import os
import signal
import subprocess
import sys
import threading
import time

from . import single_instance, tls
from .config import get_config

log = logging.getLogger("reallibrary.serve")


def listen_ports(env: "os._Environ[str] | dict[str, str]" = os.environ) -> tuple[int, int]:
    """(HTTP, HTTPS) ports the app listens on INSIDE the container: 8080/8443, the ones the image exposes.
    Deliberately not RC_HTTP_PORT / RC_HTTPS_PORT: deployments use those names in their .env for the HOST ports
    (``"${RC_HTTPS_PORT}:8443"`` with ``env_file: .env``), and listening on the host port inside the container
    would leave the mapped 8443 dead and lock the user out as soon as HTTPS is on."""
    return int(env.get("RC_HTTP_LISTEN_PORT", "8080")), int(env.get("RC_HTTPS_LISTEN_PORT", "8443"))


HTTP_PORT, HTTPS_PORT = listen_ports()
# the port browsers reach from outside (like api/admin._public_ports): RC_HTTPS_PORT here means the host port
PUBLIC_HTTPS_PORT = int(os.environ.get("RC_PUBLIC_HTTPS_PORT", os.environ.get("RC_HTTPS_PORT", str(HTTPS_PORT))))
EARLY_EXIT_SECONDS = 15  # an HTTPS child dying this fast means the certificate did not load
# How long open requests may still run after a stop: uvicorn waits for all of them before it ends the app, and one
# download or audio book can last for hours; the running jobs would never be told to step aside. With
# ``unreadable.flush`` (3 s) and ``jobs.STOP_WAIT`` (15 s) this stays inside Docker's stop_grace_period (compose: 30s)
STOP_REQUESTS = 8


class _Redirect(http.server.BaseHTTPRequestHandler):
    def _go(self) -> None:
        host = self.headers.get("Host") or "localhost"
        host = host[: host.index("]") + 1] if host.startswith("[") else host.split(":", 1)[0]
        port = "" if PUBLIC_HTTPS_PORT == 443 else f":{PUBLIC_HTTPS_PORT}"
        self.send_response(308)
        self.send_header("Location", f"https://{host}{port}{self.path}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = _go

    def log_message(self, *_args) -> None:
        pass


def _uvicorn_cmd(https: bool) -> list[str]:
    # one worker, always: uvicorn would otherwise take WEB_CONCURRENCY from the environment and start several
    # processes, each with its own job worker and Dump lock (the app's lock file stops a second one anyway)
    # 0.74: uvicorn never rewrites the client from X-Forwarded-* (it believed them from any peer); the app's
    # ForwardedHeaders middleware does it, only for the addresses in the setting trusted_proxies
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--workers", "1",
           "--no-proxy-headers", "--timeout-graceful-shutdown", str(STOP_REQUESTS)]
    if https:
        cmd += ["--port", str(HTTPS_PORT), "--ssl-certfile", str(tls.cert_path()), "--ssl-keyfile", str(tls.key_path())]
    else:
        cmd += ["--port", str(HTTP_PORT)]
    return cmd


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    get_config().data_dir.mkdir(parents=True, exist_ok=True)
    try:
        single_instance.check()  # a second container on the same data folder: a clear error, nothing started
    except single_instance.AlreadyRunning as exc:
        log.error("%s", exc)
        sys.exit(3)
    child: subprocess.Popen | None = None
    stopping = False

    def stop(signum, _frame):
        nonlocal stopping
        stopping = True
        if child and child.poll() is None:
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    env = {**os.environ, "RC_SUPERVISED": "1"}

    while True:
        flag = tls.tls_dir() / tls.RESTART_FLAG
        flag.unlink(missing_ok=True)
        https = tls.enabled() and tls.has_certificate()
        if tls.enabled() and not https:
            log.warning("HTTPS is on but no certificate is stored: starting over HTTP")
        redirect = None
        if https:
            redirect = http.server.ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), _Redirect)
            threading.Thread(target=redirect.serve_forever, daemon=True).start()
            log.info("HTTPS on port %s; port %s redirects to https (public port %s)", HTTPS_PORT, HTTP_PORT,
                     PUBLIC_HTTPS_PORT)
        started = time.monotonic()
        child = subprocess.Popen(_uvicorn_cmd(https), env=env)
        code = child.wait()
        if redirect is not None:
            redirect.shutdown()
            redirect.server_close()
        if stopping:
            sys.exit(code)
        if flag.exists():
            log.info("Restarting (%s requested)", "HTTP" if https else "HTTPS")
            continue
        if https and time.monotonic() - started < EARLY_EXIT_SECONDS:
            log.error("HTTPS did not start (exit code %s): switching HTTPS off and starting over HTTP", code)
            tls.set_enabled(False)
            continue
        sys.exit(code)


if __name__ == "__main__":
    main()
