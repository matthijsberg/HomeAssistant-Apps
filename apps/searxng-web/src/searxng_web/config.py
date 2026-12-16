"""Configuration loading and SearXNG settings.yml rendering from HA App options."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SUPPORTED_ENGINES: tuple[str, ...] = (
    "google",
    "duckduckgo",
    "bing",
    "brave",
    "startpage",
    "qwant",
    "wikipedia",
)

DEFAULT_OPTIONS_PATH = Path("/data/options.json")
DEFAULT_SECRET_PATH = Path("/data/secret_key")
DEFAULT_SETTINGS_PATH = Path("/etc/searxng/settings.yml")


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        if isinstance(value, bool):
            return default
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(parsed, high))


@dataclass(frozen=True)
class GatewayConfig:
    """Validated runtime configuration for SearXNG Web Gateway."""

    primary_engine: str = "google"
    auto_fallback_enabled: bool = True
    fallback_engines: tuple[str, ...] = ("duckduckgo", "bing")
    enabled_engines: tuple[str, ...] = ("google", "duckduckgo", "bing", "wikipedia")
    default_language: str = "nl-NL"
    safe_search: int = 0
    search_timeout_seconds: int = 15
    extract_timeout_seconds: int = 20
    extract_max_bytes: int = 10_485_760
    log_level: str = "info"
    searxng_base_url: str = "http://127.0.0.1:8888"
    extra_engines_raw: dict[str, bool] = field(default_factory=dict)

    def resolve_primary_engines_param(self) -> str:
        """Comma-separated SearXNG ``engines`` parameter for the primary search attempt."""
        if self.primary_engine == "all_enabled":
            return ",".join(self.enabled_engines) if self.enabled_engines else "google"
        if self.primary_engine in self.enabled_engines:
            return self.primary_engine
        return self.enabled_engines[0] if self.enabled_engines else "google"

    def resolve_fallback_chain(self) -> list[str]:
        """Ordered fallback engines to try if the primary attempt yields no results."""
        if not self.auto_fallback_enabled or self.primary_engine == "all_enabled":
            return []
        primary = self.resolve_primary_engines_param()
        enabled_set = set(self.enabled_engines)
        chain: list[str] = []
        for eng in self.fallback_engines:
            if eng in enabled_set and eng != primary and eng not in chain:
                chain.append(eng)
        return chain


def load_gateway_config(
    options_path: Path | str | None = None,
    raw_options: dict[str, Any] | None = None,
) -> GatewayConfig:
    """Load and validate GatewayConfig from HA ``/data/options.json`` or a raw dict."""
    if raw_options is not None:
        opts = dict(raw_options)
    else:
        path = Path(options_path) if options_path is not None else Path(
            os.environ.get("GATEWAY_OPTIONS_PATH", str(DEFAULT_OPTIONS_PATH))
        )
        if path.is_file():
            opts = json.loads(path.read_text(encoding="utf-8"))
        else:
            opts = {}

    flags: dict[str, bool] = {
        "google": bool(opts.get("enable_google", True)),
        "duckduckgo": bool(opts.get("enable_duckduckgo", True)),
        "bing": bool(opts.get("enable_bing", True)),
        "brave": bool(opts.get("enable_brave", False)),
        "startpage": bool(opts.get("enable_startpage", False)),
        "qwant": bool(opts.get("enable_qwant", False)),
        "wikipedia": bool(opts.get("enable_wikipedia", True)),
    }

    primary = str(opts.get("primary_engine", "google") or "google").strip().lower()
    if primary != "all_enabled" and primary not in SUPPORTED_ENGINES:
        primary = "google"

    # Guarantee the chosen primary engine is enabled in SearXNG if it's a single engine
    if primary != "all_enabled":
        flags[primary] = True

    enabled = tuple(eng for eng in SUPPORTED_ENGINES if flags.get(eng, False))
    if not enabled:
        enabled = ("google", "duckduckgo")
        flags["google"] = True
        flags["duckduckgo"] = True

    raw_fb = str(opts.get("fallback_engines", "duckduckgo,bing") or "").strip()
    fallback_list: list[str] = []
    for part in raw_fb.split(","):
        eng = part.strip().lower()
        if eng in SUPPORTED_ENGINES and eng not in fallback_list:
            fallback_list.append(eng)

    lang = str(opts.get("default_language", "nl-NL") or "nl-NL").strip()
    safe_search = _clamp_int(opts.get("safe_search", 0), 0, 0, 2)
    search_timeout = _clamp_int(opts.get("search_timeout_seconds", 15), 15, 5, 60)
    extract_timeout = _clamp_int(opts.get("extract_timeout_seconds", 20), 20, 5, 60)
    extract_max_bytes = _clamp_int(opts.get("extract_max_bytes", 10_485_760), 10_485_760, 524_288, 20_971_520)
    log_level = str(opts.get("log_level", "info") or "info").strip().lower()
    if log_level not in {"debug", "info", "warning", "error"}:
        log_level = "info"

    searxng_url = os.environ.get("SEARXNG_INTERNAL_URL", "http://127.0.0.1:8888").rstrip("/")

    return GatewayConfig(
        primary_engine=primary,
        auto_fallback_enabled=bool(opts.get("auto_fallback_enabled", True)),
        fallback_engines=tuple(fallback_list),
        enabled_engines=enabled,
        default_language=lang,
        safe_search=safe_search,
        search_timeout_seconds=search_timeout,
        extract_timeout_seconds=extract_timeout,
        extract_max_bytes=extract_max_bytes,
        log_level=log_level,
        searxng_base_url=searxng_url,
        extra_engines_raw=flags,
    )


def ensure_secret_key(secret_path: Path = DEFAULT_SECRET_PATH) -> str:
    """Load or generate a persistent 64-hex SearXNG secret key with 0600 permissions."""
    if secret_path.is_file():
        existing = secret_path.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            os.chmod(secret_path, 0o600)
            return existing
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    secret_path.write_text(generated + "\n", encoding="utf-8")
    os.chmod(secret_path, 0o600)
    return generated


def build_searxng_settings(config: GatewayConfig, secret_key: str) -> dict[str, Any]:
    """Build SearXNG ``settings.yml`` dict enabling configured engines + JSON API."""
    engines_cfg = [
        {"name": eng, "disabled": eng not in config.enabled_engines}
        for eng in SUPPORTED_ENGINES
    ]
    return {
        "use_default_settings": True,
        "general": {
            "debug": config.log_level == "debug",
            "instance_name": "SearXNG Web Gateway",
            "contact_url": "https://github.com/matthijsberg/HomeAssistant-Apps",
            "enable_metrics": False,
        },
        "search": {
            "safe_search": config.safe_search,
            "autocomplete": "",
            "default_lang": config.default_language,
            "formats": ["html", "json"],
            "ban_time_on_fail": 5,
            "max_ban_time_on_fail": 60,
        },
        "server": {
            "port": 8888,
            "bind_address": "127.0.0.1",
            "secret_key": secret_key,
            "limiter": False,
            "image_proxy": False,
            "method": "GET",
        },
        "outgoing": {
            "request_timeout": float(min(config.search_timeout_seconds, 12)),
            "max_request_timeout": float(config.search_timeout_seconds),
            "pool_connections": 64,
            "pool_maxsize": 16,
            "enable_http2": True,
        },
        "engines": engines_cfg,
    }


def render_settings_file(
    options_path: Path = DEFAULT_OPTIONS_PATH,
    secret_path: Path = DEFAULT_SECRET_PATH,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    runtime_config_path: Path | None = None,
) -> GatewayConfig:
    """Generate ``settings.yml`` (and optional runtime config snapshot for unprivileged gateway)."""
    config = load_gateway_config(options_path=options_path)
    secret_key = ensure_secret_key(secret_path=secret_path)
    settings_dict = build_searxng_settings(config, secret_key)

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        yaml.safe_dump(settings_dict, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    os.chmod(settings_path, 0o600)

    if runtime_config_path is not None:
        raw_opts = (
            json.loads(options_path.read_text(encoding="utf-8"))
            if options_path.is_file()
            else {}
        )
        runtime_config_path.parent.mkdir(parents=True, exist_ok=True)
        runtime_config_path.write_text(json.dumps(raw_opts, indent=2), encoding="utf-8")
        os.chmod(runtime_config_path, 0o640)

    return config


if __name__ == "__main__":
    import sys

    runtime_out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    cfg = render_settings_file(runtime_config_path=runtime_out)
    print(
        f"[searxng-web] Rendered settings.yml: primary={cfg.primary_engine} "
        f"enabled={list(cfg.enabled_engines)} fallback={cfg.resolve_fallback_chain()}"
    )
