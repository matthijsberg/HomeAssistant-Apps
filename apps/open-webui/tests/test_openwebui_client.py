"""HTTP contract tests for OpenWebUIClient against a local aiohttp mock server."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from open_webui_addon.openwebui_client import OpenWebUIClient


@pytest.mark.asyncio
async def test_client_bootstraps_mints_api_key_and_validates_collection_shapes(tmp_path: Path) -> None:
    state: dict[str, Any] = {
        "signed_up": False,
        "api_key": "test-durable-admin-key",
        "bad_users_shape": False,
    }

    async def signin_handler(_request: web.Request) -> web.Response:
        return web.json_response({"detail": "Invalid credentials"}, status=400)

    async def signup_handler(request: web.Request) -> web.Response:
        body = await request.json()
        state["signed_up"] = True
        return web.json_response({"id": "u-admin", "email": body["email"], "role": "admin", "token": "jwt-1"})

    async def api_key_handler(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer jwt-1"
        return web.json_response({"api_key": state["api_key"]})

    async def auth_me_handler(_request: web.Request) -> web.Response:
        # Mirror Open WebUI v0.14.3: GET /api/v1/auths/ rejects API keys with 403
        return web.json_response({"detail": "A human session is required."}, status=403)

    async def users_all_handler(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == f"Bearer {state['api_key']}"
        if state["bad_users_shape"]:
            return web.json_response({"unexpected": True})
        return web.json_response(
            {"users": [{"id": "u-admin", "email": "alice@home.local", "role": "admin"}], "total": 1}
        )

    async def groups_handler(_request: web.Request) -> web.Response:
        return web.json_response({"not_a_list": True})

    async def openai_config_handler(_request: web.Request) -> web.Response:
        return web.json_response({"detail": "temporarily unavailable"})

    app = web.Application()
    app.router.add_post("/api/v1/auths/signin", signin_handler)
    app.router.add_post("/api/v1/auths/signup", signup_handler)
    app.router.add_post("/api/v1/auths/api_key", api_key_handler)
    app.router.add_get("/api/v1/auths/", auth_me_handler)
    app.router.add_get("/api/v1/users/all", users_all_handler)
    app.router.add_get("/api/v1/groups/", groups_handler)
    app.router.add_get("/openai/config", openai_config_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        client = OpenWebUIClient(f"http://127.0.0.1:{port}", data_dir=tmp_path)

        # First call bootstraps dedicated service admin via signup and persists .sync_api_key (0600)
        tok = await client.ensure_service_admin_auth(
            service_name="Hermes Sync Service",
            service_email="hermes-sync-service@home.local",
        )
        assert tok == "test-durable-admin-key"
        assert state["signed_up"] is True
        key_file = tmp_path / ".sync_api_key"
        assert key_file.is_file()
        assert (key_file.stat().st_mode & 0o777) == 0o600
        svc_pw_file = tmp_path / ".service_admin_password"
        assert svc_pw_file.is_file()
        assert (svc_pw_file.stat().st_mode & 0o777) == 0o600

        # Primary human admin password is stored independently of service password
        human_pw = client.resolve_primary_admin_password("")
        assert human_pw != svc_pw_file.read_text(encoding="utf-8").strip()
        assert (tmp_path / ".bootstrap_admin_password").is_file()

        # Second call reuses persisted API key via admin-only GET /api/v1/users/all
        tok2 = await client.ensure_service_admin_auth(
            service_name="Hermes Sync Service",
            service_email="hermes-sync-service@home.local",
        )
        assert tok2 == "test-durable-admin-key"

        # Valid users payload succeeds
        users = await client.list_users()
        assert len(users) == 1

        # Malformed payloads raise RuntimeError instead of returning empty collections/dicts
        state["bad_users_shape"] = True
        with pytest.raises(RuntimeError, match="Unexpected /api/v1/users/all"):
            await client.list_users()

        with pytest.raises(RuntimeError, match="Unexpected /api/v1/groups/"):
            await client.list_groups()

        with pytest.raises(RuntimeError, match="Unexpected /openai/config"):
            await client.get_openai_config()
    finally:
        await runner.cleanup()
