"""Sitecustomize hook installed in /opt/venv so spawned worker subprocesses fail closed on policy errors."""

from __future__ import annotations

import os
import sys

if os.environ.get("CAD_MCP_PATH_POLICY_JSON"):
    try:
        from cad_mcp_app.path_policy import install_path_policy_from_env

        if not install_path_policy_from_env():
            raise RuntimeError("install_path_policy_from_env() returned False.")
    except Exception as exc:
        print(
            f"[CAD-MCP] FATAL: failed to enforce worker workspace path policy: {exc}",
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)
