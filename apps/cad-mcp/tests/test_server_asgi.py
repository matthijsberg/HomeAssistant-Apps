"""Integration tests for ASGI server creation, /health, workspace info, and real worker jail."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from cad_mcp_app import __version__, path_policy
from cad_mcp_app.config import AppConfig
from cad_mcp_app.path_policy import POLICY_ENV_VAR, export_policy_env
from cad_mcp_app.security import WorkspacePathGuard
from cad_mcp_app.server import (
    _build_allowed_hosts_and_origins,
    _build_workspace_info_payload,
    create_asgi_app,
)


@pytest.fixture(autouse=True)
def _isolate_env_state():
    prev_guard = path_policy._active_guard
    prev_env = os.environ.get(POLICY_ENV_VAR)
    prev_cwd = os.getcwd()
    os.environ.pop(POLICY_ENV_VAR, None)
    try:
        yield
    finally:
        path_policy._active_guard = prev_guard
        if prev_env is None:
            os.environ.pop(POLICY_ENV_VAR, None)
        else:
            os.environ[POLICY_ENV_VAR] = prev_env
        os.chdir(prev_cwd)


@pytest.mark.asyncio
async def test_health_endpoint_is_minimal_and_mcp_requires_auth(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    kicad_dir = tmp_path / "kicad"
    cad_dir.mkdir()
    kicad_dir.mkdir()

    async def stub_mcp(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"jsonrpc":"2.0"}'})

    cfg = AppConfig(
        workspace_root=cad_dir,
        allowed_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
        bearer_token="test-token-123",
        read_only=False,
        max_sessions=2,
    )
    app = create_asgi_app(config=cfg, upstream_mcp_app=stub_mcp)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["service"] == "cad-headless-mcp"
        assert data["version"] == __version__
        assert data["max_sessions"] == 2
        assert data["auth_enabled"] is True
        # Unauthenticated /health must not disclose internal filesystem paths
        assert "workspace_root" not in data
        assert "allowed_write_roots" not in data
        assert "allowed_read_roots" not in data

        unauth = await client.post("/mcp", json={})
        assert unauth.status_code == 401

        auth = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer test-token-123"},
            json={},
        )
        assert auth.status_code == 200


def test_create_asgi_app_refuses_empty_token(tmp_path: Path) -> None:
    cfg = AppConfig(workspace_root=tmp_path, allowed_roots=[tmp_path], bearer_token="")
    with pytest.raises(RuntimeError, match="Refusing to start CAD Headless MCP without a Bearer token"):
        create_asgi_app(config=cfg, upstream_mcp_app=lambda s, r, sd: None)


def test_allowed_hosts_includes_dynamic_hostname(monkeypatch) -> None:
    monkeypatch.setenv("HOSTNAME", "a1b2c3d4-cad-mcp")
    hosts, origins = _build_allowed_hosts_and_origins(["custom.lan:8000"])
    assert "local-cad-mcp" in hosts
    assert "a1b2c3d4-cad-mcp" in hosts
    assert "a1b2c3d4-cad-mcp:*" in hosts
    assert "custom.lan:8000" in hosts
    assert "http://a1b2c3d4-cad-mcp:*" in origins
    assert "http://custom.lan:8000" in origins
    assert "https://custom.lan:8000" in origins


def test_workspace_info_filters_hidden_broken_and_escaping_symlinks(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    kicad_dir = tmp_path / "kicad"
    outside_dir = tmp_path / "outside"
    cad_dir.mkdir()
    kicad_dir.mkdir()
    outside_dir.mkdir()

    (cad_dir / "housing.step").write_text("STEP", encoding="utf-8")
    (cad_dir / "notes.txt").write_text("ignored", encoding="utf-8")
    (cad_dir / ".hidden.step").write_text("ignored", encoding="utf-8")
    (cad_dir / "subproject").mkdir()
    (cad_dir / "broken.step").symlink_to(cad_dir / "does_not_exist.step")
    outside_secret = outside_dir / "secret.step"
    outside_secret.write_text("SECRET", encoding="utf-8")
    (cad_dir / "escape.step").symlink_to(outside_secret)
    (kicad_dir / "pcb.step").write_text("PCB-STEP", encoding="utf-8")

    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
    )

    info = _build_workspace_info_payload(guard)
    names = [e["name"] for e in info["entries"]]
    assert names == ["subproject", "housing.step"]

    kicad_info = _build_workspace_info_payload(guard, subdir=str(kicad_dir))
    assert [e["name"] for e in kicad_info["entries"]] == ["pcb.step"]


@pytest.mark.asyncio
async def test_real_upstream_build123d_wiring_and_worker_enforcement(tmp_path: Path) -> None:
    """Verify real build123d-mcp wiring, tool surface, and WorkerSession path + execute() jailing."""
    pytest.importorskip("build123d_mcp")

    cad_dir = tmp_path / "cad"
    kicad_dir = tmp_path / "kicad"
    cad_dir.mkdir()
    kicad_dir.mkdir()

    cfg = AppConfig(
        workspace_root=cad_dir,
        allowed_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
        bearer_token="real-wiring-token",
        max_sessions=1,
        memory_limit_mb=0,
        cpu_limit_seconds=0,
    )
    app = create_asgi_app(config=cfg)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["build123d_mcp_version"] != "unavailable"
        assert data["build123d_version"] != "unavailable"
        assert isinstance(data["tool_count"], int) and data["tool_count"] > 15

    from build123d_mcp import server as b123d_server
    from build123d_mcp.tools import _paths

    tool_names = {t.name for t in await b123d_server.mcp.list_tools()}
    assert {
        "execute",
        "measure",
        "validate",
        "import_cad_file",
        "export",
        "cad_workspace_info",
        "audit_fdm_printability",
        "check_swept_interference",
        "check_tolerance_stackup",
        "run_mechanical_verification",
    } <= tool_names
    assert "install_skill" not in tool_names

    # Verify explicit None limits on configured WorkerSession when 0
    assert b123d_server._session._memory_limit_mb is None
    assert b123d_server._session._cpu_limit_s is None

    # Verify parent _paths policy
    assert _paths.safe_input_path(str(kicad_dir / "board.step")) == str(
        (kicad_dir / "board.step").resolve()
    )
    with pytest.raises(ValueError, match="Write access denied"):
        _paths.safe_output_path(str(kicad_dir / "board.step"))

    # Verify the 4 verification tools are registered as non-blocking async coroutines
    for v_name in (
        "audit_fdm_printability",
        "check_swept_interference",
        "check_tolerance_stackup",
        "run_mechanical_verification",
    ):
        reg_tool = b123d_server.mcp._tool_manager.get_tool(v_name)
        assert reg_tool is not None and reg_tool.is_async is True, f"{v_name} must be async"

    # Verify real MCP tool dispatch + path jailing for verification tools
    import json

    import build123d as b123d

    sample_stl = cad_dir / "mcp_dispatch_box.stl"
    b123d.export_stl(
        b123d.Box(20, 20, 10, align=(b123d.Align.CENTER, b123d.Align.CENTER, b123d.Align.MIN)),
        str(sample_stl),
    )
    mcp_out = await b123d_server.mcp.call_tool(
        "audit_fdm_printability",
        {"path": "mcp_dispatch_box.stl", "profile": "petg_hf"},
    )
    parsed_mcp = json.loads(mcp_out.content[0].text)
    assert parsed_mcp["status"] == "pass", parsed_mcp

    # Path jailing: outside allowed roots MUST be rejected before spawning verification worker
    with pytest.raises(Exception) as exc1:
        await b123d_server.mcp.call_tool(
            "audit_fdm_printability",
            {"path": "/etc/passwd", "profile": "petg_hf"},
        )
    assert "Read access denied" in str(exc1.value.__cause__ or exc1.value)
    with pytest.raises(Exception) as exc2:
        await b123d_server.mcp.call_tool(
            "run_mechanical_verification",
            {"parts": [{"path": "/etc/passwd"}]},
        )
    assert "Read access denied" in str(exc2.value.__cause__ or exc2.value)

    # Regression OpenAI R3-04: Cancellation must NOT release the 2-worker verification cap early!
    import asyncio
    import threading
    from unittest.mock import patch as mock_patch

    started_events = [threading.Event(), threading.Event(), threading.Event()]
    release_event = threading.Event()
    active_lock = threading.Lock()
    call_counter = 0
    max_active = 0
    current_active = 0

    def _blocking_verify(op: str, payload: dict, timeout_s: float, mem_mb: int) -> dict:
        nonlocal call_counter, max_active, current_active
        with active_lock:
            idx = call_counter
            call_counter += 1
            current_active += 1
            if current_active > max_active:
                max_active = current_active
        started_events[idx].set()
        release_event.wait(timeout=10.0)
        with active_lock:
            current_active -= 1
        return {"gate": "fdm_printability", "status": "pass", "findings": [], "metrics": {}}

    with mock_patch("cad_mcp_app.server.run_verification_op", side_effect=_blocking_verify):
        t1 = asyncio.create_task(
            b123d_server.mcp.call_tool("audit_fdm_printability", {"path": "mcp_dispatch_box.stl"})
        )
        t2 = asyncio.create_task(
            b123d_server.mcp.call_tool("audit_fdm_printability", {"path": "mcp_dispatch_box.stl"})
        )
        await asyncio.to_thread(started_events[0].wait, 5.0)
        await asyncio.to_thread(started_events[1].wait, 5.0)
        assert started_events[0].is_set() and started_events[1].is_set()

        # Cancel caller 1 while its worker thread is still blocked; start caller 3
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1

        t3 = asyncio.create_task(
            b123d_server.mcp.call_tool("audit_fdm_printability", {"path": "mcp_dispatch_box.stl"})
        )
        await asyncio.sleep(0.15)
        # Worker 3 MUST NOT have started while workers 1 & 2 still hold both executor threads!
        assert not started_events[2].is_set()
        assert max_active == 2

        release_event.set()
        await asyncio.gather(t2, t3)
        assert started_events[2].is_set()
        assert max_active == 2

    # Verify real spawned WorkerSession enforces path policy via sitecustomize_hook.py,
    # including blocking direct build123d export_step / Mesher.write inside execute()!
    hook_src = Path(__file__).resolve().parents[1] / "src" / "cad_mcp_app" / "sitecustomize_hook.py"
    site_dir = tmp_path / "site_hook"
    site_dir.mkdir()
    shutil.copy(hook_src, site_dir / "sitecustomize.py")
    src_dir = Path(__file__).resolve().parents[1] / "src"

    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
    )
    policy_json = export_policy_env(guard)

    probe_code = f"""
import os
from pathlib import Path
from build123d_mcp.worker import WorkerSession

cad_dir = Path({str(cad_dir)!r})
kicad_dir = Path({str(kicad_dir)!r})
ws = WorkerSession(exec_timeout=60, memory_limit_mb=None, cpu_limit_s=None)
try:
    # 1. Build a box and export to writable cad_dir
    out = ws.execute("from build123d import Box\\nshow(Box(10, 10, 5), 'b')")
    assert "Registered 'b'" in out, out
    exp_ok = ws.export_file(str(cad_dir / "ok"), "step", "b")
    assert (cad_dir / "ok.step").exists(), exp_ok

    # 2. Copy STEP into read-only kicad_dir and verify import succeeds inside worker
    import shutil
    shutil.copy(cad_dir / "ok.step", kicad_dir / "pcb.step")
    imp_ok = ws.import_cad_file(str(kicad_dir / "pcb.step"), "pcb")
    assert "pcb" in imp_ok, imp_ok

    # 3. MCP export tool write to read-only kicad_dir MUST fail inside worker
    try:
        ws.export_file(str(kicad_dir / "denied"), "step", "b")
        raise AssertionError("MCP export to read-only kicad_dir unexpectedly succeeded")
    except Exception as exc:
        assert "Write access denied" in str(exc), str(exc)

    # 4. Direct build123d.export_step inside execute() to read-only kicad_dir MUST fail!
    bypass1 = ws.execute(f"from build123d import Box, export_step\\nexport_step(Box(1,1,1), '{{kicad_dir / 'pwn.step'}}')")
    assert "Write access denied" in bypass1, bypass1
    assert not (kicad_dir / "pwn.step").exists()

    # 5. Direct Mesher().write() inside execute() to read-only kicad_dir MUST fail!
    bypass2 = ws.execute(f"from build123d import Box, Mesher\\nm = Mesher(); m.add_shape(Box(1,1,1)); m.write('{{kicad_dir / 'pwn.stl'}}')")
    assert "Write access denied" in bypass2, bypass2
    assert not (kicad_dir / "pwn.stl").exists()

    # 6. export_to_pcbway inside execute() MUST be blocked!
    bypass3 = ws.execute("from build123d import Box, export_to_pcbway\\nexport_to_pcbway(Box(1,1,1))")
    assert "disabled" in bypass3, bypass3

    # 7. Direct export_step to TMPDIR inside execute() MUST ALSO be blocked!
    import tempfile
    tmp_pwn = os.path.join(tempfile.gettempdir(), "cad_mcp_user_pwn.step")
    bypass4 = ws.execute(f"from build123d import Box, export_step\\nexport_step(Box(1,1,1), '{{tmp_pwn}}')")
    assert "Write access denied" in bypass4, bypass4
    assert not os.path.exists(tmp_pwn)

    # 8. Escape-route assertions: __wrapped__ absent & blocked, OCP STEPControl blocked,
    #    numpy.save / numpy.loadtxt outside roots blocked by PEP 578 audit hook!
    import build123d
    assert not hasattr(build123d.export_step, "__wrapped__")
    assert not hasattr(build123d.export_step, "__cad_mcp_orig__")

    esc_dunder = ws.execute("from build123d import export_step\\nexport_step.__wrapped__")
    assert "not allowed" in esc_dunder, esc_dunder

    esc_ocp = ws.execute("from OCP.STEPControl import STEPControl_Writer")
    assert "not allowed" in esc_ocp, esc_ocp

    esc_np_save = ws.execute(f"import numpy as np\\nnp.save('{{kicad_dir / 'pwn.npy'}}', np.array([1, 2]))")
    assert "Write access denied" in esc_np_save, esc_np_save
    assert not (kicad_dir / "pwn.npy").exists()

    esc_np_read = ws.execute("import numpy as np\\nnp.loadtxt('/etc/hostname', dtype=str)")
    assert "Read access denied" in esc_np_read, esc_np_read

    # 9. execute_file() ALSO runs under _in_user_execute so TMPDIR write is blocked!
    import hashlib
    bad_script = cad_dir / "bad_tmp_write.py"
    bad_code = f"from build123d import Box, export_step\\nexport_step(Box(1,1,1), '{{tmp_pwn}}')\\nshow(Box(1,1,1), 'x')\\n"
    bad_script.write_text(bad_code, encoding="utf-8")
    ef_res = ws.execute_file(
        code=bad_code,
        source_path=str(bad_script),
        source_sha256=hashlib.sha256(bad_code.encode("utf-8")).hexdigest(),
    )
    assert "Write access denied" in ef_res, ef_res
    assert not os.path.exists(tmp_pwn)

    # 10. Internal validate() (spawns _gate_subprocess using TMPDIR) MUST still pass!
    val_out = ws.validate("b")
    assert '"passes_gate": true' in val_out, val_out
finally:
    ws.close()
print("WORKER_ENFORCEMENT_OK")
"""

    env = os.environ.copy()
    env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{src_dir}"
    env[POLICY_ENV_VAR] = policy_json

    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"Worker enforcement failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "WORKER_ENFORCEMENT_OK" in proc.stdout
