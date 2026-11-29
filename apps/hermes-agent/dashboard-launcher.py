"""Launch an add-on dashboard in exactly the assigned HERMES_HOME.

Upstream 1.3.5/1.3.7 behaviour (exact profile home, gateway lifecycle refusal)
plus the fork's access layer (add-on 2.8.0):

* Every HTTP and WebSocket request must carry the proxy secret that only nginx
  adds. Local processes on 127.0.0.1 (e.g. the coding-agent user) get 403 for
  everything, including index.html with its embedded session token.
* nginx sends the caller's role. ``user`` (a non-admin Home Assistant user on
  their own profile) cannot reach root-equivalent endpoints: terminals, file
  browser, secret reveal, raw config, MCP servers, plugin/skill installs,
  Hermes updates, operations, or other profiles.
"""

from __future__ import annotations

import hmac
import importlib.util
import os
from pathlib import Path
import re
import sys


_GATEWAY_LIFECYCLE_PATHS = frozenset({
    "/api/gateway/start", "/api/gateway/stop", "/api/gateway/restart",
})

_SECRET_ENV = "HERMES_ADDON_DASHBOARD_PROXY_SECRET"
_PROFILE_ENV = "HERMES_ADDON_DASHBOARD_PROFILE"
_SECRET_HEADER = b"x-hermes-proxy-secret"
_ROLE_HEADER = b"x-hermes-role"

# Blocked for role=user regardless of method.
_USER_DENY_PREFIXES = (
    "/api/pty",
    "/api/env/reveal",
    "/api/config/raw",
    "/api/files",
    "/api/fs/",
    "/api/git/",
    "/api/ops/",
    "/api/hermes/update",
    "/api/gateway/",
    "/api/mcp/",
    "/api/credentials/",
    "/api/tools/terminal/",
    "/api/tools/computer-use/",
    "/api/skills/hub/",
    "/api/dashboard/agent-plugins",
    "/api/profiles/import",
)
# Blocked for role=user unless the method is read-only.
_USER_READONLY_PREFIXES = (
    "/api/dashboard/",
    "/api/skills",
)
_USER_WRITE_ALLOWED = frozenset({"/api/skills/toggle"})
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_PROFILE_PATH = re.compile(r"^/api/profiles/([^/]+)(/.*)?$")
_PROFILE_SELF_WRITE = frozenset({"/soul", "/description", "/model", "/describe-auto"})


def user_may_access(method: str, path: str, own_profile: str) -> bool:
    """Endpoint policy for a non-admin user on their own dashboard."""
    path = "/" + path.lstrip("/")
    if any(path == p or path.startswith(p) for p in _USER_DENY_PREFIXES):
        return False
    if method not in _READ_METHODS and path not in _USER_WRITE_ALLOWED:
        if any(path.startswith(p) for p in _USER_READONLY_PREFIXES):
            return False
    if path == "/api/profiles" or path.startswith("/api/profiles/active"):
        return method in _READ_METHODS
    match = _PROFILE_PATH.match(path)
    if match:
        if match.group(1) != own_profile:
            return False
        if method not in _READ_METHODS:
            return (match.group(2) or "") in _PROFILE_SELF_WRITE
    return True


class AddonAccessMiddleware:
    """Pure ASGI, so WebSocket routes such as /api/pty are covered too."""

    def __init__(self, app, secret: str, own_profile: str) -> None:
        self.app = app
        self.secret = secret.encode()
        self.own_profile = own_profile

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        if not hmac.compare_digest(headers.get(_SECRET_HEADER, b""), self.secret):
            return await self._deny(scope, send, "dashboard is only reachable through the add-on proxy")
        role = headers.get(_ROLE_HEADER, b"user")
        method = scope.get("method", "GET") if scope["type"] == "http" else "GET"
        if role != b"admin" and not user_may_access(method, scope.get("path", "/"), self.own_profile):
            return await self._deny(scope, send, "not available for non-admin Home Assistant users")
        return await self.app(scope, receive, send)

    @staticmethod
    async def _deny(scope, send, detail: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        body = ('{"detail":"%s"}' % detail).encode()
        await send({"type": "http.response.start", "status": 403, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
        ]})
        await send({"type": "http.response.body", "body": body})


def install_access_guard(app, secret: str, own_profile: str) -> None:
    """Outermost middleware: reject before Hermes serves anything."""
    from starlette.middleware import Middleware

    app.user_middleware.insert(0, Middleware(AddonAccessMiddleware, secret=secret, own_profile=own_profile))


def install_gateway_lifecycle_guard(app) -> None:
    """Refuse dashboard lifecycle controls; run.sh owns the fixed gateway slots."""
    @app.middleware("http")
    async def reject_gateway_lifecycle(request, call_next):
        if request.method == "POST" and request.url.path in _GATEWAY_LIFECYCLE_PATHS:
            from fastapi.responses import JSONResponse

            return JSONResponse(status_code=409, content={"detail": (
                "Home Assistant owns gateway lifecycle in this add-on. "
                "Use the Home Assistant add-on Start/Stop/Restart controls instead."
            )})
        return await call_next(request)

    # Keep upstream authentication and Host checks outside this refusal.
    app.user_middleware.append(app.user_middleware.pop(0))


def main() -> None:
    script = Path(__file__).absolute()
    installed = script.with_name("hermes-gateway-launcher.py")
    gateway_script = installed if installed.is_file() else script.with_name("gateway-launcher.py")
    spec = importlib.util.spec_from_file_location("hermes_addon_gateway_helpers", gateway_script)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load gateway launcher helpers from {gateway_script}")
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)

    sys.argv[0] = str(script)
    if sys.argv[1:2] != ["dashboard"]:
        sys.argv.insert(1, "dashboard")
    if "--isolated" not in sys.argv[1:]:
        sys.argv.append("--isolated")
    helpers._activate_pm_dependencies()
    # Read, not popped: Hermes may still re-exec this script on its managed
    # interpreter while importing, and the new process needs the values too.
    secret = os.environ.get(_SECRET_ENV, "")
    own_profile = os.environ.get(_PROFILE_ENV, "default")
    if not secret:
        raise RuntimeError(f"missing {_SECRET_ENV}")
    hermes_main = helpers._import_fixed_profile_main()
    from hermes_cli.web_server import app

    install_gateway_lifecycle_guard(app)
    install_access_guard(app, secret, own_profile)
    hermes_main()


if __name__ == "__main__":
    main()
