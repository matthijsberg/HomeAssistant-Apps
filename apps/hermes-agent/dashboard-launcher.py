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

import base64
import hashlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs


_GATEWAY_LIFECYCLE_PATHS = frozenset({
    "/api/gateway/start", "/api/gateway/stop", "/api/gateway/restart",
    "/api/gateway/migrate",
})

_SECRET_ENV = "HERMES_ADDON_DASHBOARD_PROXY_SECRET"
_PROFILE_ENV = "HERMES_ADDON_DASHBOARD_PROFILE"
_DASHBOARD_UI_ENV = "HERMES_ADDON_DASHBOARD_UI"
_SOURCE_DIR_ENV = "HERMES_ADDON_SOURCE_DIR"
_SESSION_TOKEN_ENV = "HERMES_DASHBOARD_SESSION_TOKEN"
_SECRET_HEADER = b"x-hermes-proxy-secret"
_ROLE_HEADER = b"x-hermes-role"

# Blocked for role=user regardless of method.
_USER_DENY_PREFIXES = (
    "/api/pty",
    "/api/host-terminal",
    "/api/env/reveal",
    "/api/config/raw",
    "/api/files",
    "/api/fs/",
    "/api/git/",
    "/api/ops/",
    "/api/hermes/update",
    "/api/gateway/",
    "/api/gateway-connections",
    "/api/mcp/",
    "/api/credentials/",
    "/api/tools/terminal/",
    "/api/tools/computer-use/",
    "/api/skills/hub/",
    "/api/dashboard/agent-plugins",
    "/api/desktop-plugins",
    "/api/local-models",
    "/api/webapp-access",
    "/api/webapp/window-ticket",
    "/api/actions",
    "/api/peer",
    "/api/relay",
    "/api/pool/claim",
    "/api/messaging/relay",
    "/api/cloud",
    "/api/pairing",
    "/api/webhooks",
    "/webapp",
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
_CSP_SCRIPT_SRC_RE = re.compile(r"(script-src\b[^;]*)")


def user_may_access(
    method: str, path: str, own_profile: str, query_string: bytes = b""
) -> bool:
    """Endpoint policy for a non-admin user on their own dashboard."""
    path = re.sub(r"/+", "/", "/" + path.lstrip("/"))
    if any(
        (path == p or path.startswith(p)) if p.endswith("/") else (path == p or path.startswith(p + "/"))
        for p in _USER_DENY_PREFIXES
    ):
        return False
    if path == "/api/webapp/socket-ticket":
        params = parse_qs(query_string.decode("latin1"), keep_blank_values=True)
        if params.get("socket") != ["gateway"]:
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


def _webapp_bootstrap_script(token: str) -> str:
    """Seed the Webapp tab's sessionStorage credential after proxy auth succeeds."""
    token_json = (
        json.dumps(token)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    return (
        "(function(){try{"
        "var b=typeof window.__HERMES_BASE_PATH__==='string'?window.__HERMES_BASE_PATH__:'';"
        "b=b.replace(/\\/+$/,'');"
        "if(b&&b.charAt(0)!=='/')b='/'+b;"
        "sessionStorage.setItem('hermes.webapp.session.v1:'+JSON.stringify([window.location.origin,b]),"
        f"{token_json}"
        ");}catch(e){}})();"
    )


def _rewrite_webapp_csp(csp: str, script_sha256: str) -> str:
    """Permit same-origin HA Ingress framing and the authenticated bootstrap script hash."""
    updated = csp.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
    hash_token = f"'sha256-{script_sha256}'"
    if hash_token not in updated:
        if _CSP_SCRIPT_SRC_RE.search(updated):
            updated = _CSP_SCRIPT_SRC_RE.sub(rf"\1 {hash_token}", updated, count=1)
        elif updated:
            updated = f"{updated}; script-src 'self' {hash_token}"
    return updated


def _inject_webapp_bootstrap_html(
    body: bytes, headers: list[tuple[bytes, bytes]], token: str
) -> tuple[bytes, list[tuple[bytes, bytes]]]:
    script_body = _webapp_bootstrap_script(token)
    script_sha256 = base64.b64encode(
        hashlib.sha256(script_body.encode("utf-8")).digest()
    ).decode("ascii")
    script_tag = f"<script>{script_body}</script>"
    html = body.decode("utf-8", errors="replace")
    if "</head>" in html:
        html = html.replace("</head>", f"{script_tag}</head>", 1)
    elif "<body" in html:
        html = re.sub(r"(<body\b[^>]*>)", rf"\1{script_tag}", html, count=1)
    else:
        html = html + script_tag
    new_body = html.encode("utf-8")

    new_headers: list[tuple[bytes, bytes]] = []
    for k, v in headers:
        kl = k.lower()
        if kl == b"content-length":
            continue
        if kl == b"content-security-policy":
            rewritten = _rewrite_webapp_csp(v.decode("latin1"), script_sha256)
            new_headers.append((k, rewritten.encode("latin1")))
        else:
            new_headers.append((k, v))
    new_headers.append((b"content-length", str(len(new_body)).encode("ascii")))
    return new_body, new_headers


def _resolve_webapp_dist(source_dir: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    env_override = os.environ.get("HERMES_WEBAPP_DIST", "").strip()
    if env_override:
        candidates.append(Path(env_override))
    if source_dir is not None:
        candidates.append(source_dir / "apps" / "desktop" / "dist-webapp")
    env_src = os.environ.get(_SOURCE_DIR_ENV, "").strip()
    if env_src:
        candidates.append(Path(env_src) / "apps" / "desktop" / "dist-webapp")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


def configure_dashboard_ui(app, requested_ui: str, source_dir: Path | None = None) -> str:
    """Configure classic dashboard vs new Hermes Webapp on the FastAPI app.

    Returns the active surface ("classic" or "webapp"). Falls back safely to
    "classic" if the requested Webapp bundle is unavailable on this checkout.
    """
    ui = (requested_ui or "classic").strip().lower()
    if ui != "webapp":
        return "classic"
    webapp_dist = _resolve_webapp_dist(source_dir)
    if webapp_dist is None:
        print(
            "[dashboard-launcher] WARNING: dashboard_ui=webapp requested, but "
            "apps/desktop/dist-webapp/index.html was not found — falling back to classic",
            file=sys.stderr,
        )
        return "classic"
    app.state.web_dist = webapp_dist
    app.state.ui_surface = "webapp"
    print(f"[dashboard-launcher] Serving new Hermes Webapp from {webapp_dist}", file=sys.stderr)
    return "webapp"


class AddonAccessMiddleware:
    """Pure ASGI, so WebSocket routes such as /api/pty are covered too."""

    def __init__(
        self, app, secret: str, own_profile: str, webapp_session_token: str = ""
    ) -> None:
        self.app = app
        self.secret = secret.encode()
        self.own_profile = own_profile
        self.webapp_session_token = webapp_session_token

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        if not hmac.compare_digest(headers.get(_SECRET_HEADER, b""), self.secret):
            return await self._deny(scope, send, "dashboard is only reachable through the add-on proxy")
        role = headers.get(_ROLE_HEADER, b"user")
        method = scope.get("method", "GET") if scope["type"] == "http" else "GET"
        path = scope.get("path", "/")
        query_string = scope.get("query_string", b"")
        if role != b"admin" and not user_may_access(method, path, self.own_profile, query_string):
            return await self._deny(scope, send, "not available for non-admin Home Assistant users")
        if (
            self.webapp_session_token
            and scope["type"] == "http"
            and method == "GET"
            and not ("/" + path.lstrip("/")).startswith("/api/")
        ):
            return await self._call_with_webapp_html_bridge(scope, receive, send)
        return await self.app(scope, receive, send)

    async def _call_with_webapp_html_bridge(self, scope, receive, send) -> None:
        """Adapt uncompressed 200 text/html Webapp pages for authenticated HA Ingress."""
        response_started = False
        buffer_html = False
        start_message: dict | None = None
        chunks: list[bytes] = []

        async def send_wrapper(message):
            nonlocal response_started, buffer_html, start_message
            if message["type"] == "http.response.start":
                status = message.get("status", 200)
                hdrs: list[tuple[bytes, bytes]] = list(message.get("headers") or ())
                ctype = ""
                cenc = ""
                for k, v in hdrs:
                    kl = k.lower()
                    if kl == b"content-type":
                        ctype = v.decode("latin1").lower()
                    elif kl == b"content-encoding":
                        cenc = v.decode("latin1").lower()
                if status == 200 and ctype.startswith("text/html") and not cenc:
                    buffer_html = True
                    start_message = dict(message)
                    return
                response_started = True
                await send(message)
                return
            if message["type"] == "http.response.body" and buffer_html and start_message is not None:
                chunks.append(message.get("body") or b"")
                if not message.get("more_body", False):
                    raw_body = b"".join(chunks)
                    new_body, new_headers = _inject_webapp_bootstrap_html(
                        raw_body, list(start_message.get("headers") or ()),
                        self.webapp_session_token,
                    )
                    start_message["headers"] = new_headers
                    await send(start_message)
                    await send({"type": "http.response.body", "body": new_body, "more_body": False})
                return
            if not response_started and message["type"] == "http.response.body":
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)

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


def install_access_guard(
    app, secret: str, own_profile: str, webapp_session_token: str = ""
) -> None:
    """Outermost middleware: reject before Hermes serves anything."""
    from starlette.middleware import Middleware

    app.user_middleware.insert(
        0,
        Middleware(
            AddonAccessMiddleware,
            secret=secret,
            own_profile=own_profile,
            webapp_session_token=webapp_session_token,
        ),
    )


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
    requested_ui = os.environ.get(_DASHBOARD_UI_ENV, "classic")
    session_token = os.environ.get(_SESSION_TOKEN_ENV, "")
    if not secret:
        raise RuntimeError(f"missing {_SECRET_ENV}")
    hermes_main = helpers._import_fixed_profile_main()
    from hermes_cli.web_server import app

    active_ui = configure_dashboard_ui(app, requested_ui)
    install_gateway_lifecycle_guard(app)
    install_access_guard(
        app,
        secret,
        own_profile,
        webapp_session_token=session_token if active_ui == "webapp" else "",
    )
    hermes_main()


if __name__ == "__main__":
    main()
