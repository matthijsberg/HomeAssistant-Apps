"""Tests for AddonConfig loading and validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from open_webui_addon.config import load_config


def test_load_config_defaults_and_redacted_repr(tmp_path: Path) -> None:
    opts = tmp_path / "options.json"
    opts.write_text(
        json.dumps(
            {
                "hermes_base_url": "http://local-hermes-agent:8080/",
                "hermes_api_key": "super-secret-key",
                "admin_password": "top-secret-password",
                "default_user_password": "initial-user-secret",
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(opts)
    assert cfg.hermes_base_url == "http://local-hermes-agent:8080"
    assert cfg.hermes_api_key == "super-secret-key"
    assert cfg.auto_sync_ha_users is True
    assert cfg.sync_interval_seconds == 300
    assert cfg.email_domain == "home.local"
    assert cfg.ssl is True
    assert cfg.enable_ollama_api is False

    rendered = repr(cfg)
    assert "super-secret-key" not in rendered
    assert "top-secret-password" not in rendered
    assert "initial-user-secret" not in rendered


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"hermes_base_url": "ftp://local-hermes-agent:8080"},
        {"sync_interval_seconds": 10},
        {"sync_interval_seconds": 9999},
        {"email_domain": "not a domain"},
        {"email_domain": "singlelabel"},
        {"admin_email": "not-an-email"},
        {"certfile": "../etc/passwd"},
        {"keyfile": "/etc/shadow"},
        {"log_level": "verbose"},
    ],
)
def test_load_config_rejects_invalid_values(tmp_path: Path, bad_payload: dict) -> None:
    opts = tmp_path / "options.json"
    opts.write_text(json.dumps(bad_payload), encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(opts)
