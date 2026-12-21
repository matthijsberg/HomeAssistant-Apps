"""Unit tests for workspace path jailing, read/write separation, and pure ASGI Bearer auth."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cad_mcp_app.config import PathAlias
from cad_mcp_app.security import (
    CadMcpGatewayApp,
    PathSecurityError,
    ReadOnlyPolicyError,
    WorkspacePathGuard,
)


def test_read_write_root_separation(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    kicad_dir = tmp_path / "kicad"
    outside_dir = tmp_path / "outside"
    cad_dir.mkdir()
    kicad_dir.mkdir()
    outside_dir.mkdir()

    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
    )

    assert guard.resolve_output("enclosure.step") == (cad_dir / "enclosure.step").resolve()
    assert guard.resolve_input("enclosure.step") == (cad_dir / "enclosure.step").resolve()

    pcb_step = kicad_dir / "board.step"
    assert guard.resolve_input(str(pcb_step)) == pcb_step.resolve()
    with pytest.raises(PathSecurityError, match="Write access denied"):
        guard.resolve_output(str(pcb_step))

    secret_file = outside_dir / "secret.txt"
    with pytest.raises(PathSecurityError, match="Read access denied"):
        guard.resolve_input(str(secret_file))
    with pytest.raises(PathSecurityError, match="Write access denied"):
        guard.resolve_output(str(secret_file))


def test_nested_read_only_root_takes_precedence_over_parent_write_root(tmp_path: Path) -> None:
    share_dir = tmp_path / "share"
    cad_dir = share_dir / "cad"
    kicad_dir = share_dir / "kicad"
    cad_dir.mkdir(parents=True)
    kicad_dir.mkdir(parents=True)

    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[share_dir],
        allowed_read_roots=[kicad_dir],
    )

    assert guard.resolve_output(str(cad_dir / "ok.step")) == (cad_dir / "ok.step").resolve()
    assert guard.resolve_input(str(kicad_dir / "board.step")) == (kicad_dir / "board.step").resolve()
    with pytest.raises(PathSecurityError, match="read-only roots"):
        guard.resolve_output(str(kicad_dir / "overwrite.step"))


def test_nested_write_root_under_parent_read_only_root_and_identical_root_tie(tmp_path: Path) -> None:
    share_dir = tmp_path / "share"
    cad_dir = share_dir / "cad"
    kicad_dir = share_dir / "kicad"
    cad_dir.mkdir(parents=True)
    kicad_dir.mkdir(parents=True)

    # More specific RW (/share/cad) under broader RO (/share) allows writes inside /share/cad only
    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        allowed_read_roots=[share_dir],
    )
    assert guard.resolve_output("enclosure.step") == (cad_dir / "enclosure.step").resolve()
    assert guard.resolve_input(str(kicad_dir / "board.step")) == (kicad_dir / "board.step").resolve()
    with pytest.raises(PathSecurityError, match="read-only roots"):
        guard.resolve_output(str(kicad_dir / "board.step"))
    with pytest.raises(PathSecurityError, match="read-only roots"):
        guard.resolve_output(str(share_dir / "root.step"))

    # Identical canonical RW and RO root fails closed (read-only wins on tie), including after round-trip
    tied = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir, kicad_dir],
        allowed_read_roots=[kicad_dir],
    )
    for g in (tied, WorkspacePathGuard.from_policy_dict(tied.to_policy_dict())):
        assert g.resolve_input(str(kicad_dir / "board.step")) == (kicad_dir / "board.step").resolve()
        with pytest.raises(PathSecurityError, match="read-only roots"):
            g.resolve_output(str(kicad_dir / "board.step"))


def test_traversal_symlink_and_null_byte_blocked(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    outside_dir = tmp_path / "outside"
    cad_dir.mkdir()
    outside_dir.mkdir()
    secret = outside_dir / "secret.step"
    secret.write_text("secret", encoding="utf-8")
    escape_link = cad_dir / "escape.step"
    escape_link.symlink_to(secret)

    guard = WorkspacePathGuard(workspace_root=cad_dir, allowed_write_roots=[cad_dir])

    with pytest.raises(PathSecurityError):
        guard.resolve_input("../outside/secret.step")
    with pytest.raises(PathSecurityError):
        guard.resolve_input(str(escape_link))
    with pytest.raises(PathSecurityError):
        guard.resolve_output(str(escape_link))
    with pytest.raises(PathSecurityError, match="Empty path"):
        guard.resolve_input("   ")
    with pytest.raises(PathSecurityError, match="Null byte"):
        guard.resolve_input("part\x00.step")


def test_path_aliases_longest_prefix_first(tmp_path: Path) -> None:
    base = tmp_path / "base"
    nested = tmp_path / "nested"
    base.mkdir()
    nested.mkdir()

    guard = WorkspacePathGuard(
        workspace_root=base,
        allowed_write_roots=[base, nested],
        path_aliases=[
            PathAlias.model_validate({"from": "/config", "to": str(base)}),
            PathAlias.model_validate({"from": "/config/projects", "to": str(nested)}),
        ],
    )

    assert guard.resolve_input("/config/projects/bracket.step") == (nested / "bracket.step").resolve()
    assert guard.resolve_input("/config/other.step") == (base / "other.step").resolve()


def test_read_only_mode_blocks_all_writes(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    cad_dir.mkdir()
    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        read_only=True,
    )

    assert guard.resolve_input("part.step") == (cad_dir / "part.step").resolve()
    with pytest.raises(ReadOnlyPolicyError):
        guard.resolve_output("part.step")


def test_policy_round_trip(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    kicad_dir = tmp_path / "kicad"
    cad_dir.mkdir()
    kicad_dir.mkdir()

    original = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
        path_aliases=[PathAlias.model_validate({"from": "/client/cad", "to": str(cad_dir)})],
        read_only=False,
    )
    restored = WorkspacePathGuard.from_policy_dict(original.to_policy_dict())
    assert restored.resolve_output("/client/cad/out.stl") == (cad_dir / "out.stl").resolve()
    assert restored.resolve_input(str(kicad_dir / "pcb.step")) == (kicad_dir / "pcb.step").resolve()
    with pytest.raises(PathSecurityError):
        restored.resolve_output(str(kicad_dir / "pcb.step"))


def test_gateway_refuses_empty_token_by_default() -> None:
    async def noop(scope, receive, send):
        return None

    async def health():
        return {"status": "ok"}

    with pytest.raises(ValueError, match="Bearer token must be non-empty"):
        CadMcpGatewayApp(mcp_app=noop, bearer_token="   ", health_provider=health)


@pytest.mark.asyncio
async def test_gateway_asgi_auth_non_ascii_and_scopes() -> None:
    seen_scopes: list[str] = []

    async def dummy_mcp_app(scope, receive, send):
        seen_scopes.append(scope["type"])
        if scope["type"] == "lifespan":
            return
        body = b'{"ok":true}'
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def health():
        return {"status": "ok", "service": "cad-headless-mcp"}

    app = CadMcpGatewayApp(
        mcp_app=dummy_mcp_app,
        bearer_token="super-secret-test-token",
        health_provider=health,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

        resp = await client.post("/mcp", json={})
        assert resp.status_code == 401

        resp = await client.post("/mcp", headers={"Authorization": "Basic abc"}, json={})
        assert resp.status_code == 401

        resp = await client.post("/mcp", headers={"Authorization": "Bearer wrong"}, json={})
        assert resp.status_code == 403

        resp = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer super-secret-test-token"},
            json={},
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True}

    # Non-ASCII bearer bytes must return 403, never raise TypeError (HTTP 500)
    sent_events: list[dict] = []

    async def capture_send(event):
        sent_events.append(event)

    await app(
        {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "headers": [(b"authorization", b"Bearer \xff\xfe\xc3\xa9")],
        },
        None,
        capture_send,
    )
    assert sent_events[0]["status"] == 403

    # Websocket scopes are rejected with policy violation (1008) rather than forwarded unauthenticated
    ws_events: list[dict] = []

    async def capture_ws(event):
        ws_events.append(event)

    await app({"type": "websocket", "path": "/mcp"}, None, capture_ws)
    assert ws_events == [{"type": "websocket.close", "code": 1008}]
    assert "websocket" not in seen_scopes

    # Lifespan events pass through cleanly to upstream ASGI app
    await app({"type": "lifespan"}, None, None)
    assert "lifespan" in seen_scopes
