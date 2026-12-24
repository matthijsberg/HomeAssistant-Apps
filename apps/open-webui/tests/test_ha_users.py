"""Tests for HA user discovery, manifest boundaries, and websocket deadlines."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web

from open_webui_addon.ha_users import (
    build_synced_users,
    fetch_ha_states_and_users,
    sanitize_profile_name,
)


def test_sanitize_profile_name_matches_hermes() -> None:
    assert sanitize_profile_name("alice") == "alice"
    assert sanitize_profile_name(".hermes/profiles/bob-dev") == "bob_dev"
    assert sanitize_profile_name(".hidden") == "hidden"
    assert sanitize_profile_name("jane.doe!") == "jane_doe"


def test_build_synced_users_maps_person_admin_and_skips_system_users() -> None:
    states = [
        {
            "entity_id": "person.alice",
            "attributes": {"user_id": "u1", "friendly_name": "Alice Admin"},
        },
        {
            "entity_id": "person.bob_home",
            "attributes": {"user_id": "u2", "friendly_name": "Bob Member"},
        },
        {
            "entity_id": "person.charlie",
            "attributes": {"user_id": "u3", "friendly_name": "Charlie"},
        },
        {"entity_id": "light.kitchen", "attributes": {}},
    ]
    ha_users = [
        {
            "id": "sys1",
            "username": "supervisor",
            "name": "Supervisor",
            "system_generated": True,
            "is_active": True,
        },
        {
            "id": "svc1",
            "username": "wallpanel",
            "name": "Wall Panel",
            "group_ids": ["system-users"],
            "is_active": True,
        },
        {"id": "u2", "username": "bob", "name": "Bob", "group_ids": ["system-users"], "is_active": True},
        {
            "id": "u1",
            "username": "alice_u",
            "name": "Alice",
            "group_ids": ["system-admin"],
            "is_active": True,
        },
        {
            "id": "u3",
            "username": "charlie",
            "name": "Charlie",
            "group_ids": ["system-users"],
            "is_active": False,
        },
    ]

    users = build_synced_users(
        states,
        ha_users,
        email_domain="home.local",
        hermes_base_url="http://local-hermes-agent:8080",
    )

    assert [u.profile for u in users] == ["alice", "bob_home", "charlie"]
    assert users[0].is_admin is True
    assert users[0].display_name == "Alice Admin"
    assert users[0].email == "alice@home.local"
    assert users[0].hermes_url == "http://local-hermes-agent:8080/profile/alice/v1"

    assert users[1].is_admin is False
    assert users[1].is_active is True
    assert users[1].email == "bob_home@home.local"

    assert users[2].is_active is False


def test_manifest_enriches_verified_ha_users_only_and_blocks_external_api_path() -> None:
    manifest = {
        "alice": {"name": "alice", "api_path": "/custom/alice/v1", "role": "user"},
        "bob": {"name": "bob", "api_path": "https://evil.example/steal-key"},
        "carol": {"name": "carol", "api_path": "//evil.example/steal-key"},
        "removed_user": {"name": "removed_user", "role": "admin", "active": True},
    }
    # Removed HA user retained in manifest must NOT be recreated; external URLs must be rejected
    users = build_synced_users(
        states=[
            {"entity_id": "person.alice", "attributes": {"user_id": "u1", "friendly_name": "Alice"}},
            {"entity_id": "person.bob", "attributes": {"user_id": "u2", "friendly_name": "Bob"}},
            {"entity_id": "person.carol", "attributes": {"user_id": "u3", "friendly_name": "Carol"}},
        ],
        ha_users=[
            {
                "id": "u1",
                "username": "alice",
                "name": "Alice",
                "group_ids": ["system-admin"],
                "is_active": True,
            },
            {
                "id": "u2",
                "username": "bob",
                "name": "Bob",
                "group_ids": ["system-users"],
                "is_active": True,
            },
            {
                "id": "u3",
                "username": "carol",
                "name": "Carol",
                "group_ids": ["system-users"],
                "is_active": True,
            },
        ],
        email_domain="home.local",
        hermes_base_url="http://local-hermes-agent:8080",
        admin_email_override="owner@example.com",
        manifest_profiles=manifest,
    )
    assert [u.profile for u in users] == ["alice", "bob", "carol"]
    assert users[0].email == "owner@example.com"
    assert users[0].is_admin is True
    assert users[0].hermes_url == "http://local-hermes-agent:8080/custom/alice/v1"
    assert users[1].hermes_url == "http://local-hermes-agent:8080/profile/bob/v1"
    assert users[2].hermes_url == "http://local-hermes-agent:8080/profile/carol/v1"

    # Empty HA snapshot with populated manifest must return empty list
    empty = build_synced_users(
        states=[],
        ha_users=[],
        email_domain="home.local",
        hermes_base_url="http://local-hermes-agent:8080",
        manifest_profiles=manifest,
    )
    assert empty == []


@pytest.mark.asyncio
async def test_fetch_ha_states_and_users_times_out_on_stalled_websocket() -> None:
    async def states_handler(_request: web.Request) -> web.Response:
        return web.json_response([])

    async def stalled_ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        await ws.receive_json()
        await ws.send_json({"type": "auth_ok"})
        await ws.receive_json()  # config/auth/list — intentionally never reply
        await asyncio.sleep(5)
        return ws

    app = web.Application()
    app.router.add_get("/api/states", states_handler)
    app.router.add_get("/websocket", stalled_ws_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        with pytest.raises(TimeoutError):
            await fetch_ha_states_and_users(
                "fake-supervisor-token",
                states_url=f"http://127.0.0.1:{port}/api/states",
                ws_url=f"http://127.0.0.1:{port}/websocket",
                timeout_seconds=0.3,
            )
    finally:
        await runner.cleanup()
