"""Unit tests for CAD Headless MCP configuration loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from cad_mcp_app.config import AppConfig, load_config


def test_default_config_values(tmp_path: Path, monkeypatch) -> None:
    for var in (
        "CAD_MCP_WORKSPACE_ROOT",
        "CAD_MCP_ALLOWED_ROOTS",
        "CAD_MCP_ALLOWED_READ_ROOTS",
        "CAD_MCP_BEARER_TOKEN",
        "CAD_MCP_READ_ONLY",
        "CAD_MCP_CPU_LIMIT_SECONDS",
        "CAD_MCP_LOG_LEVEL",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg = load_config(options_file=tmp_path / "missing.json")
    assert cfg.workspace_root == Path("/share/cad")
    assert cfg.effective_write_roots() == [Path("/share/cad")]
    assert cfg.effective_read_roots() == [Path("/share/cad"), Path("/share/kicad")]
    assert cfg.read_only is False
    assert cfg.disable_tool_groups == "drawing"
    assert cfg.parsed_disabled_tool_groups() == ("drawing",)
    assert cfg.max_sessions == 2
    assert cfg.memory_limit_mb == 2048
    assert cfg.cpu_limit_seconds == 0
    assert cfg.allow_no_auth is False


def test_options_json_and_env_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CAD_MCP_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("CAD_MCP_ALLOWED_ROOTS", raising=False)
    monkeypatch.delenv("CAD_MCP_ALLOWED_READ_ROOTS", raising=False)

    opts = tmp_path / "options.json"
    opts.write_text(
        json.dumps(
            {
                "workspace_root": "/share/cad",
                "allowed_roots": ["/share/cad", "/share/projects"],
                "allowed_read_roots": ["/share/kicad"],
                "path_aliases": [{"from": "/config/projects", "to": "/share/projects"}],
                "library_path": None,
                "allow_imports": "scipy, sympy",
                "read_only": False,
                "max_sessions": 3,
                "bearer_token": "file-token",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("CAD_MCP_READ_ONLY", "true")
    monkeypatch.setenv("CAD_MCP_BEARER_TOKEN", "env-token")
    monkeypatch.setenv("CAD_MCP_PORT", "8123")

    cfg = load_config(options_file=opts)
    assert cfg.read_only is True
    assert cfg.bearer_token == "env-token"
    assert cfg.port == 8123
    assert cfg.library_path == ""
    assert cfg.parsed_extra_imports() == ("scipy", "sympy")
    assert len(cfg.path_aliases) == 1
    assert cfg.path_aliases[0].from_prefix == "/config/projects"
    assert cfg.path_aliases[0].to_prefix == "/share/projects"
    assert cfg.effective_write_roots() == [Path("/share/cad"), Path("/share/projects")]
    assert cfg.effective_read_roots() == [
        Path("/share/cad"),
        Path("/share/projects"),
        Path("/share/kicad"),
    ]


def test_effective_roots_deduplication_and_log_level_validation() -> None:
    cfg = AppConfig(
        workspace_root=Path("/share/cad"),
        allowed_roots=[Path("/share/cad"), Path("/share/cad")],
        allowed_read_roots=[Path("/share/cad"), Path("/share/kicad"), Path("/share/kicad")],
    )
    assert cfg.effective_write_roots() == [Path("/share/cad")]
    assert cfg.effective_read_roots() == [Path("/share/cad"), Path("/share/kicad")]

    with pytest.raises(ValidationError):
        AppConfig(log_level="verbose")  # type: ignore[arg-type]
