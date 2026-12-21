"""Configuration loader for CAD Headless MCP Home Assistant App."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

LogLevel = Literal["debug", "info", "warning", "error"]


class PathAlias(BaseModel):
    """Maps a client-visible path prefix to a container-local path prefix."""

    from_prefix: str = Field(alias="from")
    to_prefix: str = Field(alias="to")

    model_config = {"populate_by_name": True}


class AppConfig(BaseModel):
    """Runtime configuration resolved from HA options.json and environment variables."""

    workspace_root: Path = Field(default=Path("/share/cad"))
    allowed_roots: list[Path] = Field(default_factory=lambda: [Path("/share/cad")])
    allowed_read_roots: list[Path] = Field(default_factory=lambda: [Path("/share/kicad")])
    path_aliases: list[PathAlias] = Field(default_factory=list)
    library_path: str = ""
    read_only: bool = False
    allow_imports: str = ""
    disable_tool_groups: str = "drawing"
    exec_timeout_seconds: int = Field(default=120, ge=10, le=900)
    memory_limit_mb: int = Field(default=2048, ge=0, le=16384)
    cpu_limit_seconds: int = Field(default=0, ge=0, le=3600)
    max_sessions: int = Field(default=2, ge=1, le=8)
    session_idle_timeout_seconds: int = Field(default=1800, ge=60, le=86400)
    allowed_hosts: list[str] = Field(default_factory=list)
    bearer_token: str = ""
    allow_no_auth: bool = False
    log_level: LogLevel = "info"
    host: str = "0.0.0.0"  # nosec B104
    port: int = Field(default=8000, ge=1, le=65535)

    def effective_write_roots(self) -> list[Path]:
        """Return deduplicated read/write roots, always including workspace_root."""
        roots: list[Path] = []
        seen: set[str] = set()
        for candidate in [self.workspace_root, *self.allowed_roots]:
            key = str(candidate)
            if key not in seen:
                seen.add(key)
                roots.append(candidate)
        return roots

    def effective_read_roots(self) -> list[Path]:
        """Return deduplicated readable roots (all write roots plus read-only roots)."""
        roots: list[Path] = []
        seen: set[str] = set()
        for candidate in [*self.effective_write_roots(), *self.allowed_read_roots]:
            key = str(candidate)
            if key not in seen:
                seen.add(key)
                roots.append(candidate)
        return roots

    def parsed_extra_imports(self) -> tuple[str, ...]:
        """Parse comma-separated extra allowed Python modules."""
        return tuple(m.strip() for m in self.allow_imports.split(",") if m.strip())

    def parsed_disabled_tool_groups(self) -> tuple[str, ...]:
        """Parse comma-separated upstream tool groups to disable."""
        return tuple(g.strip() for g in self.disable_tool_groups.split(",") if g.strip())


def _split_csv(raw_value: str) -> list[str]:
    return [item.strip() for item in raw_value.split(",") if item.strip()]


def load_config(options_file: Path | None = None) -> AppConfig:
    """Load AppConfig from /data/options.json (when present) plus environment overrides."""
    opt_path = options_file or Path(os.environ.get("CAD_MCP_OPTIONS_FILE", "/data/options.json"))
    raw: dict[str, Any] = {}
    if opt_path.exists():
        raw = json.loads(opt_path.read_text(encoding="utf-8"))

    # Normalize optional HA nullable strings
    for str_key in ("library_path", "allow_imports", "disable_tool_groups", "bearer_token"):
        if raw.get(str_key) is None and str_key in raw:
            raw[str_key] = ""

    # Environment variable overrides take precedence for testing and container run.sh
    if env_ws := os.environ.get("CAD_MCP_WORKSPACE_ROOT"):
        raw["workspace_root"] = env_ws
    if env_roots := os.environ.get("CAD_MCP_ALLOWED_ROOTS"):
        raw["allowed_roots"] = _split_csv(env_roots)
    if env_read_roots := os.environ.get("CAD_MCP_ALLOWED_READ_ROOTS"):
        raw["allowed_read_roots"] = _split_csv(env_read_roots)
    if env_lib := os.environ.get("CAD_MCP_LIBRARY_PATH"):
        raw["library_path"] = env_lib
    if env_ro := os.environ.get("CAD_MCP_READ_ONLY"):
        raw["read_only"] = env_ro.strip().lower() in {"1", "true", "yes", "on"}
    if env_imp := os.environ.get("CAD_MCP_ALLOW_IMPORTS"):
        raw["allow_imports"] = env_imp
    if env_dis := os.environ.get("CAD_MCP_DISABLE_TOOL_GROUPS"):
        raw["disable_tool_groups"] = env_dis
    if env_hosts := os.environ.get("CAD_MCP_ALLOWED_HOSTS"):
        raw["allowed_hosts"] = _split_csv(env_hosts)
    if env_token := os.environ.get("CAD_MCP_BEARER_TOKEN"):
        raw["bearer_token"] = env_token
    if env_no_auth := os.environ.get("CAD_MCP_ALLOW_NO_AUTH"):
        raw["allow_no_auth"] = env_no_auth.strip().lower() in {"1", "true", "yes", "on"}
    if env_log := os.environ.get("CAD_MCP_LOG_LEVEL"):
        raw["log_level"] = env_log.strip().lower()
    if env_host := os.environ.get("CAD_MCP_HOST"):
        raw["host"] = env_host
    if env_port := os.environ.get("CAD_MCP_PORT"):
        raw["port"] = int(env_port)
    if env_timeout := os.environ.get("CAD_MCP_EXEC_TIMEOUT_SECONDS"):
        raw["exec_timeout_seconds"] = int(env_timeout)
    if env_mem := os.environ.get("CAD_MCP_MEMORY_LIMIT_MB"):
        raw["memory_limit_mb"] = int(env_mem)
    if env_cpu := os.environ.get("CAD_MCP_CPU_LIMIT_SECONDS"):
        raw["cpu_limit_seconds"] = int(env_cpu)
    if env_sessions := os.environ.get("CAD_MCP_MAX_SESSIONS"):
        raw["max_sessions"] = int(env_sessions)
    if env_idle := os.environ.get("CAD_MCP_SESSION_IDLE_TIMEOUT_SECONDS"):
        raw["session_idle_timeout_seconds"] = int(env_idle)

    return AppConfig.model_validate(raw)
