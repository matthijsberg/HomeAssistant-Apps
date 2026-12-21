"""Streamable HTTP ASGI server wrapping pzfreo/build123d-mcp with HA security & workspace policy."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import socket
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

import uvicorn

from . import __version__
from .config import AppConfig, load_config
from .path_policy import export_policy_env, install_path_policy
from .security import CadMcpGatewayApp, WorkspacePathGuard

logger = logging.getLogger("cad_mcp_app")

_STATIC_ALLOWED_HOSTS: tuple[str, ...] = (
    "127.0.0.1:*",
    "localhost:*",
    "[::1]:*",
    "local-cad-mcp",
    "local-cad-mcp:*",
)
_STATIC_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
    "http://local-cad-mcp",
    "http://local-cad-mcp:*",
)
_CAD_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {".step", ".stp", ".stl", ".3mf", ".dxf", ".svg", ".py", ".png"}
)


def _safe_dist_version(pkg_name: str) -> str:
    try:
        return dist_version(pkg_name)
    except PackageNotFoundError:
        return "unavailable"


def _check_vtk_spec_available() -> bool:
    """Check VTK package availability without importing VTK into the parent gateway process."""
    return importlib.util.find_spec("vtk") is not None


def _build_allowed_hosts_and_origins(extra_hosts: list[str]) -> tuple[list[str], list[str]]:
    """Build DNS-rebinding allowlists including dynamic Supervisor container hostname."""
    hosts: list[str] = list(_STATIC_ALLOWED_HOSTS)
    origins: list[str] = list(_STATIC_ALLOWED_ORIGINS)

    # Repository installs receive a Supervisor DNS hostname like <repo-hash>-cad-mcp
    dynamic_names: list[str] = []
    for candidate in (socket.gethostname(), os.environ.get("HOSTNAME", "")):
        cleaned = candidate.strip()
        if cleaned and cleaned not in dynamic_names:
            dynamic_names.append(cleaned)

    for name in dynamic_names:
        for entry in (name, f"{name}:*"):
            if entry not in hosts:
                hosts.append(entry)
        for origin in (f"http://{name}", f"http://{name}:*"):
            if origin not in origins:
                origins.append(origin)

    for extra in extra_hosts:
        cleaned = extra.strip()
        if cleaned:
            if cleaned not in hosts:
                hosts.append(cleaned)
            for origin in (f"http://{cleaned}", f"https://{cleaned}"):
                if origin not in origins:
                    origins.append(origin)

    return hosts, origins


def _validate_library_path(raw_library_path: str, guard: WorkspacePathGuard) -> str:
    if not raw_library_path or not raw_library_path.strip():
        return ""
    resolved = guard.resolve_input(raw_library_path)
    if not resolved.is_dir():
        raise ValueError(f"Configured library_path is not an existing directory: {resolved}")
    return str(resolved)


def _build_workspace_info_payload(guard: WorkspacePathGuard, subdir: str = "") -> dict[str, Any]:
    target = guard.resolve_input(subdir) if subdir.strip() else guard.workspace_root
    entries: list[dict[str, Any]] = []
    if target.is_dir():
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith("."):
                continue
            try:
                resolved_child = Path(os.path.realpath(str(child)))
                if not guard.is_readable_path(resolved_child):
                    continue
                if resolved_child.is_dir():
                    entries.append({"name": child.name, "type": "dir", "path": str(child)})
                elif child.suffix.lower() in _CAD_FILE_EXTENSIONS:
                    stat_res = resolved_child.stat()
                    entries.append(
                        {
                            "name": child.name,
                            "type": "file",
                            "path": str(child),
                            "size_bytes": stat_res.st_size,
                        }
                    )
            except OSError:
                continue
            if len(entries) >= 200:
                break

    return {
        "workspace_root": str(guard.workspace_root),
        "allowed_write_roots": [str(p) for p in guard.allowed_write_roots],
        "allowed_read_roots": [str(p) for p in guard.allowed_read_roots],
        "explicit_read_only_roots": [str(p) for p in guard.explicit_read_only_roots],
        "path_aliases": [
            {"from": a.from_prefix, "to": a.to_prefix} for a in guard.path_aliases
        ],
        "read_only": guard.read_only,
        "listed_directory": str(target),
        "entries": entries,
    }


def _configure_upstream_server(cfg: AppConfig, guard: WorkspacePathGuard) -> tuple[Any, Any]:
    """Configure build123d_mcp.server and return (upstream_server_module, asgi_app)."""
    # Export and enforce fail-closed path policy BEFORE importing build123d_mcp.server / worker tools
    export_policy_env(guard)
    if not install_path_policy(guard):
        raise RuntimeError("Path policy installation unexpectedly returned False.")

    # Ensure workspace_root exists and align process cwd so relative paths default cleanly
    try:
        guard.workspace_root.mkdir(parents=True, exist_ok=True)
        os.chdir(guard.workspace_root)
    except OSError as exc:
        logger.warning("Could not chdir to workspace_root %s: %s", guard.workspace_root, exc)

    from build123d_mcp import server as b123d_server
    from build123d_mcp.session_registry import SessionRegistry
    from build123d_mcp.worker import WorkerSession
    from mcp.server.transport_security import TransportSecuritySettings
    from mcp.types import ToolAnnotations

    library_path = _validate_library_path(cfg.library_path, guard)
    extra_imports = cfg.parsed_extra_imports()
    if extra_imports:
        import build123d_mcp.security as b123d_sec

        b123d_sec.EXTRA_ALLOWED_IMPORTS.update(extra_imports)

    # Explicitly pass None when 0 so unlimited semantics never rely on upstream defaults
    session_kwargs: dict[str, Any] = {
        "library_path": library_path,
        "allow_all_imports": False,
        "extra_allowed_imports": extra_imports,
        "exec_timeout": cfg.exec_timeout_seconds,
        "no_sandbox": False,
        "memory_limit_mb": cfg.memory_limit_mb if cfg.memory_limit_mb > 0 else None,
        "cpu_limit_s": cfg.cpu_limit_seconds if cfg.cpu_limit_seconds > 0 else None,
    }

    b123d_server.configure(WorkerSession(**session_kwargs))

    if cfg.max_sessions > 1:
        b123d_server.configure_registry(
            SessionRegistry(
                factory=lambda: WorkerSession(**session_kwargs),
                max_sessions=cfg.max_sessions,
                idle_timeout_s=cfg.session_idle_timeout_seconds,
            )
        )

    allowed_hosts, allowed_origins = _build_allowed_hosts_and_origins(cfg.allowed_hosts)
    b123d_server.configure_transport_security(
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
        )
    )

    disabled_groups = cfg.parsed_disabled_tool_groups()
    b123d_server.apply_tool_visibility(disabled_groups, has_library=bool(library_path))

    # Containerized HA App should not expose local skill-file installer
    try:
        b123d_server.mcp.remove_tool("install_skill")
    except Exception:
        logger.debug("install_skill tool was already absent.")

    # Register read-only workspace discovery helper (idempotent if called multiple times in tests)
    try:
        b123d_server.mcp.remove_tool("cad_workspace_info")
    except Exception:
        logger.debug("cad_workspace_info tool not yet registered.")

    @b123d_server.mcp.tool(
        name="cad_workspace_info",
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def cad_workspace_info(subdir: str = "") -> str:
        """Return configured CAD workspace roots, read-only roots (e.g. /share/kicad), path aliases, and CAD files in a directory."""
        return json.dumps(_build_workspace_info_payload(guard, subdir=subdir), indent=2)

    return b123d_server, b123d_server.http_app()


def create_asgi_app(
    config: AppConfig | None = None,
    upstream_mcp_app: Any | None = None,
) -> CadMcpGatewayApp:
    """Create the pure ASGI gateway app exposing GET /health and Streamable HTTP /mcp."""
    cfg = config or load_config()
    if not cfg.bearer_token.strip() and not cfg.allow_no_auth:
        raise RuntimeError(
            "Refusing to start CAD Headless MCP without a Bearer token. "
            "Configure bearer_token or let run.sh provision /data/bearer_token.txt "
            "(or set CAD_MCP_ALLOW_NO_AUTH=1 for local unauthenticated development)."
        )

    guard = WorkspacePathGuard(
        workspace_root=cfg.workspace_root,
        allowed_write_roots=cfg.effective_write_roots(),
        allowed_read_roots=cfg.allowed_read_roots,
        path_aliases=cfg.path_aliases,
        read_only=cfg.read_only,
    )

    b123d_server: Any = None
    if upstream_mcp_app is None:
        b123d_server, mcp_http_app = _configure_upstream_server(cfg, guard)
    else:
        mcp_http_app = upstream_mcp_app

    # Cache static metadata once at startup (avoids importing VTK into parent gateway RAM)
    cached_versions = {
        "build123d_mcp_version": _safe_dist_version("build123d-mcp"),
        "build123d_version": _safe_dist_version("build123d"),
        "bd_warehouse_version": _safe_dist_version("bd-warehouse"),
        "augura_version": _safe_dist_version("augura"),
        "specify_core_version": _safe_dist_version("specify-core"),
        "vtk_available": _check_vtk_spec_available(),
    }

    async def health_provider() -> dict[str, Any]:
        tool_count: int | None = None
        if b123d_server is not None:
            try:
                tools = await b123d_server.mcp.list_tools()
                tool_count = len(tools)
            except Exception:
                tool_count = None

        return {
            "status": "ok",
            "service": "cad-headless-mcp",
            "version": __version__,
            **cached_versions,
            "max_sessions": cfg.max_sessions,
            "tool_count": tool_count,
            "auth_enabled": bool(cfg.bearer_token.strip()),
        }

    return CadMcpGatewayApp(
        mcp_app=mcp_http_app,
        bearer_token=cfg.bearer_token,
        health_provider=health_provider,
        allow_no_auth=cfg.allow_no_auth,
    )


def main() -> None:
    """Entrypoint with self-healing startup diagnostics."""
    try:
        cfg = load_config()
        # Strip bearer secret from process environment before any CAD worker subprocesses spawn
        os.environ.pop("CAD_MCP_BEARER_TOKEN", None)

        logging.basicConfig(
            level=getattr(logging, cfg.log_level.upper(), logging.INFO),
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )
        app = create_asgi_app(cfg)
        logger.info(
            "Starting CAD Headless MCP v%s on %s:%s (workspace_root=%s, read_roots=%s, read_only=%s, max_sessions=%d, cpu_limit_s=%d, auth=%s)",
            __version__,
            cfg.host,
            cfg.port,
            cfg.workspace_root,
            [str(p) for p in cfg.effective_read_roots()],
            cfg.read_only,
            cfg.max_sessions,
            cfg.cpu_limit_seconds,
            "enabled" if cfg.bearer_token.strip() else "disabled",
        )
        uvicorn.run(app, host=cfg.host, port=cfg.port, log_level=cfg.log_level)
    except Exception as exc:
        print(
            f"\n[FATAL] CAD Headless MCP failed to start: {exc}\n"
            "Fix check: verify /data/options.json syntax, non-empty bearer token, workspace paths,\n"
            "and Python dependencies (`/opt/venv/bin/python3 -m pip check`).",
            file=sys.stderr,
        )
        raise


if __name__ == "__main__":
    main()
