"""Regression tests for fork-specific behaviour (see knowledge/ for the contracts)."""

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ADDON = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ADDON))

import ha_mcp_config  # noqa: E402
import ha_platform_config  # noqa: E402
import ha_sensor_reporter  # noqa: E402


def _bash(script: str, home: Path) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)


# ── config helpers ──────────────────────────────────────────────────────
CONFIG = textwrap.dedent("""\
    # my model choice
    model: gemini-flash   # keep this
    platforms:
      telegram:
        enabled: true
    mcp_servers:
      other: {command: foo}
    """)


def test_mcp_block_is_pinned_without_tls_bypass_and_private(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG)
    ha_mcp_config.configure_ha_mcp(str(cfg), "http://supervisor/core", "TOKEN", "")
    text = cfg.read_text()
    assert "@orellbuehler/homeassistant-mcp@" in text
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in text
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    assert "other" in text


def test_config_helpers_are_idempotent(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG)
    for _ in range(2):
        ha_mcp_config.configure_ha_mcp(str(cfg), "http://supervisor/core", "TOKEN", "")
        ha_platform_config.disable_secondary_platforms(str(cfg))
    first = cfg.read_bytes()
    ha_mcp_config.configure_ha_mcp(str(cfg), "http://supervisor/core", "TOKEN", "")
    ha_platform_config.disable_secondary_platforms(str(cfg))
    assert cfg.read_bytes() == first


def test_comments_survive_when_ruamel_is_available(tmp_path):
    pytest.importorskip("ruamel.yaml")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG)
    ha_mcp_config.configure_ha_mcp(str(cfg), "http://supervisor/core", "TOKEN", "")
    ha_platform_config.disable_secondary_platforms(str(cfg))
    assert "# my model choice" in cfg.read_text()
    assert "# keep this" in cfg.read_text()


def test_unparseable_config_is_never_overwritten(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("bad: [\n")
    ha_mcp_config.configure_ha_mcp(str(cfg), "http://supervisor/core", "TOKEN", "")
    assert cfg.read_text() == "bad: [\n"


# ── port slots ──────────────────────────────────────────────────────────
def _slots(home: Path, names: str) -> str:
    script = f"""
        source {ADDON}/profile-init.sh
        PROFILE_NAMES=({names})
        assign_port_slots || exit $?
        for i in "${{!PROFILE_NAMES[@]}}"; do printf '%s=%s ' "${{PROFILE_NAMES[$i]}}" "${{PROFILE_PORT_SLOTS[i]}}"; done
    """
    result = _bash(script, home)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_port_slots_follow_names_not_order(tmp_path):
    assert _slots(tmp_path, "alice bob carol") == "alice=0 bob=1 carol=2"
    assert _slots(tmp_path, "carol alice bob") == "carol=2 alice=0 bob=1"
    assert _slots(tmp_path, "alice carol") == "alice=0 carol=2"
    assert _slots(tmp_path, "alice carol Guest") == "alice=0 carol=2 Guest=3"
    assert _slots(tmp_path, "alice bob carol Guest") == "alice=0 bob=1 carol=2 Guest=3"


# ── backups ─────────────────────────────────────────────────────────────
@pytest.mark.skipif(
    shutil.which("tar") is None
    or "GNU" not in subprocess.run(["tar", "--version"], capture_output=True, text=True).stdout,
    reason="add-on image uses GNU tar",
)
def test_backup_snapshots_wal_databases(tmp_path):
    home = tmp_path / "home"
    (home / "sub").mkdir(parents=True)
    (home / "notes.md").write_text("hi")
    (home / "fake.db").write_text("not sqlite")
    writer = sqlite3.connect(home / "state.db")
    writer.execute("pragma journal_mode=wal")
    writer.execute("pragma wal_autocheckpoint=0")
    writer.execute("create table t(x)")
    writer.executemany("insert into t values (?)", [(i,) for i in range(500)])
    writer.commit()  # rows live only in the WAL while the writer stays open

    script = f"""
        source {ADDON}/backup-setup.sh
        BACKUP_ROOT={tmp_path}/backup
        PROFILE_HOMES=({home}); PROFILE_NAMES=(tester)
        create_profile_backup 0
    """
    result = _bash(script, tmp_path)
    writer.close()
    assert result.returncode == 0, result.stderr + result.stdout

    archives = list((tmp_path / "backup" / "tester").glob("hermes-backup-tester-*.tar.gz"))
    assert len(archives) == 1
    assert not list((tmp_path / "backup" / "tester").glob(".work.*"))
    out = tmp_path / "out"
    out.mkdir()
    members = subprocess.run(
        ["tar", "-tzf", str(archives[0])], check=True, capture_output=True, text=True
    ).stdout.split()
    assert "./state.db" in members
    assert not any(m.endswith(("-wal", "-shm")) for m in members)
    subprocess.run(["tar", "-xzf", str(archives[0]), "-C", str(out)], check=True)
    restored = sqlite3.connect(out / "state.db")
    assert restored.execute("select count(*) from t").fetchone()[0] == 500
    assert restored.execute("pragma integrity_check").fetchone()[0] == "ok"
    assert (out / "fake.db").read_text() == "not sqlite"


# ── sensors ─────────────────────────────────────────────────────────────
def test_sensor_detects_gateway_by_working_directory(tmp_path):
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", "/x/gateway-launcher.py", "gateway", "run"],
        cwd=tmp_path,
    )
    try:
        import time
        time.sleep(0.5)
        assert ha_sensor_reporter.gateway_running(str(tmp_path))
        assert not ha_sensor_reporter.gateway_running(str(tmp_path / "elsewhere"))
    finally:
        proc.kill()
        proc.wait()


# ── version source ──────────────────────────────────────────────────────
def test_version_comes_from_env_then_manifest(tmp_path):
    head = (ADDON / "run.sh").read_text().splitlines()
    start = next(i for i, l in enumerate(head) if l.startswith("# Single source of truth"))
    end = next(i for i, l in enumerate(head) if l.startswith('ADDON_VERSION="${ADDON_VERSION:-unknown}"'))
    snippet = "\n".join(["#!/bin/bash", "set -euo pipefail", *head[start:end + 1], 'echo "$ADDON_VERSION"'])
    script = tmp_path / "run.sh"
    script.write_text(snippet)
    shutil.copy(ADDON / "config.yaml", tmp_path / "config.yaml")
    env = {"PATH": "/usr/bin:/bin"}
    manifest = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert manifest.stdout.strip() == __import__("yaml").safe_load(open(ADDON / "config.yaml"))["version"]
    override = subprocess.run(["bash", str(script)], env={**env, "ADDON_VERSION": "9.9.9"}, capture_output=True, text=True)
    assert override.stdout.strip() == "9.9.9"
    (tmp_path / "config.yaml").unlink()
    missing = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert missing.returncode == 0 and missing.stdout.strip() == "unknown"


# ── HA user auto-sync ───────────────────────────────────────────────────
def test_ha_user_sync_standalone_idempotent_and_fail_closed(tmp_path):
    """sync_ha_users must work under set -u, send the real token, be idempotent, and fail closed on empty API."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    auth_log = tmp_path / "auth_headers.log"
    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        f"#!/bin/bash\n"
        f"printf '%s\\n' \"$*\" >> {auth_log}\n"
        f"if [ \"${{MOCK_HA_EMPTY:-false}}\" = \"true\" ]; then\n"
        f"  printf '[]'\n"
        f"else\n"
        f"  printf '[{{\"entity_id\":\"person.alice\",\"attributes\":{{\"user_id\":\"u1\",\"friendly_name\":\"Alice\"}}}}]'\n"
        f"fi\n"
    )
    fake_curl.chmod(0o755)
    opts = tmp_path / "options.json"
    opts.write_text('{"auto_sync_ha_users": true, "profiles": []}')
    home = tmp_path / "home"
    home.mkdir()

    # 1. Fail-closed when HA returns no users (empty list leaves PROFILE_DIRS untouched)
    env_empty = {
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "HOME": str(home),
        "OPTIONS_FILE": str(opts),
        "HASS_URL": "http://supervisor/core",
        "HASS_TOKEN": "test-secret-token",
        "MOCK_HA_EMPTY": "true",
    }
    res_empty = subprocess.run(
        [
            "bash",
            "-euo",
            "pipefail",
            "-c",
            f'source "{ADDON}/profile-init.sh"; source "{ADDON}/ha-user-sync.sh"; PROFILE_DIRS=(".hermes"); sync_ha_users; printf "\\nRESULT=%s\\n" "${{PROFILE_DIRS[*]}}"',
        ],
        env=env_empty,
        capture_output=True,
        text=True,
    )
    assert res_empty.returncode == 0, res_empty.stderr
    assert res_empty.stdout.strip().splitlines()[-1] == "RESULT=.hermes"
    assert "Authorization: Bearer test-secret-token" in auth_log.read_text()

    # 2. Explicit profiles_from_list=false promotes first discovered user; repeated calls are idempotent
    env_ok = {**env_empty, "MOCK_HA_EMPTY": "false"}
    res_ok = subprocess.run(
        [
            "bash",
            "-euo",
            "pipefail",
            "-c",
            f'source "{ADDON}/profile-init.sh"; source "{ADDON}/ha-user-sync.sh"; PROFILE_DIRS=(".hermes"); sync_ha_users false; sync_ha_users false; printf "\\nRESULT=%s|%s\\n" "${{#PROFILE_DIRS[@]}}" "${{PROFILE_DIRS[*]}}"',
        ],
        env=env_ok,
        capture_output=True,
        text=True,
    )
    assert res_ok.returncode == 0, res_ok.stderr
    assert res_ok.stdout.strip().splitlines()[-1] == "RESULT=1|.hermes/profiles/alice"
