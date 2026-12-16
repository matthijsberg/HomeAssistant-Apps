"""Tests for configuration loading and SearXNG settings.yml generation."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import yaml

from searxng_web.config import (
    build_searxng_settings,
    ensure_secret_key,
    load_gateway_config,
    render_settings_file,
)


def test_default_config_uses_google_primary_and_fallbacks():
    cfg = load_gateway_config(raw_options={})
    assert cfg.primary_engine == "google"
    assert cfg.resolve_primary_engines_param() == "google"
    assert cfg.resolve_fallback_chain() == ["duckduckgo", "bing"]
    assert "google" in cfg.enabled_engines


def test_switching_primary_engine_auto_enables_it():
    cfg = load_gateway_config(
        raw_options={
            "primary_engine": "brave",
            "enable_brave": False,
            "enable_google": True,
            "enable_duckduckgo": True,
            "fallback_engines": "duckduckgo,google",
        }
    )
    assert cfg.primary_engine == "brave"
    assert "brave" in cfg.enabled_engines
    assert cfg.resolve_primary_engines_param() == "brave"
    assert cfg.resolve_fallback_chain() == ["duckduckgo", "google"]


def test_all_enabled_combines_engines_and_skips_fallback_chain():
    cfg = load_gateway_config(
        raw_options={
            "primary_engine": "all_enabled",
            "enable_google": True,
            "enable_duckduckgo": True,
            "enable_bing": False,
            "enable_brave": False,
            "enable_wikipedia": False,
        }
    )
    assert cfg.resolve_primary_engines_param() == "google,duckduckgo"
    assert cfg.resolve_fallback_chain() == []


def test_fallback_disabled_returns_empty_chain():
    cfg = load_gateway_config(
        raw_options={
            "primary_engine": "google",
            "auto_fallback_enabled": False,
            "fallback_engines": "duckduckgo,bing",
        }
    )
    assert cfg.resolve_fallback_chain() == []


def test_secret_key_persisted_with_0600_mode(tmp_path: Path):
    secret_file = tmp_path / "secret_key"
    first = ensure_secret_key(secret_file)
    assert len(first) == 64
    mode = stat.S_IMODE(secret_file.stat().st_mode)
    assert mode == 0o600
    assert ensure_secret_key(secret_file) == first


def test_render_settings_file_writes_valid_searxng_yaml(tmp_path: Path):
    opts_path = tmp_path / "options.json"
    opts_path.write_text(
        json.dumps(
            {
                "primary_engine": "google",
                "enable_google": True,
                "enable_duckduckgo": True,
                "enable_bing": False,
                "enable_brave": True,
                "default_language": "nl-NL",
            }
        ),
        encoding="utf-8",
    )
    secret_path = tmp_path / "secret_key"
    settings_path = tmp_path / "settings.yml"
    runtime_path = tmp_path / "runtime.json"

    cfg = render_settings_file(
        options_path=opts_path,
        secret_path=secret_path,
        settings_path=settings_path,
        runtime_config_path=runtime_path,
    )
    assert cfg.primary_engine == "google"
    parsed = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert parsed["use_default_settings"] is True
    assert "json" in parsed["search"]["formats"]
    assert parsed["server"]["bind_address"] == "127.0.0.1"
    assert parsed["server"]["port"] == 8888
    assert parsed["server"]["limiter"] is False
    by_name = {e["name"]: e["disabled"] for e in parsed["engines"]}
    assert by_name["google"] is False
    assert by_name["duckduckgo"] is False
    assert by_name["bing"] is True
    assert by_name["brave"] is False
    assert runtime_path.is_file()
