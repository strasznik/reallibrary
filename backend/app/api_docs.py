"""The administrator's page with the API description (``/api/docs``, Swagger UI).

Swagger UI is 2 MB of somebody else's script for one rarely opened page, so it is not part of the app: the browser reads
it from a CDN. One version is named, with the hash of each file (``integrity``): a file that was changed there does not
run. The page's own policy lets nothing else in: these two files and the script below, and requests to this server only.

A new version: both hashes again, of the files read at the new addresses
(``openssl dgst -sha384 -binary <file> | base64 -w0``)."""

import base64
import hashlib
import html
import json

from fastapi.responses import HTMLResponse

_CDN = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"
SCRIPT = (f"{_CDN}/swagger-ui-bundle.js", "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+")
STYLE = (f"{_CDN}/swagger-ui.css", "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc")


def page(title: str, openapi_url: str) -> HTMLResponse:
    start = ('SwaggerUIBundle({url: %s, dom_id: "#swagger-ui", deepLinking: true, showExtensions: true, '
             'showCommonExtensions: true});' % json.dumps(openapi_url))
    policy = "; ".join([
        "default-src 'none'",
        f"script-src {SCRIPT[0]} 'sha256-{base64.b64encode(hashlib.sha256(start.encode()).digest()).decode()}'",
        f"style-src {STYLE[0]} 'unsafe-inline'",  # Swagger UI writes style attributes
        "img-src 'self' data:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'self'",
    ])
    return HTMLResponse(f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="{STYLE[0]}" integrity="{STYLE[1]}" crossorigin="anonymous">
<link rel="icon" href="/favicon.ico">
<title>{html.escape(title)}</title>
</head>
<body>
<div id="swagger-ui"></div>
<script src="{SCRIPT[0]}" integrity="{SCRIPT[1]}" crossorigin="anonymous"></script>
<script>{start}</script>
</body>
</html>
""", headers={"Content-Security-Policy": policy})
