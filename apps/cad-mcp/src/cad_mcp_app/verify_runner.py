"""Isolated subprocess runner for heavy mechanical/DFM verification operations.

Keeps OpenCascade, trimesh, shapely, and numpy out of the parent ASGI gateway process and
enforces strict env allowlisting, wall-clock timeouts (0 = unlimited), and fail-closed
RLIMIT_DATA memory caps per verification call.
"""

from __future__ import annotations

import json
import os
import resource
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

_MAX_ERR_CHARS = 1000
_ALLOWED_ENV_EXACT: frozenset[str] = frozenset(
    {
        "PATH",
        "PYTHONPATH",
        "HOME",
        "TMPDIR",
        "TZ",
        "LANG",
        "LC_ALL",
        "LIBGL_ALWAYS_SOFTWARE",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "CAD_MCP_PATH_POLICY_JSON",
    }
)
_ALLOWED_ENV_PREFIXES: tuple[str, ...] = ("CAD_MCP_MAX_AUDIT_",)


def _build_worker_env() -> dict[str, str]:
    """Construct a minimal allowlisted environment excluding tokens (bearer/supervisor/hassio)."""
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in _ALLOWED_ENV_EXACT or any(key.startswith(p) for p in _ALLOWED_ENV_PREFIXES):
            env[key] = value
    return env


def _apply_memory_limit(memory_limit_mb: int) -> None:
    """Enforce RLIMIT_DATA when memory_limit_mb > 0; fail closed if the OS rejects the limit."""
    if memory_limit_mb <= 0:
        return
    if not hasattr(resource, "RLIMIT_DATA"):
        raise RuntimeError(
            f"Requested memory_limit_mb={memory_limit_mb} cannot be enforced (RLIMIT_DATA unavailable)."
        )
    limit = int(memory_limit_mb) * 1024 * 1024
    try:
        resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
    except (ValueError, OSError) as exc:
        raise RuntimeError(
            f"Failed to enforce worker RLIMIT_DATA={memory_limit_mb} MB: {exc}"
        ) from exc


def _dispatch_op(op: str, payload: dict[str, Any]) -> dict[str, Any]:
    from .dfm_audit import (
        audit_fdm_printability_impl,
        check_swept_interference_impl,
        check_tolerance_stackup_impl,
        run_mechanical_verification_impl,
    )

    if op == "audit_fdm_printability":
        return audit_fdm_printability_impl(
            path=Path(payload["path"]),
            profile_name=str(payload.get("profile_name", "generic_fdm_04")),
            rules_path=Path(payload["rules_path"]) if payload.get("rules_path") else None,
            layer_height_mm=payload.get("layer_height_mm"),
            nozzle_mm=payload.get("nozzle_mm"),
            max_overhang_deg=payload.get("max_overhang_deg"),
            min_wall_mm=payload.get("min_wall_mm"),
            check_support_free=bool(payload.get("check_support_free", True)),
        )

    if op == "check_swept_interference":
        pivot = payload.get("pivot_xy", [0.0, 0.0])
        return check_swept_interference_impl(
            moving_path=Path(payload["moving_path"]),
            static_paths=[Path(p) for p in payload["static_paths"]],
            motion_type=str(payload.get("motion_type", "translate")),
            axis=str(payload.get("axis", "z")),
            start=float(payload.get("start", 0.0)),
            end=float(payload.get("end", -20.0)),
            steps=int(payload.get("steps", 12)),
            pivot_xy=(float(pivot[0]), float(pivot[1])),
            min_clearance_mm=float(payload.get("min_clearance_mm", 0.0)),
        )

    if op == "check_tolerance_stackup":
        center = payload.get("bore_center_xy", [0.0, 0.0])
        return check_tolerance_stackup_impl(
            part_path=Path(payload["part_path"]),
            target_bore_nominal_mm=float(payload["target_bore_nominal_mm"]),
            target_bore_tol_mm=float(payload.get("target_bore_tol_mm", 0.15)),
            bore_axis=str(payload.get("bore_axis", "z")),
            bore_center_xy=(float(center[0]), float(center[1])),
            part_xy_tol_mm=float(payload.get("part_xy_tol_mm", 0.10)),
            min_clearance_mm=float(payload.get("min_clearance_mm", 0.10)),
            max_play_mm=float(payload.get("max_play_mm", 0.80)),
        )

    if op == "run_mechanical_verification":
        return run_mechanical_verification_impl(
            parts=list(payload["parts"]),
            default_profile=str(payload.get("default_profile", "generic_fdm_04")),
            rules_path=Path(payload["rules_path"]) if payload.get("rules_path") else None,
            sweeps=payload.get("sweeps"),
            bore_checks=payload.get("bore_checks"),
        )

    raise ValueError(f"Unknown verification operation: {op}")


def run_verification_op(
    op: str,
    payload: dict[str, Any],
    timeout_s: float | int | None = 120,
    memory_limit_mb: int = 2048,
) -> dict[str, Any]:
    """Execute a verification operation in a bounded subprocess and return its JSON dict.

    ``timeout_s`` of 0 or None disables the wall-clock timeout; positive values are honored directly.
    """
    if timeout_s is None or float(timeout_s) == 0.0:
        effective_timeout: float | None = None
    elif float(timeout_s) > 0.0:
        effective_timeout = float(timeout_s)
    else:
        raise ValueError(f"timeout_s must be >= 0 or None, got {timeout_s!r}.")

    request = {
        "op": op,
        "payload": payload,
        "memory_limit_mb": int(memory_limit_mb),
    }
    env = _build_worker_env()
    try:
        proc = subprocess.run(  # nosec B603
            [sys.executable, "-m", "cad_mcp_app.verify_runner"],
            input=json.dumps(request, allow_nan=False),
            capture_output=True,
            text=True,
            timeout=effective_timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(
            f"Verification operation '{op}' timed out after {effective_timeout}s."
        ) from exc

    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "").strip()
        if len(err_msg) > _MAX_ERR_CHARS:
            err_msg = "... [truncated] " + err_msg[-_MAX_ERR_CHARS:]
        raise RuntimeError(
            f"Verification operation '{op}' failed: {err_msg or 'exit ' + str(proc.returncode)}"
        )

    stdout_text = proc.stdout.strip()
    marker = "__CAD_MCP_VERIFY_JSON__:"
    for line in reversed(stdout_text.splitlines()):
        if line.startswith(marker):
            return json.loads(line[len(marker) :])
    raise RuntimeError(f"Verification worker did not emit structured output: {stdout_text[:300]}")


def _cli_main() -> None:
    try:
        raw = sys.stdin.read()
        req = json.loads(raw)
        _apply_memory_limit(int(req.get("memory_limit_mb", 0)))
        result = _dispatch_op(str(req["op"]), dict(req.get("payload") or {}))
        print(f"__CAD_MCP_VERIFY_JSON__:{json.dumps(result, allow_nan=False)}", flush=True)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    _cli_main()
