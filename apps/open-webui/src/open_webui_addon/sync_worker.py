"""Idempotent HA -> Hermes -> Open WebUI reconciliation worker."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from open_webui_addon.config import AddonConfig, load_config
from open_webui_addon.ha_users import (
    SyncedUser,
    build_synced_users,
    fetch_ha_states_and_users,
    load_optional_manifest,
    probe_hermes_models,
)
from open_webui_addon.openwebui_client import OpenWebUIClient

log = logging.getLogger("open_webui_addon.sync")

SERVICE_ADMIN_NAME = "Hermes Sync Service"
SERVICE_ADMIN_LOCAL_PART = "hermes-sync-service"


def service_admin_email(email_domain: str) -> str:
    """Dedicated internal Open WebUI service-admin email, separate from all human HA accounts."""
    return f"{SERVICE_ADMIN_LOCAL_PART}@{email_domain.strip().lower()}"


class OpenWebUIAdminClient(Protocol):
    """Protocol satisfied by OpenWebUIClient and test doubles."""

    def resolve_primary_admin_password(self, configured_password: str) -> str: ...
    async def ensure_service_admin_auth(
        self, *, service_name: str, service_email: str
    ) -> str: ...
    async def list_users(self) -> list[dict[str, Any]]: ...
    async def add_user(
        self, *, name: str, email: str, password: str, role: str
    ) -> dict[str, Any]: ...
    async def update_user(
        self,
        user_id: str,
        *,
        name: str,
        email: str,
        role: str,
        profile_image_url: str = "/user.png",
    ) -> dict[str, Any]: ...
    async def get_openai_config(self) -> dict[str, Any]: ...
    async def update_openai_config(
        self,
        *,
        enable_openai_api: bool,
        api_base_urls: list[str],
        api_keys: list[str],
        api_configs: dict[str, Any],
    ) -> dict[str, Any]: ...
    async def list_groups(self) -> list[dict[str, Any]]: ...
    async def create_group(
        self, *, name: str, description: str, default_models: list[str]
    ) -> dict[str, Any]: ...
    async def update_group(
        self, group_id: str, *, name: str, description: str, default_models: list[str]
    ) -> dict[str, Any]: ...
    async def get_group_users(self, group_id: str) -> list[dict[str, Any]]: ...
    async def add_group_users(self, group_id: str, user_ids: list[str]) -> dict[str, Any]: ...
    async def remove_group_users(self, group_id: str, user_ids: list[str]) -> dict[str, Any]: ...
    async def update_model_access(
        self, *, model_id: str, name: str, group_id: str
    ) -> dict[str, Any]: ...


@dataclass
class SyncSummary:
    """Outcome counters for a single reconciliation pass."""

    users_created: int = 0
    users_updated: int = 0
    users_deactivated: int = 0
    identity_conflicts: int = 0
    openai_config_updated: bool = False
    groups_synced: int = 0
    models_scoped: int = 0
    skipped_reason: str = ""


def load_sync_state(path: Path | None) -> dict[str, Any]:
    """Load persisted HA-to-OpenWebUI identity mapping."""
    default: dict[str, Any] = {
        "service_admin_ow_id": "",
        "primary_admin_ha_id": "",
        "users": {},
    }
    if path is None or not path.is_file():
        return default
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            users = raw.get("users")
            return {
                "service_admin_ow_id": str(raw.get("service_admin_ow_id") or ""),
                "primary_admin_ha_id": str(raw.get("primary_admin_ha_id") or ""),
                "users": dict(users) if isinstance(users, dict) else {},
            }
    except Exception as exc:
        log.warning("Could not read sync state file %s (%s); starting fresh map", path, exc)
    return default


def save_sync_state(path: Path | None, state: dict[str, Any]) -> None:
    """Persist HA-to-OpenWebUI identity mapping atomically with 0600 permissions."""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _merge_openai_payload(
    active_users: list[SyncedUser],
    current_openai: dict[str, Any],
    hermes_api_key: str,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Build desired OpenAI connections while preserving healthy entries during partial Hermes outages."""
    cur_urls = list(current_openai.get("OPENAI_API_BASE_URLS") or [])
    cur_keys = list(current_openai.get("OPENAI_API_KEYS") or [])
    cur_cfgs = current_openai.get("OPENAI_API_CONFIGS") or {}
    existing_by_url: dict[str, tuple[str, dict[str, Any]]] = {}
    for idx, url in enumerate(cur_urls):
        key = cur_keys[idx] if idx < len(cur_keys) else hermes_api_key
        raw_cfg = cur_cfgs.get(str(idx))
        cfg: dict[str, Any] = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
        existing_by_url[str(url).rstrip("/")] = (str(key), cfg)

    urls: list[str] = []
    keys: list[str] = []
    configs: dict[str, Any] = {}
    for user in active_users:
        normalized_url = user.hermes_url.rstrip("/")
        if user.upstream_model_id:
            idx_str = str(len(urls))
            urls.append(normalized_url)
            keys.append(hermes_api_key)
            configs[idx_str] = {
                "enable": True,
                "tags": [{"name": "hermes"}],
                "prefix_id": user.prefix_id,
                "model_ids": [user.upstream_model_id],
                "connection_type": "external",
                "auth_type": "bearer",
            }
        elif normalized_url in existing_by_url:
            # Fail-safe: keep previously healthy connection for an active user whose probe timed out
            prev_key, prev_cfg = existing_by_url[normalized_url]
            idx_str = str(len(urls))
            urls.append(normalized_url)
            keys.append(prev_key or hermes_api_key)
            configs[idx_str] = prev_cfg
    return urls, keys, configs


def _openai_config_differs(
    current: dict[str, Any],
    *,
    urls: list[str],
    keys: list[str],
    configs: dict[str, Any],
) -> bool:
    if not current.get("ENABLE_OPENAI_API"):
        return True
    if current.get("OPENAI_API_BASE_URLS") != urls:
        return True
    if current.get("OPENAI_API_KEYS") != keys:
        return True
    cur_cfg = current.get("OPENAI_API_CONFIGS") or {}
    for idx, desired in configs.items():
        actual = cur_cfg.get(idx)
        if not isinstance(actual, dict):
            return True
        for field in ("enable", "model_ids", "connection_type", "auth_type", "prefix_id"):
            if actual.get(field) != desired.get(field):
                return True
    if set(cur_cfg.keys()) != set(configs.keys()):
        return True
    return False


async def reconcile_once(
    config: AddonConfig,
    client: OpenWebUIAdminClient,
    discovered_users: list[SyncedUser],
    *,
    state_path: Path | None = None,
) -> SyncSummary:
    """Reconcile discovered HA/Hermes users, OpenAI connections, groups, and model access."""
    summary = SyncSummary()
    if not discovered_users:
        summary.skipped_reason = "no_discovered_users"
        return summary

    active_users = [u for u in discovered_users if u.is_active]
    if not active_users:
        summary.skipped_reason = "no_active_users"
        return summary

    svc_email = service_admin_email(config.email_domain)

    # Fail closed on duplicate effective emails or collision with reserved service-admin email
    seen_emails: set[str] = set()
    for user in active_users:
        email_lower = user.email.lower()
        if email_lower == svc_email:
            raise ValueError(f"Human HA user collides with reserved service account email: {svc_email}")
        if email_lower in seen_emails:
            raise ValueError(f"Duplicate effective email across active HA users: {email_lower}")
        seen_emails.add(email_lower)

    state = load_sync_state(state_path)
    tracked_users: dict[str, dict[str, str]] = state["users"]
    pinned_admin_ha_id = state["primary_admin_ha_id"]

    # Require an active HA system-admin (never promote an ordinary user)
    active_admins = [u for u in active_users if u.is_admin]
    if not active_admins:
        summary.skipped_reason = "no_active_admin"
        return summary

    if not pinned_admin_ha_id:
        pinned_admin_ha_id = active_admins[0].ha_user_id
        state["primary_admin_ha_id"] = pinned_admin_ha_id

    # Authenticate via dedicated non-human service admin (Open WebUI's protected first user),
    # so EVERY human HA account (including the primary HA admin) can be cleanly demoted or
    # deactivated from Home Assistant without breaking the sync worker's API key.
    await client.ensure_service_admin_auth(
        service_name=SERVICE_ADMIN_NAME,
        service_email=svc_email,
    )

    # 1. Reconcile human HA users using immutable ha_user_id tracking
    existing_users = await client.list_users()
    by_id: dict[str, dict[str, Any]] = {
        str(u["id"]): u for u in existing_users if u.get("id")
    }
    by_email: dict[str, dict[str, Any]] = {
        str(u.get("email") or "").lower(): u for u in existing_users if u.get("email")
    }
    active_ha_ids = {u.ha_user_id for u in active_users}
    active_emails = {u.email.lower() for u in active_users}
    managed_suffix = f"@{config.email_domain.lower()}"

    # Identify and checkpoint the dedicated protected service-admin Open WebUI ID
    service_ow_id = state.get("service_admin_ow_id", "")
    if not service_ow_id or service_ow_id not in by_id:
        if svc_email in by_email:
            service_ow_id = str(by_email[svc_email]["id"])
            state["service_admin_ow_id"] = service_ow_id
    save_sync_state(state_path, state)

    resolved_by_ha_id: dict[str, dict[str, Any]] = {}

    for target in active_users:
        email_key = target.email.lower()
        desired_role = "admin" if target.is_admin else "user"

        # Prefer matching strictly by persisted immutable ha_user_id
        tracked = tracked_users.get(target.ha_user_id)
        existing: dict[str, Any] | None = None
        if tracked and tracked.get("openwebui_user_id") in by_id:
            existing = by_id[tracked["openwebui_user_id"]]
        elif email_key in by_email:
            candidate = by_email[email_key]
            candidate_id = str(candidate["id"])
            owner_ha_id = next(
                (
                    hid
                    for hid, rec in tracked_users.items()
                    if rec.get("openwebui_user_id") == candidate_id
                ),
                None,
            )
            if owner_ha_id is not None and owner_ha_id != target.ha_user_id:
                # Never transfer an existing tracked account (and its chats/credentials)
                # to a different HA user_id based on slug/email reuse.
                log.warning(
                    "IDENTITY CONFLICT for '%s' (profile '%s'): Open WebUI account %s is already "
                    "bound to HA user_id '%s' and will NOT be transferred to HA user_id '%s'. "
                    "Keeping the previous account pending; an admin must rename or delete the old "
                    "Open WebUI account (and remove its stale entry from .ha_user_map.json if needed) "
                    "before this new HA user can be provisioned.",
                    email_key,
                    target.profile,
                    candidate_id,
                    owner_ha_id,
                    target.ha_user_id,
                )
                summary.identity_conflicts += 1
                continue
            existing = candidate

        if existing is None:
            # Primary HA admin receives configured admin_password (or private bootstrap password);
            # additional HA admins always get unique random passwords (never default_user_password).
            if target.is_admin and target.ha_user_id == pinned_admin_ha_id:
                initial_pw = client.resolve_primary_admin_password(config.admin_password)
            elif target.is_admin:
                initial_pw = secrets.token_urlsafe(24)
            else:
                initial_pw = config.default_user_password or secrets.token_urlsafe(24)
            created = await client.add_user(
                name=target.display_name,
                email=email_key,
                password=initial_pw,
                role=desired_role,
            )
            ow_id = str(created["id"])
            by_id[ow_id] = created
            by_email[email_key] = created
            resolved_by_ha_id[target.ha_user_id] = created
            tracked_users[target.ha_user_id] = {"openwebui_user_id": ow_id, "email": email_key}
            save_sync_state(state_path, state)
            summary.users_created += 1
            log.info(
                "Created Open WebUI user '%s' (%s, role=%s)",
                target.display_name,
                email_key,
                desired_role,
            )
        else:
            existing_id = str(existing["id"])
            existing_role = str(existing.get("role") or "")
            existing_name = str(existing.get("name") or "")
            existing_email = str(existing.get("email") or "").lower()
            # Guard tracked-user email rename against colliding with a different Open WebUI account
            occupant = by_email.get(email_key)
            if occupant is not None and str(occupant.get("id") or "") != existing_id:
                occupant_id = str(occupant["id"])
                log.warning(
                    "IDENTITY CONFLICT for '%s' (profile '%s'): tracked HA user_id '%s' "
                    "(Open WebUI account %s) cannot adopt email '%s' because it is already "
                    "occupied by Open WebUI account %s. Keeping existing mappings intact; "
                    "an admin must resolve the email conflict in Open WebUI.",
                    email_key,
                    target.profile,
                    target.ha_user_id,
                    existing_id,
                    email_key,
                    occupant_id,
                )
                # Still enforce HA role demotions (e.g. admin -> user) even while email is conflicted
                if existing_role != desired_role and desired_role != "admin":
                    updated = await client.update_user(
                        existing_id,
                        name=existing_name or target.display_name,
                        email=existing_email,
                        role=desired_role,
                        profile_image_url=str(existing.get("profile_image_url") or "/user.png"),
                    )
                    if isinstance(updated, dict) and updated.get("id"):
                        by_id[existing_id] = updated
                        by_email[existing_email] = updated
                    summary.users_updated += 1
                    log.info(
                        "Applied HA role demotion during email conflict for %s: %s -> %s",
                        existing_email,
                        existing_role,
                        desired_role,
                    )
                summary.identity_conflicts += 1
                continue
            if (
                existing_role != desired_role
                or existing_name != target.display_name
                or existing_email != email_key
            ):
                updated = await client.update_user(
                    existing_id,
                    name=target.display_name,
                    email=email_key,
                    role=desired_role,
                    profile_image_url=str(existing.get("profile_image_url") or "/user.png"),
                )
                if isinstance(updated, dict) and updated.get("id"):
                    existing = updated
                    by_id[existing_id] = updated
                    if existing_email and existing_email != email_key:
                        by_email.pop(existing_email, None)
                    by_email[email_key] = updated
                summary.users_updated += 1
                log.info(
                    "Updated Open WebUI user '%s' (%s: role %s -> %s)",
                    target.display_name,
                    email_key,
                    existing_role,
                    desired_role,
                )
            resolved_by_ha_id[target.ha_user_id] = existing
            if tracked_users.get(target.ha_user_id) != {
                "openwebui_user_id": existing_id,
                "email": email_key,
            }:
                tracked_users[target.ha_user_id] = {"openwebui_user_id": existing_id, "email": email_key}
                save_sync_state(state_path, state)

    # Demote removed/inactive HA users (including any former HA admin or conflicted previous owner)
    # to 'pending'. Only the dedicated internal service admin is exempt.
    tracked_ow_ids_active = {
        rec["openwebui_user_id"]
        for hid, rec in tracked_users.items()
        if hid in active_ha_ids and rec.get("openwebui_user_id")
    }
    tracked_ow_ids_inactive = {
        rec["openwebui_user_id"]
        for hid, rec in tracked_users.items()
        if hid not in active_ha_ids and rec.get("openwebui_user_id")
    }
    active_ow_ids = {str(u["id"]) for u in resolved_by_ha_id.values() if u.get("id")}

    for ow_id, existing in list(by_id.items()):
        if ow_id in active_ow_ids or ow_id in tracked_ow_ids_active or ow_id == service_ow_id:
            continue
        email_key = str(existing.get("email") or "").lower()
        if email_key == svc_email:
            continue
        is_tracked_inactive = ow_id in tracked_ow_ids_inactive
        is_untracked_managed = email_key.endswith(managed_suffix) and email_key not in active_emails
        if not (is_tracked_inactive or is_untracked_managed):
            continue
        if str(existing.get("role") or "") != "pending":
            await client.update_user(
                ow_id,
                name=str(existing.get("name") or email_key),
                email=email_key,
                role="pending",
                profile_image_url=str(existing.get("profile_image_url") or "/user.png"),
            )
            summary.users_deactivated += 1
            log.info("Deactivated removed/inactive HA user in Open WebUI: %s -> pending", email_key)

    save_sync_state(state_path, state)

    # 2. Reconcile OpenAI connections ONLY for successfully resolved HA identities
    # (conflicted identities are excluded so they can never publish unscoped models)
    resolved_active_users = [u for u in active_users if u.ha_user_id in resolved_by_ha_id]
    probed_users = [u for u in resolved_active_users if u.qualified_model_id]
    if probed_users and config.hermes_api_key:
        current_openai = await client.get_openai_config()
        urls, keys, configs = _merge_openai_payload(
            resolved_active_users, current_openai, config.hermes_api_key
        )
        if urls and _openai_config_differs(current_openai, urls=urls, keys=keys, configs=configs):
            await client.update_openai_config(
                enable_openai_api=True,
                api_base_urls=urls,
                api_keys=keys,
                api_configs=configs,
            )
            summary.openai_config_updated = True
            log.info(
                "Updated Open WebUI OpenAI connections (%d total, %d newly verified)",
                len(urls),
                len(probed_users),
            )
    else:
        log.warning("Skipping OpenAI connection update (reachable Hermes profiles: %d)", len(probed_users))

    # 3. Reconcile per-profile isolation groups and qualified model access grants
    existing_groups = await client.list_groups()
    groups_by_name: dict[str, dict[str, Any]] = {
        str(g.get("name") or ""): g for g in existing_groups if g.get("name")
    }

    for target in probed_users:
        user_record = resolved_by_ha_id.get(target.ha_user_id)
        qualified_id = target.qualified_model_id
        if not user_record or not user_record.get("id") or not qualified_id:
            continue
        ow_user_id = str(user_record["id"])
        group_name = target.prefix_id
        group_desc = f"Isolated Hermes Agent profile group for {target.display_name}"
        desired_defaults = [qualified_id]

        group = groups_by_name.get(group_name)
        if group is None:
            group = await client.create_group(
                name=group_name,
                description=group_desc,
                default_models=desired_defaults,
            )
            groups_by_name[group_name] = group
            log.info("Created Open WebUI group '%s' (default model: %s)", group_name, qualified_id)
        else:
            current_defaults = (((group.get("data") or {}).get("config") or {}).get("default_models")) or []
            if current_defaults != desired_defaults or group.get("description") != group_desc:
                group = await client.update_group(
                    str(group["id"]),
                    name=group_name,
                    description=group_desc,
                    default_models=desired_defaults,
                )
                groups_by_name[group_name] = group

        group_id = str(group["id"])
        members = await client.get_group_users(group_id)
        current_member_ids = {str(m["id"]) for m in members if m.get("id")}
        to_add = [ow_user_id] if ow_user_id not in current_member_ids else []
        to_remove = sorted(current_member_ids - {ow_user_id})
        if to_add:
            await client.add_group_users(group_id, to_add)
        if to_remove:
            await client.remove_group_users(group_id, to_remove)
        summary.groups_synced += 1

        await client.update_model_access(
            model_id=qualified_id,
            name=f"Hermes ({target.display_name})",
            group_id=group_id,
        )
        summary.models_scoped += 1

    return summary


async def run_sync_cycle(
    config: AddonConfig,
    client: OpenWebUIClient,
    supervisor_token: str,
    *,
    state_path: Path | None = None,
) -> SyncSummary:
    """Execute one full discovery + probe + reconciliation cycle."""
    states, ha_users = await fetch_ha_states_and_users(supervisor_token)
    manifest = load_optional_manifest(config.hermes_profiles_manifest)
    state = load_sync_state(state_path)
    synced_users = build_synced_users(
        states,
        ha_users,
        email_domain=config.email_domain,
        hermes_base_url=config.hermes_base_url,
        admin_email_override=config.admin_email,
        primary_admin_ha_id=state["primary_admin_ha_id"],
        manifest_profiles=manifest,
    )
    await probe_hermes_models(synced_users, hermes_api_key=config.hermes_api_key)
    return await reconcile_once(config, client, synced_users, state_path=state_path)


async def run_loop(
    config: AddonConfig,
    *,
    openwebui_url: str,
    data_dir: Path,
    once: bool = False,
) -> int:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    if not config.auto_sync_ha_users:
        log.info("auto_sync_ha_users is disabled; sync worker idling.")
        if once:
            return 0
        await stop_event.wait()
        return 0

    supervisor_token = os.environ.get("SUPERVISOR_TOKEN", "").strip()
    client = OpenWebUIClient(openwebui_url, data_dir=data_dir)
    state_path = data_dir / ".ha_user_map.json"

    while not stop_event.is_set():
        try:
            summary = await run_sync_cycle(config, client, supervisor_token, state_path=state_path)
            log.info(
                "Sync complete: created=%d updated=%d deactivated=%d conflicts=%d "
                "openai_updated=%s groups=%d models=%d%s",
                summary.users_created,
                summary.users_updated,
                summary.users_deactivated,
                summary.identity_conflicts,
                summary.openai_config_updated,
                summary.groups_synced,
                summary.models_scoped,
                f" skipped={summary.skipped_reason}" if summary.skipped_reason else "",
            )
            if once and summary.skipped_reason:
                return 1
        except Exception as exc:
            log.error("HA -> Hermes -> Open WebUI sync failed (will retry): %s", exc)
            if once:
                return 1

        if once:
            return 0

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=config.sync_interval_seconds)
        except TimeoutError:
            continue

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HA -> Hermes -> Open WebUI user sync worker")
    parser.add_argument("--options", default="/data/options.json")
    parser.add_argument("--openwebui-url", default="http://127.0.0.1:8081")
    parser.add_argument("--data-dir", default="/data/open-webui")
    parser.add_argument("--once", action="store_true", help="Run one sync pass and exit")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.options)
    except Exception as exc:
        print(f"[open-webui-addon] FATAL invalid configuration: {exc}", file=sys.stderr)
        return 1

    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return asyncio.run(
        run_loop(
            cfg,
            openwebui_url=args.openwebui_url,
            data_dir=Path(args.data_dir),
            once=args.once,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
