"""Typed configuration loader for the Open WebUI Home Assistant App."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_VALID_LOG_LEVELS = frozenset({"debug", "info", "warning", "error"})
_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_SAFE_CERT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass(frozen=True)
class AddonConfig:
    """Validated runtime options loaded from /data/options.json."""

    hermes_base_url: str = "http://local-hermes-agent:8080"
    hermes_api_key: str = ""
    auto_sync_ha_users: bool = True
    sync_interval_seconds: int = 300
    email_domain: str = "home.local"
    admin_email: str = ""
    admin_password: str = ""
    default_user_password: str = ""
    ssl: bool = True
    certfile: str = "fullchain.pem"
    keyfile: str = "privkey.pem"
    enable_ollama_api: bool = False
    hermes_profiles_manifest: str = "/share/hermes/profiles.json"
    log_level: str = "info"

    def __repr__(self) -> str:
        return (
            "AddonConfig("
            f"hermes_base_url={self.hermes_base_url!r}, "
            f"hermes_api_key={'***' if self.hermes_api_key else ''!r}, "
            f"auto_sync_ha_users={self.auto_sync_ha_users!r}, "
            f"sync_interval_seconds={self.sync_interval_seconds!r}, "
            f"email_domain={self.email_domain!r}, "
            f"admin_email={self.admin_email!r}, "
            f"admin_password={'***' if self.admin_password else ''!r}, "
            f"default_user_password={'***' if self.default_user_password else ''!r}, "
            f"ssl={self.ssl!r}, certfile={self.certfile!r}, keyfile={self.keyfile!r}, "
            f"enable_ollama_api={self.enable_ollama_api!r}, "
            f"log_level={self.log_level!r})"
        )


def _validate_cert_filename(name: str, field_name: str) -> str:
    cleaned = name.strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or not _SAFE_CERT_NAME_RE.match(cleaned)
    ):
        raise ValueError(f"Invalid {field_name}: {name!r} (must be a plain filename inside /ssl)")
    return cleaned


def load_config(path: str | Path) -> AddonConfig:
    """Read and validate /data/options.json."""
    options_path = Path(path)
    if not options_path.exists():
        raise FileNotFoundError(f"Options file not found: {options_path}")

    raw: dict[str, Any] = json.loads(options_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Options JSON root must be an object")

    hermes_base_url = str(raw.get("hermes_base_url") or "http://local-hermes-agent:8080").strip().rstrip("/")
    if not (hermes_base_url.startswith("http://") or hermes_base_url.startswith("https://")):
        raise ValueError(f"hermes_base_url must start with http:// or https://, got {hermes_base_url!r}")

    sync_interval = int(raw.get("sync_interval_seconds", 300))
    if sync_interval < 30 or sync_interval > 3600:
        raise ValueError(f"sync_interval_seconds must be between 30 and 3600, got {sync_interval}")

    email_domain = str(raw.get("email_domain") or "home.local").strip().lower()
    if not _DOMAIN_RE.match(email_domain):
        raise ValueError(f"Invalid email_domain: {email_domain!r}")

    admin_email = str(raw.get("admin_email") or "").strip().lower()
    if admin_email and ("@" not in admin_email or " " in admin_email):
        raise ValueError(f"Invalid admin_email: {admin_email!r}")

    ssl_enabled = bool(raw.get("ssl", True))
    certfile = _validate_cert_filename(str(raw.get("certfile") or "fullchain.pem"), "certfile")
    keyfile = _validate_cert_filename(str(raw.get("keyfile") or "privkey.pem"), "keyfile")

    log_level = str(raw.get("log_level") or "info").strip().lower()
    if log_level not in _VALID_LOG_LEVELS:
        raise ValueError(f"Invalid log_level: {log_level!r}")

    return AddonConfig(
        hermes_base_url=hermes_base_url,
        hermes_api_key=str(raw.get("hermes_api_key") or "").strip(),
        auto_sync_ha_users=bool(raw.get("auto_sync_ha_users", True)),
        sync_interval_seconds=sync_interval,
        email_domain=email_domain,
        admin_email=admin_email,
        admin_password=str(raw.get("admin_password") or ""),
        default_user_password=str(raw.get("default_user_password") or ""),
        ssl=ssl_enabled,
        certfile=certfile,
        keyfile=keyfile,
        enable_ollama_api=bool(raw.get("enable_ollama_api", False)),
        hermes_profiles_manifest=str(raw.get("hermes_profiles_manifest") or "").strip(),
        log_level=log_level,
    )
