"""Container health check: the app answers over HTTP, or over HTTPS when that is on."""

import os
import ssl
import sys
import urllib.request

# the in-container ports, as in serve.listen_ports (RC_HTTP_PORT / RC_HTTPS_PORT name host ports in deployments)
HTTP_PORT = os.environ.get("RC_HTTP_LISTEN_PORT", "8080")
HTTPS_PORT = os.environ.get("RC_HTTPS_LISTEN_PORT", "8443")


def ok(url: str, context: ssl.SSLContext | None = None) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=4, context=context) as r:  # noqa: S310 - fixed local URLs
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":
    unverified = ssl._create_unverified_context()  # noqa: S323 - our own certificate, local loopback
    sys.exit(0 if ok(f"https://127.0.0.1:{HTTPS_PORT}/api/health", unverified)
             or ok(f"http://127.0.0.1:{HTTP_PORT}/api/health") else 1)
