"""Unit tests for idempotent HA -> Hermes -> Open WebUI reconciliation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from open_webui_addon.config import AddonConfig
from open_webui_addon.ha_users import SyncedUser, build_synced_users
from open_webui_addon.sync_worker import load_sync_state, reconcile_once


class FakeOpenWebUIClient:
    """In-memory test double mirroring Open WebUI v0.14.3 admin REST state."""

    def __init__(self) -> None:
        self.authed_as: tuple[str, str] | None = None
        self.first_user_id: str | None = None
        self.sync_key_owner_id: str | None = None
        self.users: dict[str, dict[str, Any]] = {}
        self.user_passwords: dict[str, str] = {}
        self.groups: dict[str, dict[str, Any]] = {}
        self.group_members: dict[str, set[str]] = {}
        self.openai_config: dict[str, Any] = {
            "ENABLE_OPENAI_API": True,
            "OPENAI_API_BASE_URLS": [],
            "OPENAI_API_KEYS": [],
            "OPENAI_API_CONFIGS": {},
        }
        self.openai_updates: int = 0
        self.model_access: dict[str, list[dict[str, Any]]] = {}
        self.fail_on_add_email: str | None = None
        self._next_id = 1

    def _assert_sync_key_valid(self) -> None:
        if self.sync_key_owner_id is not None:
            owner = self.users.get(self.sync_key_owner_id)
            if not owner or owner.get("role") != "admin":
                raise RuntimeError("HTTP 401: sync API key owner is no longer an admin")

    def _new_id(self, prefix: str) -> str:
        val = f"{prefix}-{self._next_id}"
        self._next_id += 1
        return val

    def resolve_primary_admin_password(self, configured_password: str) -> str:
        return configured_password or "generated-human-admin-bootstrap-pw"

    async def ensure_service_admin_auth(self, *, service_name: str, service_email: str) -> str:
        self.authed_as = (service_name, service_email)
        if not self.users:
            uid = self._new_id("usr")
            self.first_user_id = uid
            self.sync_key_owner_id = uid
            self.users[uid] = {
                "id": uid,
                "name": service_name,
                "email": service_email.lower(),
                "role": "admin",
                "profile_image_url": "/user.png",
            }
            self.user_passwords[service_email.lower()] = "private-service-admin-pw"
        else:
            self._assert_sync_key_valid()
        return "fake-admin-key"

    async def list_users(self) -> list[dict[str, Any]]:
        self._assert_sync_key_valid()
        return list(self.users.values())

    async def add_user(self, *, name: str, email: str, password: str, role: str) -> dict[str, Any]:
        self._assert_sync_key_valid()
        if self.fail_on_add_email and email.lower() == self.fail_on_add_email.lower():
            raise RuntimeError("Simulated mid-pass add_user failure")
        if any(u["email"] == email.lower() for u in self.users.values()):
            raise RuntimeError(f"HTTP 400: EMAIL_TAKEN ({email.lower()})")
        uid = self._new_id("usr")
        rec = {
            "id": uid,
            "name": name,
            "email": email.lower(),
            "role": role,
            "profile_image_url": "/user.png",
        }
        self.users[uid] = rec
        self.user_passwords[email.lower()] = password
        return rec

    async def update_user(
        self,
        user_id: str,
        *,
        name: str,
        email: str,
        role: str,
        profile_image_url: str = "/user.png",
    ) -> dict[str, Any]:
        self._assert_sync_key_valid()
        # Mirror Open WebUI v0.14.3 update_user_by_id: first admin role cannot be demoted (403)
        if user_id == self.first_user_id and role != "admin":
            raise RuntimeError("HTTP 403: ACTION_PROHIBITED cannot demote primary admin")
        # Mirror Open WebUI email uniqueness constraint
        if any(uid != user_id and u["email"] == email.lower() for uid, u in self.users.items()):
            raise RuntimeError(f"HTTP 400: EMAIL_TAKEN ({email.lower()})")
        self.users[user_id].update({"name": name, "email": email.lower(), "role": role})
        return self.users[user_id]

    async def get_openai_config(self) -> dict[str, Any]:
        return dict(self.openai_config)

    async def update_openai_config(
        self,
        *,
        enable_openai_api: bool,
        api_base_urls: list[str],
        api_keys: list[str],
        api_configs: dict[str, Any],
    ) -> dict[str, Any]:
        self.openai_updates += 1
        self.openai_config = {
            "ENABLE_OPENAI_API": enable_openai_api,
            "OPENAI_API_BASE_URLS": list(api_base_urls),
            "OPENAI_API_KEYS": list(api_keys),
            "OPENAI_API_CONFIGS": dict(api_configs),
        }
        return self.openai_config

    async def list_groups(self) -> list[dict[str, Any]]:
        return list(self.groups.values())

    async def create_group(self, *, name: str, description: str, default_models: list[str]) -> dict[str, Any]:
        gid = self._new_id("grp")
        rec = {
            "id": gid,
            "name": name,
            "description": description,
            "data": {"config": {"default_models": list(default_models)}},
        }
        self.groups[gid] = rec
        self.group_members[gid] = set()
        return rec

    async def update_group(
        self,
        group_id: str,
        *,
        name: str,
        description: str,
        default_models: list[str],
    ) -> dict[str, Any]:
        self.groups[group_id].update(
            {
                "name": name,
                "description": description,
                "data": {"config": {"default_models": list(default_models)}},
            }
        )
        return self.groups[group_id]

    async def get_group_users(self, group_id: str) -> list[dict[str, Any]]:
        return [self.users[uid] for uid in self.group_members.get(group_id, set()) if uid in self.users]

    async def add_group_users(self, group_id: str, user_ids: list[str]) -> dict[str, Any]:
        self.group_members.setdefault(group_id, set()).update(user_ids)
        return self.groups[group_id]

    async def remove_group_users(self, group_id: str, user_ids: list[str]) -> dict[str, Any]:
        self.group_members.setdefault(group_id, set()).difference_update(user_ids)
        return self.groups[group_id]

    async def update_model_access(self, *, model_id: str, name: str, group_id: str) -> dict[str, Any]:
        self.model_access[model_id] = [
            {"principal_type": "group", "principal_id": group_id, "permission": "read"}
        ]
        return {"id": model_id, "name": name}


@pytest.mark.asyncio
async def test_reconcile_prefixes_identical_upstream_models_and_is_idempotent(tmp_path: Path) -> None:
    """Two profiles advertising the same upstream model ID must get independent qualified grants."""
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"
    discovered = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="hermes-agent",
        ),
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="hermes-agent",
        ),
    ]

    first = await reconcile_once(cfg, client, discovered, state_path=state_file)
    assert first.users_created == 2  # dedicated service admin bootstrapped first; alice + bob created
    assert first.openai_config_updated is True
    assert first.groups_synced == 2
    assert first.models_scoped == 2
    assert "hermes-sync-service@home.local" in {u["email"] for u in client.users.values()}

    # Distinct prefix_ids prevent collisions when upstream model IDs match
    assert client.openai_config["OPENAI_API_CONFIGS"]["0"]["prefix_id"] == "hermes-alice"
    assert client.openai_config["OPENAI_API_CONFIGS"]["1"]["prefix_id"] == "hermes-bob"
    assert set(client.model_access.keys()) == {"hermes-alice.hermes-agent", "hermes-bob.hermes-agent"}

    groups_by_name = {g["name"]: g for g in client.groups.values()}
    alice_id = next(u["id"] for u in client.users.values() if u["email"] == "alice@home.local")
    bob_id = next(u["id"] for u in client.users.values() if u["email"] == "bob@home.local")
    assert client.group_members[groups_by_name["hermes-alice"]["id"]] == {alice_id}
    bob_group_id = groups_by_name["hermes-bob"]["id"]
    assert client.group_members[bob_group_id] == {bob_id}
    assert groups_by_name["hermes-bob"]["data"]["config"]["default_models"] == ["hermes-bob.hermes-agent"]
    assert client.model_access["hermes-bob.hermes-agent"][0]["principal_id"] == bob_group_id

    # Second pass must be idempotent
    second = await reconcile_once(cfg, client, discovered, state_path=state_file)
    assert second.users_created == 0
    assert second.users_updated == 0
    assert second.users_deactivated == 0
    assert second.openai_config_updated is False
    assert client.openai_updates == 1


@pytest.mark.asyncio
async def test_reconcile_refuses_non_admin_only_on_fresh_and_existing_db(tmp_path: Path) -> None:
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    state_file = tmp_path / ".ha_user_map.json"
    non_admin_only = [
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        )
    ]

    # Fresh DB: must skip and NEVER bootstrap Bob as admin
    fresh_client = FakeOpenWebUIClient()
    res_fresh = await reconcile_once(cfg, fresh_client, non_admin_only, state_path=state_file)
    assert res_fresh.skipped_reason == "no_active_admin"
    assert fresh_client.users == {}

    # Existing DB: must skip and NEVER promote Bob to admin
    existing_client = FakeOpenWebUIClient()
    await existing_client.ensure_service_admin_auth(
        service_name="Hermes Sync Service", service_email="hermes-sync-service@home.local"
    )
    bob = await existing_client.add_user(name="Bob", email="bob@home.local", password="pw", role="user")
    res_existing = await reconcile_once(cfg, existing_client, non_admin_only, state_path=state_file)
    assert res_existing.skipped_reason == "no_active_admin"
    assert existing_client.users[bob["id"]]["role"] == "user"


@pytest.mark.asyncio
async def test_partial_and_total_hermes_outage_preserves_existing_connections(tmp_path: Path) -> None:
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"

    healthy = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        ),
    ]
    await reconcile_once(cfg, client, healthy, state_path=state_file)
    assert len(client.openai_config["OPENAI_API_BASE_URLS"]) == 2

    # Partial outage: Bob's Hermes probe fails -> Bob's existing connection MUST be preserved
    partial_outage = [
        healthy[0],
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id=None,
        ),
    ]
    res_partial = await reconcile_once(cfg, client, partial_outage, state_path=state_file)
    assert res_partial.openai_config_updated is False
    assert client.openai_config["OPENAI_API_BASE_URLS"] == [
        "http://local-hermes-agent:8080/profile/alice/v1",
        "http://local-hermes-agent:8080/profile/bob/v1",
    ]

    # Total outage: all probes fail -> existing connections remain intact
    total_outage = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id=None,
        ),
        partial_outage[1],
    ]
    res_total = await reconcile_once(cfg, client, total_outage, state_path=state_file)
    assert res_total.openai_config_updated is False
    assert len(client.openai_config["OPENAI_API_BASE_URLS"]) == 2


@pytest.mark.asyncio
async def test_multiple_admins_never_receive_default_user_password(tmp_path: Path) -> None:
    cfg = AddonConfig(
        hermes_api_key="test-key",
        email_domain="home.local",
        default_user_password="shared-non-admin-initial-pw",
    )
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"
    discovered = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
        SyncedUser(
            ha_user_id="u2",
            profile="dana",
            display_name="Dana",
            email="dana@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/dana/v1",
            upstream_model_id="dana",
        ),
        SyncedUser(
            ha_user_id="u3",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        ),
    ]

    await reconcile_once(cfg, client, discovered, state_path=state_file)
    assert client.user_passwords["bob@home.local"] == "shared-non-admin-initial-pw"
    assert client.user_passwords["dana@home.local"] != "shared-non-admin-initial-pw"
    assert len(client.user_passwords["dana@home.local"]) >= 24


@pytest.mark.asyncio
async def test_admin_turnover_override_tracking_and_email_collision(tmp_path: Path) -> None:
    cfg = AddonConfig(
        hermes_api_key="test-key",
        email_domain="home.local",
        admin_email="owner@example.com",
    )
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"

    # Initial pass pins override to u1 (Alice)
    alice_state = {"entity_id": "person.alice", "attributes": {"user_id": "u1", "friendly_name": "Alice"}}
    dana_state = {"entity_id": "person.dana", "attributes": {"user_id": "u2", "friendly_name": "Dana"}}
    alice_ha = {
        "id": "u1",
        "username": "alice",
        "name": "Alice",
        "group_ids": ["system-admin"],
        "is_active": True,
    }
    dana_ha = {
        "id": "u2",
        "username": "dana",
        "name": "Dana",
        "group_ids": ["system-admin"],
        "is_active": True,
    }
    pass1 = build_synced_users(
        states=[alice_state, dana_state],
        ha_users=[alice_ha, dana_ha],
        email_domain="home.local",
        hermes_base_url="http://local-hermes-agent:8080",
        admin_email_override="owner@example.com",
    )
    for u in pass1:
        u.upstream_model_id = u.profile
    await reconcile_once(cfg, client, pass1, state_path=state_file)
    state = load_sync_state(state_file)
    assert state["primary_admin_ha_id"] == "u1"

    # Demote Alice (u1, initial human HA admin) to ordinary user while Dana (u2) stays admin:
    # Alice must immediately lose admin role without breaking sync!
    alice_demoted = {**alice_ha, "group_ids": ["system-users"]}
    pass_demote = build_synced_users(
        states=[alice_state, dana_state],
        ha_users=[alice_demoted, dana_ha],
        email_domain="home.local",
        hermes_base_url="http://local-hermes-agent:8080",
        admin_email_override="owner@example.com",
        primary_admin_ha_id=state["primary_admin_ha_id"],
    )
    for u in pass_demote:
        u.upstream_model_id = u.profile
    res_demote = await reconcile_once(cfg, client, pass_demote, state_path=state_file)
    assert res_demote.users_updated == 1
    alice_ow_id = state["users"]["u1"]["openwebui_user_id"]
    assert client.users[alice_ow_id]["role"] == "user"

    # Admin turnover: Alice (u1) removed in HA, Dana (u2) remains active.
    # Alice MUST be deactivated to pending (losing all access), Dana keeps dana@home.local
    # (no hijack of owner@example.com), and dedicated service admin keeps sync working!
    pass2 = build_synced_users(
        states=[dana_state],
        ha_users=[dana_ha],
        email_domain="home.local",
        hermes_base_url="http://local-hermes-agent:8080",
        admin_email_override="owner@example.com",
        primary_admin_ha_id=state["primary_admin_ha_id"],
    )
    assert pass2[0].email == "dana@home.local"
    pass2[0].upstream_model_id = "dana"
    res2 = await reconcile_once(cfg, client, pass2, state_path=state_file)
    assert res2.users_deactivated == 1
    assert client.users[alice_ow_id]["role"] == "pending"

    # Follow-up pass continues working smoothly via dedicated service admin sync key
    res3 = await reconcile_once(cfg, client, pass2, state_path=state_file)
    assert res3.users_created == 0
    assert res3.groups_synced == 1
    svc_rec = next(u for u in client.users.values() if u["email"] == "hermes-sync-service@home.local")
    assert svc_rec["role"] == "admin"

    # Duplicate effective email collision must raise before any mutation
    colliding = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="bob@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        ),
    ]
    with pytest.raises(ValueError, match="Duplicate effective email"):
        await reconcile_once(cfg, client, colliding, state_path=state_file)


@pytest.mark.asyncio
async def test_recreated_ha_user_with_same_slug_does_not_inherit_account_and_logs_warning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reusing a person slug for a new HA user_id must NOT transfer the old account or chats."""
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"
    initial = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
        SyncedUser(
            ha_user_id="u2-old",
            profile="bob",
            display_name="Bob Original",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        ),
    ]
    await reconcile_once(cfg, client, initial, state_path=state_file)
    old_bob_ow_id = load_sync_state(state_file)["users"]["u2-old"]["openwebui_user_id"]

    # Different HA user_id (u2-new) reuses person.bob / bob@home.local with a NEW upstream model ID
    recreated = [
        initial[0],
        SyncedUser(
            ha_user_id="u2-new",
            profile="bob",
            display_name="Bob Replacement",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob-v2",
        ),
    ]
    with caplog.at_level("WARNING", logger="open_webui_addon.sync"):
        res = await reconcile_once(cfg, client, recreated, state_path=state_file)

    assert res.identity_conflicts == 1
    assert res.users_created == 0
    assert res.users_deactivated == 1
    # Former Bob's account is demoted to pending and NOT transferred to u2-new
    assert client.users[old_bob_ow_id]["role"] == "pending"
    assert client.users[old_bob_ow_id]["name"] == "Bob Original"
    state = load_sync_state(state_file)
    assert "u2-new" not in state["users"]
    assert state["users"]["u2-old"]["openwebui_user_id"] == old_bob_ow_id
    # Conflicting profile MUST NOT publish an unscoped Hermes connection or model
    assert client.openai_config["OPENAI_API_BASE_URLS"] == [
        "http://local-hermes-agent:8080/profile/alice/v1",
    ]
    assert "hermes-bob.bob-v2" not in client.model_access
    # Explicit warning logged for admin visibility
    assert any("IDENTITY CONFLICT" in rec.message and "u2-old" in rec.message for rec in caplog.records)
    # Non-conflicting user (Alice) still reconciled cleanly
    assert res.groups_synced == 1


@pytest.mark.asyncio
async def test_tracked_user_adopting_removed_users_slug_conflicts_safely_and_logs_warning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An already-tracked HA user renaming to a removed user's slug must not crash or steal email."""
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"
    initial = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        ),
        SyncedUser(
            ha_user_id="u3",
            profile="carol",
            display_name="Carol",
            email="carol@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/carol/v1",
            upstream_model_id="carol",
        ),
    ]
    await reconcile_once(cfg, client, initial, state_path=state_file)
    state_before = load_sync_state(state_file)
    bob_ow_id = state_before["users"]["u2"]["openwebui_user_id"]
    carol_ow_id = state_before["users"]["u3"]["openwebui_user_id"]
    assert client.users[carol_ow_id]["role"] == "admin"

    # Bob (u2) is removed from HA, while already-tracked admin Carol (u3) is demoted to regular user
    # AND changes slug to person.bob: Carol MUST lose admin role while keeping her original email!
    renamed = [
        initial[0],
        SyncedUser(
            ha_user_id="u3",
            profile="bob",
            display_name="Carol",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob-carol",
        ),
    ]
    with caplog.at_level("WARNING", logger="open_webui_addon.sync"):
        res = await reconcile_once(cfg, client, renamed, state_path=state_file)

    assert res.identity_conflicts == 1
    assert res.users_updated == 1
    assert res.users_deactivated == 1  # Bob (u2) is still cleanly deactivated to pending!
    assert client.users[bob_ow_id]["role"] == "pending"
    assert client.users[carol_ow_id]["email"] == "carol@home.local"  # unchanged, no duplicate crash
    assert client.users[carol_ow_id]["role"] == "user"  # demotion enforced despite email conflict!
    assert client.openai_config["OPENAI_API_BASE_URLS"] == [
        "http://local-hermes-agent:8080/profile/alice/v1",
    ]
    assert "hermes-bob.bob-carol" not in client.model_access
    assert any("IDENTITY CONFLICT" in rec.message and "u3" in rec.message for rec in caplog.records)
    assert res.groups_synced == 1

    # Repeated reconciliation does not restore Carol's admin privileges
    res_repeat = await reconcile_once(cfg, client, renamed, state_path=state_file)
    assert res_repeat.identity_conflicts == 1
    assert client.users[carol_ow_id]["role"] == "user"


@pytest.mark.asyncio
async def test_identity_map_checkpointed_across_mid_pass_failure(tmp_path: Path) -> None:
    """Mid-pass failure after creating a user must preserve already-bound identities on disk."""
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    client.fail_on_add_email = "carol@home.local"
    state_file = tmp_path / ".ha_user_map.json"
    discovered = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
        SyncedUser(
            ha_user_id="u2",
            profile="bob",
            display_name="Bob",
            email="bob@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/bob/v1",
            upstream_model_id="bob",
        ),
        SyncedUser(
            ha_user_id="u3",
            profile="carol",
            display_name="Carol",
            email="carol@home.local",
            is_admin=False,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/carol/v1",
            upstream_model_id="carol",
        ),
    ]

    with pytest.raises(RuntimeError, match="Simulated mid-pass add_user failure"):
        await reconcile_once(cfg, client, discovered, state_path=state_file)

    # Even though pass failed on Carol, service admin + Alice + Bob are already persisted!
    checkpoint = load_sync_state(state_file)
    assert checkpoint["service_admin_ow_id"]
    assert checkpoint["primary_admin_ha_id"] == "u1"
    assert "u1" in checkpoint["users"]
    assert "u2" in checkpoint["users"]

    # Retry succeeds without recreating Alice or Bob
    client.fail_on_add_email = None
    retry = await reconcile_once(cfg, client, discovered, state_path=state_file)
    assert retry.users_created == 1
    assert set(load_sync_state(state_file)["users"].keys()) == {"u1", "u2", "u3"}


@pytest.mark.asyncio
async def test_reconcile_deactivates_removed_ha_user_but_preserves_external_accounts(tmp_path: Path) -> None:
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    state_file = tmp_path / ".ha_user_map.json"
    await client.ensure_service_admin_auth(
        service_name="Hermes Sync Service", service_email="hermes-sync-service@home.local"
    )
    await client.add_user(name="Alice", email="alice@home.local", password="pw", role="admin")
    bob = await client.add_user(name="Bob", email="bob@home.local", password="pw", role="user")
    ext = await client.add_user(name="External", email="guest@example.org", password="pw", role="user")

    discovered = [
        SyncedUser(
            ha_user_id="u1",
            profile="alice",
            display_name="Alice",
            email="alice@home.local",
            is_admin=True,
            is_active=True,
            hermes_url="http://local-hermes-agent:8080/profile/alice/v1",
            upstream_model_id="alice",
        ),
    ]
    res = await reconcile_once(cfg, client, discovered, state_path=state_file)
    assert res.users_deactivated == 1
    assert client.users[bob["id"]]["role"] == "pending"
    assert client.users[ext["id"]]["role"] == "user"


@pytest.mark.asyncio
async def test_reconcile_skips_safely_when_ha_returns_empty() -> None:
    cfg = AddonConfig(hermes_api_key="test-key", email_domain="home.local")
    client = FakeOpenWebUIClient()
    res = await reconcile_once(cfg, client, [])
    assert res.skipped_reason == "no_discovered_users"
    assert client.openai_updates == 0
