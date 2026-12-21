"""Unit and subprocess tests for fail-closed cross-process path policy patching."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from cad_mcp_app import path_policy
from cad_mcp_app.path_policy import (
    POLICY_ENV_VAR,
    export_policy_env,
    get_active_guard,
    install_path_policy,
    install_path_policy_from_env,
)
from cad_mcp_app.security import PathSecurityError, ReadOnlyPolicyError, WorkspacePathGuard


@pytest.fixture(autouse=True)
def _isolate_path_policy_state():
    """Preserve and restore policy env var, cwd, and active guard across tests."""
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


def test_install_path_policy_patches_module_and_reads_writes(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    kicad_dir = tmp_path / "kicad"
    cad_dir.mkdir()
    kicad_dir.mkdir()

    fake_paths = types.SimpleNamespace(
        safe_input_path=lambda p: p,
        safe_output_path=lambda p: p,
        _safe_path=lambda p, k: p,
    )
    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        allowed_read_roots=[kicad_dir],
    )

    assert install_path_policy(guard, paths_module=fake_paths, guard_build123d_io=False) is True
    assert get_active_guard() is guard

    assert fake_paths.safe_input_path(str(kicad_dir / "board.step")) == str(
        (kicad_dir / "board.step").resolve()
    )
    assert fake_paths.safe_output_path("box.step") == str((cad_dir / "box.step").resolve())

    with pytest.raises(PathSecurityError):
        fake_paths.safe_output_path(str(kicad_dir / "overwrite.step"))

    assert fake_paths._safe_path(str(kicad_dir / "board.step"), "read") == str(
        (kicad_dir / "board.step").resolve()
    )
    with pytest.raises(PathSecurityError):
        fake_paths._safe_path(str(kicad_dir / "board.step"), "write")


def test_install_path_policy_fails_closed_on_missing_attributes(tmp_path: Path) -> None:
    cad_dir = tmp_path / "cad"
    cad_dir.mkdir()
    path_policy._active_guard = None

    broken_paths = types.SimpleNamespace(safe_input_path=lambda p: p)
    guard = WorkspacePathGuard(workspace_root=cad_dir, allowed_write_roots=[cad_dir])

    with pytest.raises(RuntimeError, match="missing expected attributes"):
        install_path_policy(guard, paths_module=broken_paths, guard_build123d_io=False)
    assert get_active_guard() is None


def test_export_and_env_reload_respects_read_only(tmp_path: Path, monkeypatch) -> None:
    pytest.importorskip("build123d_mcp")

    cad_dir = tmp_path / "cad"
    cad_dir.mkdir()
    guard = WorkspacePathGuard(
        workspace_root=cad_dir,
        allowed_write_roots=[cad_dir],
        read_only=True,
    )

    encoded = export_policy_env(guard)
    assert "workspace_root" in encoded
    monkeypatch.setenv(POLICY_ENV_VAR, encoded)

    assert install_path_policy_from_env() is True
    active = get_active_guard()
    assert active is not None
    assert active.read_only is True
    with pytest.raises(ReadOnlyPolicyError):
        active.resolve_output("blocked.stl")


def test_sitecustomize_hook_fails_closed_in_subprocess(tmp_path: Path) -> None:
    """Verify the real sitecustomize hook exits non-zero if policy JSON is invalid."""
    hook_src = Path(__file__).resolve().parents[1] / "src" / "cad_mcp_app" / "sitecustomize_hook.py"
    site_dir = tmp_path / "site_hook"
    site_dir.mkdir()
    shutil.copy(hook_src, site_dir / "sitecustomize.py")

    src_dir = Path(__file__).resolve().parents[1] / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{src_dir}"
    env[POLICY_ENV_VAR] = "{not-valid-json"

    proc = subprocess.run(
        [sys.executable, "-c", "print('should-not-run')"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "should-not-run" not in proc.stdout
    assert "FATAL" in proc.stderr


def test_resolve_literal_os_path_preserves_symlink_before_parent_traversal(tmp_path: Path) -> None:
    """Verify _resolve_literal_os_path resolves directory symlinks before '..' like the OS kernel."""
    cad_dir = tmp_path / "cad"
    outside_parent = tmp_path / "outside"
    outside_child = outside_parent / "child"
    cad_dir.mkdir()
    outside_child.mkdir(parents=True)
    link_dir = cad_dir / "link_to_child"
    link_dir.symlink_to(outside_child)

    # POSIX kernel resolves link_to_child -> outside/child, then '..' -> outside/
    resolved = path_policy._resolve_literal_os_path(str(link_dir / ".." / "secret.txt"))
    assert resolved == (outside_parent / "secret.txt").resolve()


def test_run_sh_preserves_inherited_tmpdir_and_regenerates_whitespace_token(tmp_path: Path) -> None:
    """Execute the real production run.sh to verify TMPDIR cleanup safety and token provisioning."""
    if not shutil.which("bash") or not shutil.which("jq"):
        pytest.skip("bash and jq are required to execute run.sh")
    run_sh = Path(__file__).resolve().parents[1] / "run.sh"
    shared_tmp = tmp_path / "shared_tmp"
    shared_tmp.mkdir()
    unrelated = shared_tmp / "keep_me.txt"
    unrelated.write_text("do-not-delete", encoding="utf-8")
    old_ts = unrelated.stat().st_mtime - 3 * 86400
    os.utime(unrelated, (old_ts, old_ts))

    stale_app_dir = shared_tmp / "cad-mcp"
    stale_app_dir.mkdir()
    stale_file = stale_app_dir / "old_render.png"
    stale_file.write_text("stale", encoding="utf-8")
    os.utime(stale_file, (old_ts, old_ts))

    stale_b123d_dir = stale_app_dir / "b123d_tess_old"
    stale_b123d_dir.mkdir()
    (stale_b123d_dir / "s0.brep").write_text("stale", encoding="utf-8")
    os.utime(stale_b123d_dir, (old_ts, old_ts))

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    ws_dir = tmp_path / "workspace"
    options_file = data_dir / "options.json"
    options_file.write_text(
        f'{{"workspace_root": "{ws_dir}", "bearer_token": ""}}',
        encoding="utf-8",
    )
    token_file = data_dir / "bearer_token.txt"
    token_file.write_text("   \n\t  ", encoding="utf-8")
    os.chmod(token_file, 0o644)

    env = os.environ.copy()
    env["TMPDIR"] = str(shared_tmp)
    env["XDG_CONFIG_HOME"] = str(data_dir / "cfg")
    env["XDG_CACHE_HOME"] = str(data_dir / "cache")
    env["XDG_DATA_HOME"] = str(data_dir / "xdg")
    env["CAD_MCP_OPTIONS_FILE"] = str(options_file)
    env["CAD_MCP_TOKEN_FILE"] = str(token_file)
    env["CAD_MCP_PYTHON"] = sys.executable
    env["CAD_MCP_RUN_SH_NO_EXEC"] = "1"

    proc = subprocess.run([str(run_sh)], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"run.sh failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert unrelated.exists(), "Unrelated file in inherited TMPDIR was deleted by run.sh!"
    assert not stale_file.exists(), "Stale file inside TMPDIR/cad-mcp was not cleaned by run.sh!"
    assert not stale_b123d_dir.exists(), "Stale b123d_* dir inside TMPDIR/cad-mcp was not cleaned!"
    assert ws_dir.is_dir(), "workspace_root was not created by run.sh!"

    new_token = token_file.read_text(encoding="utf-8").strip()
    assert len(new_token) == 64
    assert (token_file.stat().st_mode & 0o777) == 0o600
    assert new_token[:6] not in proc.stdout

    # Second run preserves existing valid token and tightens world-readable permissions back to 0600
    os.chmod(token_file, 0o644)
    proc2 = subprocess.run([str(run_sh)], env=env, capture_output=True, text=True, check=False)
    assert proc2.returncode == 0, proc2.stderr
    assert token_file.read_text(encoding="utf-8").strip() == new_token
    assert (token_file.stat().st_mode & 0o777) == 0o600

