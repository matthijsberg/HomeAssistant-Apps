"""Streamable HTTP ASGI server wrapping pzfreo/build123d-mcp with HA security & workspace policy."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

import uvicorn

from . import __version__
from .config import AppConfig, load_config
from .dfm_profiles import MAX_STATIC_OBSTACLES
from .path_policy import export_policy_env, install_path_policy
from .security import CadMcpGatewayApp, WorkspacePathGuard
from .verify_runner import run_verification_op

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
    from mcp.server.mcpserver import MCPServer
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

    # Register read-only workspace discovery + v0.2 deterministic verification tools (idempotent)
    extra_tool_names = (
        "cad_workspace_info",
        "audit_fdm_printability",
        "check_swept_interference",
        "check_tolerance_stackup",
        "run_mechanical_verification",
    )
    for t_name in extra_tool_names:
        try:
            b123d_server.mcp.remove_tool(t_name)
        except Exception:
            logger.debug("%s tool not yet registered.", t_name)

    @b123d_server.mcp.tool(
        name="cad_workspace_info",
        annotations=ToolAnnotations(read_only_hint=True),
    )
    def cad_workspace_info(subdir: str = "") -> str:
        """Return configured CAD workspace roots, read-only roots (e.g. /share/kicad), path aliases, and CAD files in a directory."""
        return json.dumps(_build_workspace_info_payload(guard, subdir=subdir), indent=2)

    # Dedicated 2-worker executor caps concurrent verification subprocesses even if a caller cancels
    # mid-flight (an asyncio.Semaphore would release on cancellation while the subprocess still runs).
    verify_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cad-verify")

    async def _run_verify(op: str, payload: dict[str, Any]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            verify_executor,
            run_verification_op,
            op,
            payload,
            cfg.exec_timeout_seconds,
            cfg.memory_limit_mb,
        )

    async def audit_fdm_printability(
        path: str,
        profile: str = "generic_fdm_04",
        layer_height_mm: float = 0.0,
        nozzle_mm: float = 0.0,
        max_overhang_deg: float = 0.0,
        min_wall_mm: float = 0.0,
        check_support_free: bool = True,
        rules_path: str = "",
    ) -> str:
        """Run deterministic all-layer FDM printability & DFM audit on a STEP/STL/3MF part.

        Checks watertightness, body count, first-layer bed contact, exact all-layer (dz=layer_height_mm)
        floating islands, cantilevered overhang step-out/angle, anchored interior bridges/ceilings,
        single-nozzle morphological opening survival, exact hole-wall thickness, and sampled minimum
        local wall thickness. Profiles: generic_fdm_04, pla, pla_matte, pla_cf, petg, petg_hf,
        tpu_68d, tpu_95a, asa, abs.
        """
        resolved_path = str(guard.resolve_input(path))
        resolved_rules = str(guard.resolve_input(rules_path)) if rules_path.strip() else ""
        payload: dict[str, Any] = {
            "path": resolved_path,
            "profile_name": profile,
            "rules_path": resolved_rules,
            "layer_height_mm": layer_height_mm if layer_height_mm > 0 else None,
            "nozzle_mm": nozzle_mm if nozzle_mm > 0 else None,
            "max_overhang_deg": max_overhang_deg if max_overhang_deg > 0 else None,
            "min_wall_mm": min_wall_mm if min_wall_mm > 0 else None,
            "check_support_free": check_support_free,
        }
        result = await _run_verify("audit_fdm_printability", payload)
        return json.dumps(result, indent=2, allow_nan=False)

    async def check_swept_interference(
        moving_path: str,
        static_paths: list[str],
        motion_type: str = "translate",
        axis: str = "z",
        start: float = 0.0,
        end: float = -20.0,
        steps: int = 12,
        pivot_xy: list[float] | None = None,
        min_clearance_mm: float = 0.0,
    ) -> str:
        """Evaluate sampled-pose collision & clearance across a linear ('translate') or rotational ('rotate') sweep.

        Uses exact OCCT B-Rep boolean intersection + distance_to per sampled pose when all inputs are STEP,
        or deterministic trimesh containment/edge-crossing/sampled proximity for STL/3MF meshes.
        """
        resolved_moving = str(guard.resolve_input(moving_path))
        if not isinstance(static_paths, list) or not (1 <= len(static_paths) <= MAX_STATIC_OBSTACLES):
            raise ValueError(
                f"static_paths must be a list of 1 to {MAX_STATIC_OBSTACLES} obstacle paths."
            )
        resolved_statics = [str(guard.resolve_input(p)) for p in static_paths]
        if pivot_xy is None:
            pivot = [0.0, 0.0]
        elif isinstance(pivot_xy, list) and len(pivot_xy) == 2:
            pivot = [float(pivot_xy[0]), float(pivot_xy[1])]
        else:
            raise ValueError("pivot_xy must be a 2-element [x, y] list.")
        payload = {
            "moving_path": resolved_moving,
            "static_paths": resolved_statics,
            "motion_type": motion_type,
            "axis": axis,
            "start": start,
            "end": end,
            "steps": steps,
            "pivot_xy": pivot,
            "min_clearance_mm": min_clearance_mm,
        }
        result = await _run_verify("check_swept_interference", payload)
        return json.dumps(result, indent=2, allow_nan=False)

    async def check_tolerance_stackup(
        part_path: str,
        target_bore_nominal_mm: float,
        target_bore_tol_mm: float = 0.15,
        bore_axis: str = "z",
        bore_center_xy: list[float] | None = None,
        part_xy_tol_mm: float = 0.10,
        min_clearance_mm: float = 0.10,
        max_play_mm: float = 0.80,
    ) -> str:
        """Evaluate MMC (tightest), nominal, and LMC (loosest) cylindrical bore fit tolerance stackup."""
        resolved_part = str(guard.resolve_input(part_path))
        if bore_center_xy is None:
            center = [0.0, 0.0]
        elif isinstance(bore_center_xy, list) and len(bore_center_xy) == 2:
            center = [float(bore_center_xy[0]), float(bore_center_xy[1])]
        else:
            raise ValueError("bore_center_xy must be a 2-element [x, y] list.")
        payload = {
            "part_path": resolved_part,
            "target_bore_nominal_mm": target_bore_nominal_mm,
            "target_bore_tol_mm": target_bore_tol_mm,
            "bore_axis": bore_axis,
            "bore_center_xy": center,
            "part_xy_tol_mm": part_xy_tol_mm,
            "min_clearance_mm": min_clearance_mm,
            "max_play_mm": max_play_mm,
        }
        result = await _run_verify("check_tolerance_stackup", payload)
        return json.dumps(result, indent=2, allow_nan=False)

    async def run_mechanical_verification(
        parts: list[dict[str, Any]],
        default_profile: str = "generic_fdm_04",
        rules_path: str = "",
        sweeps: list[dict[str, Any]] | None = None,
        bore_checks: list[dict[str, Any]] | None = None,
    ) -> str:
        """Run unified mechanical verification pipeline (FDM printability + swept interference + bore stackup).

        Returns a single pass/warn/fail JSON gate report with prioritized action_items.
        """
        if not parts and not sweeps and not bore_checks:
            raise ValueError("At least one entry in parts, sweeps, or bore_checks is required.")
        if len(parts) > 32 or len(sweeps or []) > 16 or len(bore_checks or []) > 32:
            raise ValueError("Batch limits exceeded (max 32 parts, 16 sweeps, 32 bore_checks).")

        resolved_parts: list[dict[str, Any]] = []
        for item in parts:
            if not isinstance(item, dict) or "path" not in item:
                raise ValueError("Each parts entry must be an object with a 'path' key.")
            entry = dict(item)
            entry["path"] = str(guard.resolve_input(str(item["path"])))
            resolved_parts.append(entry)

        resolved_sweeps: list[dict[str, Any]] = []
        for sw in sweeps or []:
            if not isinstance(sw, dict) or "moving_path" not in sw or "static_paths" not in sw:
                raise ValueError("Each sweeps entry must include 'moving_path' and 'static_paths'.")
            raw_statics = sw["static_paths"]
            if not isinstance(raw_statics, list) or not (1 <= len(raw_statics) <= MAX_STATIC_OBSTACLES):
                raise ValueError(
                    f"Each sweep 'static_paths' must be a list of 1 to {MAX_STATIC_OBSTACLES} paths."
                )
            if "pivot_xy" in sw and (
                not isinstance(sw["pivot_xy"], (list, tuple)) or len(sw["pivot_xy"]) != 2
            ):
                raise ValueError("Each sweep 'pivot_xy' must be a 2-element [x, y] list.")
            entry = dict(sw)
            entry["moving_path"] = str(guard.resolve_input(str(sw["moving_path"])))
            entry["static_paths"] = [str(guard.resolve_input(str(p))) for p in raw_statics]
            resolved_sweeps.append(entry)

        resolved_bores: list[dict[str, Any]] = []
        for bc in bore_checks or []:
            if (
                not isinstance(bc, dict)
                or "part_path" not in bc
                or "target_bore_nominal_mm" not in bc
            ):
                raise ValueError(
                    "Each bore_checks entry must include 'part_path' and 'target_bore_nominal_mm'."
                )
            if "bore_center_xy" in bc and (
                not isinstance(bc["bore_center_xy"], (list, tuple))
                or len(bc["bore_center_xy"]) != 2
            ):
                raise ValueError("Each bore check 'bore_center_xy' must be a 2-element [x, y] list.")
            entry = dict(bc)
            entry["part_path"] = str(guard.resolve_input(str(bc["part_path"])))
            resolved_bores.append(entry)

        resolved_rules = str(guard.resolve_input(rules_path)) if rules_path.strip() else ""
        payload = {
            "parts": resolved_parts,
            "default_profile": default_profile,
            "rules_path": resolved_rules,
            "sweeps": resolved_sweeps,
            "bore_checks": resolved_bores,
        }
        result = await _run_verify("run_mechanical_verification", payload)
        return json.dumps(result, indent=2, allow_nan=False)

    # Register async verification tools directly via MCPServer.add_tool (bypassing build123d_mcp's
    # sync-only _report_failures decorator) so loop.run_in_executor(verify_executor, ...) runs
    # verification subprocesses off the ASGI event loop with a hard 2-worker concurrency cap.
    ro_hint = ToolAnnotations(read_only_hint=True)
    for fn in (
        audit_fdm_printability,
        check_swept_interference,
        check_tolerance_stackup,
        run_mechanical_verification,
    ):
        MCPServer.add_tool(b123d_server.mcp, fn, name=fn.__name__, annotations=ro_hint)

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
        "trimesh_version": _safe_dist_version("trimesh"),
        "shapely_version": _safe_dist_version("shapely"),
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
