"""Home Assistant user discovery and Hermes profile probing.

Mirrors the exact naming and role-mapping rules of apps/hermes-agent/ha-user-sync.sh
and apps/hermes-agent/ingress-users.py so HA, Hermes, and Open WebUI stay consistent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

_STATES_URL = "http://supervisor/core/api/states"
_WS_URL = "http://supervisor/core/websocket"


@dataclass
class SyncedUser:
    """A Home Assistant user mapped to a Hermes profile and Open WebUI identity."""

    ha_user_id: str
    profile: str
    display_name: str
    email: str
    is_admin: bool
    is_active: bool
    hermes_url: str
    upstream_model_id: str | None = None

    @property
    def prefix_id(self) -> str:
        """Stable unique Open WebUI OpenAI connection prefix for this Hermes profile."""
        return f"hermes-{self.profile.lower()}"

    @property
    def qualified_model_id(self) -> str | None:
        """Qualified Open WebUI model identifier (`<prefix_id>.<upstream_model_id>`)."""
        if not self.upstream_model_id:
            return None
        return f"{self.prefix_id}.{self.upstream_model_id}"


def _safe_relative_api_path(raw: Any, default_path: str) -> str:
    """Allow only relative `/...` paths from optional /share manifests (blocks SSRF/key exfiltration)."""
    candidate = str(raw or "").strip()
    if (
        not candidate
        or not candidate.startswith("/")
        or candidate.startswith("//")
        or "://" in candidate
        or ".." in candidate
        or any(ch.isspace() for ch in candidate)
    ):
        return default_path
    return candidate


def sanitize_profile_name(name: str) -> str:
    """Mirror apps/hermes-agent/profile-init.sh sanitize_profile_name and ingress-users.py."""
    base = name.rsplit("/", 1)[-1]
    if base.startswith("."):
        base = base[1:]
    return re.sub(r"[^0-9A-Za-z_]+", "_", base).rstrip("_")


def load_optional_manifest(manifest_path: str) -> dict[str, dict[str, Any]]:
    """Read an optional non-secret Hermes profiles manifest indexed by sanitized profile name.

    Manifest entries only enrich metadata (display_name, api_path) for verified Home Assistant
    users; they never create standalone users or grant active/admin status.
    """
    if not manifest_path:
        return {}
    path = Path(manifest_path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("profiles") if isinstance(data, dict) else data
        if not isinstance(entries, list):
            return {}
        by_profile: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            prof = sanitize_profile_name(str(entry.get("name") or "").strip()).lower()
            if prof:
                by_profile[prof] = entry
        return by_profile
    except Exception as exc:
        log.warning("Ignoring unreadable Hermes profiles manifest %s: %s", path, exc)
        return {}


async def fetch_ha_states_and_users(
    supervisor_token: str,
    *,
    states_url: str = _STATES_URL,
    ws_url: str = _WS_URL,
    timeout_seconds: float = 15.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch HA entity states (person.*) and auth user list via Supervisor proxy."""
    if not supervisor_token:
        raise RuntimeError("SUPERVISOR_TOKEN is not set")

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    headers = {"Authorization": f"Bearer {supervisor_token}"}
    async with asyncio.timeout(timeout_seconds):
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(states_url, headers=headers) as resp:
                resp.raise_for_status()
                states = await resp.json()
                if not isinstance(states, list):
                    raise RuntimeError("Unexpected HA /api/states payload (expected list)")

            async with session.ws_connect(ws_url) as ws:
                hello = await ws.receive_json()
                if hello.get("type") != "auth_required":
                    raise RuntimeError(f"Unexpected HA websocket greeting: {hello.get('type')}")
                await ws.send_json({"type": "auth", "access_token": supervisor_token})
                auth_reply = await ws.receive_json()
                if auth_reply.get("type") != "auth_ok":
                    raise RuntimeError("Home Assistant rejected Supervisor token on websocket")
                await ws.send_json({"id": 1, "type": "config/auth/list"})
                reply = await ws.receive_json()
                if not reply.get("success") or not isinstance(reply.get("result"), list):
                    raise RuntimeError(f"config/auth/list failed: {reply.get('error')}")
                users = reply["result"]

    return states, users


def build_synced_users(
    states: list[dict[str, Any]],
    ha_users: list[dict[str, Any]],
    *,
    email_domain: str,
    hermes_base_url: str,
    admin_email_override: str = "",
    primary_admin_ha_id: str = "",
    manifest_profiles: dict[str, dict[str, Any]] | None = None,
) -> list[SyncedUser]:
    """Build deterministic SyncedUser list with HA as the sole identity/role authority."""
    person_by_uid: dict[str, tuple[str, str]] = {}
    for state in states:
        entity_id = str(state.get("entity_id") or "")
        if not entity_id.startswith("person."):
            continue
        attrs = state.get("attributes") or {}
        uid = attrs.get("user_id")
        if not uid:
            continue
        slug = entity_id.split(".", 1)[1]
        friendly = str(attrs.get("friendly_name") or slug).strip()
        person_by_uid[str(uid)] = (slug, friendly)

    base_url = hermes_base_url.rstrip("/")
    domain = email_domain.strip().lower()
    manifest = manifest_profiles or {}
    seen_profiles: set[str] = set()
    synced: list[SyncedUser] = []

    for user in ha_users:
        if user.get("system_generated"):
            continue
        uid = str(user.get("id") or "").strip()
        if not uid:
            continue

        # Mirror ha-user-sync.sh: only sync human occupants linked to a person.* entity
        # (skips service/tablet accounts like wall panels that Hermes does not provision).
        if uid not in person_by_uid:
            continue
        person_slug, person_friendly = person_by_uid[uid]
        profile = sanitize_profile_name(person_slug)
        if not profile:
            continue
        profile_key = profile.lower()
        if profile_key in seen_profiles:
            continue
        seen_profiles.add(profile_key)

        enrichment = manifest.get(profile_key, {})
        is_admin = "system-admin" in (user.get("group_ids") or [])
        is_active = bool(user.get("is_active", True))
        display_name = (
            person_friendly
            or str(user.get("name") or "").strip()
            or str(enrichment.get("display_name") or "").strip()
            or profile
        )
        api_path = _safe_relative_api_path(
            enrichment.get("api_path"),
            f"/profile/{profile}/v1",
        )
        hermes_url = f"{base_url}{api_path}"
        email = f"{profile_key}@{domain}"
        synced.append(
            SyncedUser(
                ha_user_id=uid,
                profile=profile,
                display_name=display_name,
                email=email,
                is_admin=is_admin,
                is_active=is_active,
                hermes_url=hermes_url.rstrip("/"),
            )
        )

    # Sort deterministically: active admins first, then remaining users alphabetically by profile
    synced.sort(key=lambda u: (not u.is_active, not u.is_admin, u.profile.lower()))

    # Bind optional admin_email_override to a pinned HA admin user_id (or first active admin once)
    override = admin_email_override.strip().lower()
    if override:
        target_admin: SyncedUser | None = None
        if primary_admin_ha_id:
            target_admin = next(
                (u for u in synced if u.ha_user_id == primary_admin_ha_id and u.is_active and u.is_admin),
                None,
            )
        else:
            target_admin = next((u for u in synced if u.is_active and u.is_admin), None)
        if target_admin is not None:
            target_admin.email = override

    return synced


async def probe_hermes_models(
    users: list[SyncedUser],
    *,
    hermes_api_key: str,
    timeout_seconds: int = 10,
) -> None:
    """Probe each active user's Hermes /v1/models endpoint to discover its advertised model ID."""
    if not hermes_api_key:
        log.warning("hermes_api_key is empty; skipping Hermes model probes")
        return

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    headers = {"Authorization": f"Bearer {hermes_api_key}"}

    async with aiohttp.ClientSession(timeout=timeout) as session:
        for user in users:
            if not user.is_active:
                user.upstream_model_id = None
                continue
            models_url = f"{user.hermes_url.rstrip('/')}/models"
            try:
                async with session.get(models_url, headers=headers) as resp:
                    if resp.status != 200:
                        log.warning(
                            "Hermes profile '%s' probe returned HTTP %s at %s",
                            user.profile,
                            resp.status,
                            models_url,
                        )
                        user.upstream_model_id = None
                        continue
                    payload = await resp.json()
                    items = payload.get("data") if isinstance(payload, dict) else None
                    first = items[0] if isinstance(items, list) and items else None
                    if isinstance(first, dict) and first.get("id"):
                        user.upstream_model_id = str(first["id"]).strip()
                    else:
                        log.warning("Hermes profile '%s' returned empty /models list", user.profile)
                        user.upstream_model_id = None
            except Exception as exc:
                log.warning("Hermes profile '%s' probe failed (%s): %s", user.profile, models_url, exc)
                user.upstream_model_id = None
