"""Local-only guard for Backlot Studio writes.

Backlot binds to loopback and rejects foreign Host headers, but a local server
is still reachable from any page the user has open. Studio therefore requires
two independent browser-side proofs on every request:

1. ``X-Backlot-Token`` matches a per-process random token that is only
   embedded in Backlot's own HTML. A cross-origin page cannot read it, and a
   custom header forces a CORS preflight we never approve.
2. Any ``Origin``/``Referer`` header that is present must point at loopback
   Backlot itself; a foreign origin is rejected outright.
"""

from __future__ import annotations

import secrets
from typing import Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

SESSION_TOKEN = secrets.token_urlsafe(32)
TOKEN_HEADER = "x-backlot-token"
META_TAG = '<meta name="backlot-token" content="{token}">'

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def inject_token(html: str) -> str:
    """Embed the session token in Backlot's own HTML documents."""
    meta = META_TAG.format(token=SESSION_TOKEN)
    if 'name="backlot-token"' in html:
        return html
    if "<head>" in html:
        return html.replace("<head>", f"<head>\n{meta}", 1)
    return f"{meta}\n{html}"


def _origin_allowed(origin: Optional[str], request: Request) -> bool:
    if not origin:
        return True
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False
    host = parts.hostname or ""
    if host not in _LOOPBACK_HOSTS:
        return False
    port = parts.port
    expected_port = request.url.port
    if port is not None and expected_port is not None and port != expected_port:
        return False
    return True


def guard(request: Request) -> None:
    """Raise 403 unless the request proves it came from Backlot itself.

    The token travels only in a header. Query-string tokens are refused so a
    session token can never land in browser history, server access logs, or a
    copied media URL.
    """
    token = request.headers.get(TOKEN_HEADER)
    if not token or not secrets.compare_digest(token, SESSION_TOKEN):
        raise HTTPException(status_code=403, detail="missing or invalid Backlot token")
    origin = request.headers.get("origin")
    if origin is not None and not _origin_allowed(origin, request):
        raise HTTPException(status_code=403, detail="origin not allowed")
    if origin is None:
        referer = request.headers.get("referer")
        if referer and not _origin_allowed(referer, request):
            raise HTTPException(status_code=403, detail="referrer not allowed")
