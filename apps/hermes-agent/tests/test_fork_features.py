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


# ── MQTT discovery ──────────────────────────────────────────────────────
def test_mqtt_discovery_entities_are_stable_and_grouped():
    msgs = dict(ha_sensor_reporter.discovery_messages(["alice", "bob"], "1.2.3", api_enabled=True))
    status = msgs["homeassistant/binary_sensor/hermes_agent_alice/status/config"]
    assert status["unique_id"] == "hermes_agent_alice_status"
    assert status["default_entity_id"] == "binary_sensor.hermes_agent_alice"
    assert status["device_class"] == "connectivity"
    assert status["availability"] == [{"topic": "hermes_agent/status"}]
    assert status["device"]["via_device"] == "hermes_agent_app"
    assert "homeassistant/binary_sensor/hermes_agent_bob/api/config" in msgs
    version = msgs["homeassistant/sensor/hermes_agent/version/config"]
    assert version["device"]["sw_version"] == "1.2.3"
    without_api = dict(ha_sensor_reporter.discovery_messages(["alice"], "1.2.3", api_enabled=False))
    assert not any(t.endswith("/api/config") for t in without_api)


# ── messaging allowlist default ─────────────────────────────────────────
def test_profiles_without_allowlist_are_closed_by_default(tmp_path):
    (tmp_path / "p0").mkdir()
    (tmp_path / "p1").mkdir()
    (tmp_path / "p0" / ".env").write_text("TELEGRAM_ALLOWED_USERS=12345\n")
    (tmp_path / "p1" / ".env").write_text("# TELEGRAM_ALLOWED_USERS=\n")
    (tmp_path / "opts.json").write_text('{"env_vars":[],"profile_env_vars":[]}')
    script = f"""
        source {ADDON}/profile-init.sh
        OPTIONS_FILE={tmp_path}/opts.json; ENABLE_API=false; ACCESS_PASSWORD=""
        PROFILE_DIRS=(p0 p1); PROFILE_NAMES=(p0 p1); API_PORTS=(8642 8643)
        PROFILE_HOMES=({tmp_path}/p0 {tmp_path}/p1)
        for _ in 1 2; do apply_env_vars_for_profile 0; apply_env_vars_for_profile 1; done
    """
    result = _bash(script, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "GATEWAY_ALLOWED_USERS" not in (tmp_path / "p0" / ".env").read_text()
    assert (tmp_path / "p1" / ".env").read_text().count("GATEWAY_ALLOWED_USERS=homeassistant") == 1


def test_rest_fallback_hands_over_to_mqtt_when_broker_appears(monkeypatch):
    monkeypatch.setattr(ha_sensor_reporter, "MQTT_RECHECK_SECONDS", 0)
    monkeypatch.setattr(ha_sensor_reporter, "POLL_SECONDS", 0)
    monkeypatch.setattr(ha_sensor_reporter, "post_ha_state", lambda *a, **k: True)
    monkeypatch.setattr(ha_sensor_reporter, "gateway_running", lambda home: True)
    broker = {"host": "core-mosquitto", "port": 1883}
    monkeypatch.setattr(ha_sensor_reporter, "mqtt_ready", lambda: broker)
    result = ha_sensor_reporter.run_rest_loop(
        "http://supervisor/core", "token", ["alice"], [8642], ["/x"], False, "1.0")
    assert result == broker


# ── ingress / ttyd exposure ─────────────────────────────────────────────
def test_ingress_only_accepts_supervisor_proxy():
    tpl = (ADDON / "nginx.conf.tpl").read_text()
    ingress = tpl.split("listen %%INGRESS_PORT%%;", 1)[1].split("%%INCLUDE_PORTS%%", 1)[0]
    assert "allow 172.30.32.2;" in ingress and "deny all;" in ingress
    health = ingress.split("location = /health", 1)[1].split("}", 1)[0]
    assert "allow all;" in health


def test_ttyd_upstreams_use_private_unix_sockets(tmp_path):
    result = _bash(
        textwrap.dedent(f"""
            source {ADDON}/nginx-render.sh
            PROFILE_DIRS=(a b) TTYD_HERMES_PORTS=(1 2) TTYD_TERMINAL_PORTS=(3 4)
            API_PORTS=(5 6) DASHBOARD_PORTS=(7 8)
            emit_upstreams
        """),
        tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert "upstream ttyd_hermes_1      { server unix:/run/hermes-ttyd/hermes-1.sock; }" in result.stdout
    assert "upstream ttyd_terminal_0    { server unix:/run/hermes-ttyd/terminal-0.sock; }" in result.stdout
    assert "127.0.0.1:1;" not in result.stdout and "127.0.0.1:3;" not in result.stdout


# ── coding agents ───────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/config/projects", "/config/projects"),
        ("/config/projects/../workspace/", "/config/workspace"),
        ("/share/addons", "/share/addons"),
        ("/media/code", "/media/code"),
        ("/config", ""),
        ("/config/.hermes/profiles", ""),
        ("/config/projects/../.coding-agents", ""),
        ("/backup", ""),
        ("/data/x", ""),
        ("/etc", ""),
        ("relative/dir", ""),
    ],
)
def test_coding_agent_dirs_are_restricted(tmp_path, raw, expected):
    result = _bash(f"source {ADDON}/coding-agents.sh; _coding_agent_normalize_dir '{raw}'", tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


def test_coding_agent_wrapper_scrubs_environment():
    wrapper = (ADDON / "coding-agent-wrapper.sh").read_text()
    assert "env -i" in wrapper and "--no-new-privs" in wrapper
    assert 'test("^CODING_AGENT_[A-Z_][A-Z0-9_]*$")' in wrapper


# ── dashboard access (2.8.0) ────────────────────────────────────────────
def _load(name: str, filename: str):
    import importlib.util
    import types
    sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
    spec = importlib.util.spec_from_file_location(name, ADDON / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dashboard_launcher = _load("dashboard_launcher", "dashboard-launcher.py")
ingress_users = _load("ingress_users", "ingress-users.py")


@pytest.mark.parametrize(
    ("method", "path", "allowed"),
    [
        ("GET", "/", True),
        ("GET", "/api/status", True),
        ("GET", "/api/env", True),
        ("PUT", "/api/env", True),
        ("POST", "/api/messaging/whatsapp/onboarding/start", True),
        ("PUT", "/api/messaging/platforms/telegram", True),
        ("POST", "/api/providers/oauth/openrouter/start", True),
        ("PUT", "/api/skills/toggle", True),
        ("GET", "/api/skills", True),
        ("GET", "/api/profiles", True),
        ("GET", "/api/profiles/charlotte/soul", True),
        ("PUT", "/api/profiles/charlotte/soul", True),
        ("GET", "/api/pty", False),
        ("POST", "/api/env/reveal", False),
        ("GET", "/api/config/raw", False),
        ("GET", "/api/files/read", False),
        ("GET", "/api/fs/list", False),
        ("POST", "/api/ops/hooks", False),
        ("POST", "/api/hermes/update", False),
        ("POST", "/api/gateway/restart", False),
        ("GET", "/api/mcp/servers", False),
        ("POST", "/api/skills/hub/install", False),
        ("PUT", "/api/skills/content", False),
        ("POST", "/api/dashboard/agent-plugins/install", False),
        ("POST", "/api/dashboard/plugins/rescan", False),
        ("POST", "/api/profiles", False),
        ("POST", "/api/profiles/active", False),
        ("DELETE", "/api/profiles/charlotte", False),
        ("POST", "/api/profiles/charlotte/open-terminal", False),
        ("GET", "/api/profiles/mees/soul", False),
        ("POST", "/api/profiles/import", False),
    ],
)
def test_non_admin_dashboard_policy(method, path, allowed):
    assert dashboard_launcher.user_may_access(method, path, "charlotte") is allowed


def _call(middleware, scope):
    import asyncio
    sent = []

    async def app(scope, receive, send):
        sent.append({"type": "app"})

    async def send(message):
        sent.append(message)

    async def receive():
        return {}

    asyncio.run(dashboard_launcher.AddonAccessMiddleware(app, "s3cret", "charlotte")(scope, receive, send))
    return sent


def test_dashboard_requires_proxy_secret_and_honours_role():
    def scope(path, headers, kind="http"):
        return {"type": kind, "method": "GET", "path": path, "headers": headers}

    secret = (b"x-hermes-proxy-secret", b"s3cret")
    assert _call(None, scope("/", []))[0]["status"] == 403
    assert _call(None, scope("/", [(b"x-hermes-proxy-secret", b"wrong")]))[0]["status"] == 403
    assert _call(None, scope("/", [secret, (b"x-hermes-role", b"user")])) == [{"type": "app"}]
    assert _call(None, scope("/api/pty", [secret, (b"x-hermes-role", b"user")], "websocket")) == [
        {"type": "websocket.close", "code": 4403}
    ]
    assert _call(None, scope("/api/pty", [secret], "websocket"))[0]["type"] == "websocket.close"
    assert _call(None, scope("/api/pty", [secret, (b"x-hermes-role", b"admin")], "websocket")) == [{"type": "app"}]


def test_ingress_users_map_person_and_admin():
    states = [
        {"entity_id": "person.charlotte", "attributes": {"user_id": "c" * 32}},
        {"entity_id": "person.volvo", "attributes": {"user_id": None}},
    ]
    users = [
        {"id": "a" * 32, "username": "matthijs", "group_ids": ["system-admin"], "is_active": True},
        {"id": "c" * 32, "username": "charlie", "group_ids": ["system-users"], "is_active": True},
        {"id": "d" * 32, "username": "mees", "group_ids": ["system-users"], "is_active": True},
        {"id": "e" * 32, "username": "guest", "group_ids": ["system-users"], "is_active": True},
        {"id": "f" * 32, "username": "Supervisor", "group_ids": ["system-admin"], "system_generated": True},
        {"id": "9" * 32, "username": "old", "group_ids": ["system-admin"], "is_active": False},
    ]
    rows = ingress_users.build(states, users, ["matthijs", "charlotte", "mees"])
    assert rows == [
        ("a" * 32, True, "matthijs"),
        ("c" * 32, False, "charlotte"),
        ("d" * 32, False, "mees"),
        ("e" * 32, False, "-"),
    ]


def _render_ingress(tmp_path, rows):
    return _bash(
        textwrap.dedent(f"""
            source {ADDON}/nginx-render.sh
            PROFILE_DIRS=(a b) PROFILE_NAMES=(matthijs charlotte) PROFILE_PATH_PREFIX=("" /charlotte)
            TTYD_HERMES_PORTS=(1 2) TTYD_TERMINAL_PORTS=(3 4) API_PORTS=(5 6) DASHBOARD_PORTS=(7 8)
            DASHBOARD_TOKENS=(t0 t1) DASHBOARD_PROXY_SECRET=sec DASHBOARD_AVAILABLE=true
            ENABLE_TERMINAL=false ENABLE_API=false ENABLE_DASHBOARD=false
            INGRESS_USER_ROWS=({rows})
            emit_ingress_access_maps
            echo ===
            emit_profile_locations ingress
        """),
        tmp_path,
    )


def test_ingress_roles_and_profile_guards(tmp_path):
    result = _render_ingress(tmp_path, f'"{"a" * 32} 1 matthijs" "{"c" * 32} 0 charlotte" "{"e" * 32} 0 -"')
    assert result.returncode == 0, result.stderr
    maps, locations = result.stdout.split("===")
    assert f'"{"a" * 32}" admin;' in maps and f'"{"c" * 32}" user;' in maps
    assert f'"{"e" * 32}"' not in maps.split("$hermes_ingress_profile")[0]
    allow_1 = maps.split("$hermes_ingress_allow_1")[1].split("}")[0]
    assert f'"{"a" * 32}" 1;' in allow_1 and f'"{"c" * 32}" 1;' in allow_1
    allow_0 = maps.split("$hermes_ingress_allow_0")[1].split("}")[0]
    assert f'"{"c" * 32}"' not in allow_0
    terminal = locations.split("location /charlotte/terminal/")[1].split("}")[0]
    assert "$hermes_ingress_role != admin" in terminal
    dashboard = locations.split("location /charlotte/dashboard/ {")[1].split("proxy_pass")[0]
    assert "$hermes_ingress_allow_1 = 0" in dashboard
    api = locations.split("location /charlotte/dashboard/api/ {")[1].split("proxy_buffering")[0]
    assert 'X-Hermes-Proxy-Secret "sec"' in api and 'X-Hermes-Role "$hermes_ingress_role"' in api


def test_ingress_closed_until_users_are_known(tmp_path):
    result = _render_ingress(tmp_path, "")
    assert result.returncode == 0, result.stderr
    maps = result.stdout.split("===")[0]
    assert "default none;" in maps and "admin;" not in maps


def test_sensor_recognises_hermes_cli_launcher():
    assert b"hermes-cli/hermes" in ha_sensor_reporter._LAUNCHER_MARKERS


# ── backup location (2.8.1) ─────────────────────────────────────────────
def test_backup_links_are_repointed_to_new_root(tmp_path):
    old, new = tmp_path / "old" / "alice", tmp_path / "share"
    old.mkdir(parents=True)
    moved, fresh, legacy = tmp_path / "moved", tmp_path / "fresh", tmp_path / "legacy"
    for home in (moved, fresh, legacy):
        home.mkdir()
    (moved / "backups").symlink_to(old)
    (legacy / "backups").mkdir()
    (legacy / "backups" / "pre-update.zip").write_text("x")
    result = _bash(
        f"""
            source {ADDON}/backup-setup.sh
            BACKUP_ROOT={new}
            PROFILE_HOMES=({moved} {fresh} {legacy}); PROFILE_NAMES=(alice bob carol)
            configure_backup_storage; configure_backup_storage
        """,
        tmp_path,
    )
    assert result.returncode == 0, result.stderr
    for home, name in ((moved, "alice"), (fresh, "bob"), (legacy, "carol")):
        assert os.readlink(home / "backups") == str(new / name)
    assert (new / "carol" / "pre-update.zip").read_text() == "x"
    assert result.stdout.count("moved →") == 1


def test_manifest_has_no_backup_map_and_excludes_caches():
    import yaml
    manifest = yaml.safe_load((ADDON / "config.yaml").read_text())
    assert not any(str(m).startswith("backup") for m in manifest["map"])
    assert {".hermes/cache", ".hermes/profiles/*/cache"} <= set(manifest["backup_exclude"])
    assert 'BACKUP_ROOT="/share/hermes/backups"' in (ADDON / "run.sh").read_text()


def test_ha_user_sync_standalone_idempotent_and_fail_closed(tmp_path):
    """sync_ha_users must work under set -u, be idempotent, and fail closed on empty API."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        "#!/bin/bash\n"
        'if [ "${MOCK_HA_EMPTY:-false}" = "true" ]; then\n'
        "  printf '[]'\n"
        "else\n"
        '  printf \'[{"entity_id":"person.alice","attributes":{"user_id":"u1","friendly_name":"Alice"}}]\'\n'
        "fi\n"
    )
    fake_curl.chmod(0o755)
    opts = tmp_path / "options.json"
    opts.write_text('{"auto_sync_ha_users": true, "profiles": []}')
    home = tmp_path / "home"
    home.mkdir()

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


# ── Hermes v0.23.x security, Webapp UI switch & upstream v1.3.11–v1.3.14 (2.9.0) ─
@pytest.mark.parametrize("method,path,query,allowed", [
    ("GET", "/api/host-terminal", b"", False),
    ("GET", "/api/host-terminal/ws", b"", False),
    ("GET", "//api//host-terminal", b"", False),
    ("POST", "/api/webapp-access/enable", b"", False),
    ("GET", "/api/webapp-access", b"", False),
    ("POST", "/api/webapp/window-ticket", b"", False),
    ("GET", "/webapp", b"", False),
    ("GET", "/webapp/launch", b"", False),
    ("POST", "/api/local-models/download", b"", False),
    ("POST", "/api/gateway-connections", b"", False),
    ("POST", "/api/desktop-plugins/reconcile", b"", False),
    ("POST", "/api/actions/run", b"", False),
    ("POST", "/api/gateway/migrate", b"", False),
    ("GET", "/api/peer/p/matthijs/sessions", b"", False),
    ("POST", "/api/relay/conn-1/api/status", b"", False),
    ("POST", "/api/pool/claim", b"", False),
    ("GET", "/api/messaging/relay", b"", False),
    ("GET", "/api/cloud/machines", b"", False),
    ("POST", "/api/cloud/agents/a1/token", b"", False),
    ("POST", "/api/pairing/approve", b"", False),
    ("POST", "/api/webhooks/enable", b"", False),
    ("POST", "/api/webapp/socket-ticket", b"socket=host-terminal", False),
    ("POST", "/api/webapp/socket-ticket", b"socket=relay", False),
    ("POST", "/api/webapp/socket-ticket", b"", False),
    ("POST", "/api/webapp/socket-ticket", b"socket=gateway", True),
])
def test_non_admin_dashboard_policy_v023_routes(method, path, query, allowed):
    assert dashboard_launcher.user_may_access(method, path, "charlotte", query) is allowed


def test_source_channel_fetch_release_tag_fetches_and_never_moves_existing(tmp_path):
    from types import SimpleNamespace

    sc = _load("source_channel_tag_mod", "source-channel.py")
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    source = tmp_path / "source"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
    for cmd in (
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
    ):
        subprocess.run(cmd, cwd=work, check=True)
    (work / "a.txt").write_text("v1\n")
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c1"], cwd=work, check=True)
    c1 = sc.git(work, "rev-parse", "HEAD")
    (work / "a.txt").write_text("v2\n")
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c2"], cwd=work, check=True)
    c2 = sc.git(work, "rev-parse", "HEAD")
    subprocess.run(["git", "tag", "-a", "v1.0.3", "-m", "v1.0.3", c2], cwd=work, check=True)
    subprocess.run(["git", "push", "-q", "origin", "HEAD", "refs/tags/v1.0.3"], cwd=work, check=True)

    subprocess.run(["git", "clone", "-q", "--no-tags", str(origin), str(source)], check=True)
    target = SimpleNamespace(commit=c2, version="1.0.3")
    sc.fetch_release_tag(source, "stable", target)
    assert sc.git(source, "rev-parse", "refs/tags/v1.0.3^{commit}") == c2

    # Existing tag pointing elsewhere must never be force-moved.
    subprocess.run(["git", "tag", "-f", "v1.0.3", c1], cwd=source, check=True)
    sc.fetch_release_tag(source, "stable", target)
    assert sc.git(source, "rev-parse", "refs/tags/v1.0.3^{commit}") == c1


def test_configure_dashboard_ui_classic_webapp_and_fallback(tmp_path):
    from types import SimpleNamespace

    app = SimpleNamespace(state=SimpleNamespace())
    assert dashboard_launcher.configure_dashboard_ui(app, "classic", tmp_path) == "classic"
    assert not hasattr(app.state, "ui_surface")

    # Missing dist-webapp falls back safely to classic.
    assert dashboard_launcher.configure_dashboard_ui(app, "webapp", tmp_path) == "classic"
    assert not hasattr(app.state, "ui_surface")

    # Present dist-webapp activates the new Hermes Webapp surface.
    dist = tmp_path / "apps" / "desktop" / "dist-webapp"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html><head></head><body>ok</body></html>")
    assert dashboard_launcher.configure_dashboard_ui(app, "webapp", tmp_path) == "webapp"
    assert app.state.web_dist == dist
    assert app.state.ui_surface == "webapp"


def test_webapp_ingress_html_bridge_rewrites_csp_and_seeds_session():
    import asyncio
    import base64
    import hashlib
    import re

    token = "tok-webapp-1"
    csp = "default-src 'self'; script-src 'self' 'sha256-existing'; frame-ancestors 'none'"
    html = b"<!doctype html><html><head><title>Hermes</title></head><body>app</body></html>"

    async def fake_app(scope, receive, send):
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"content-security-policy", csp.encode("latin1")),
                (b"content-length", str(len(html)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": html, "more_body": False})

    mw = dashboard_launcher.AddonAccessMiddleware(
        fake_app, secret="proxy-sec", own_profile="charlotte", webapp_session_token=token
    )
    sent = []

    async def send(msg):
        sent.append(msg)

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [(b"x-hermes-proxy-secret", b"proxy-sec"), (b"x-hermes-role", b"user")],
    }
    asyncio.run(mw(scope, lambda: None, send))

    start = sent[0]
    body = sent[1]["body"]
    headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in start["headers"]}
    assert "frame-ancestors 'self'" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" not in headers["content-security-policy"]
    assert int(headers["content-length"]) == len(body)

    body_text = body.decode("utf-8")
    assert "hermes.webapp.session.v1:" in body_text
    assert token in body_text
    script_match = re.search(r"<script>(.*?)</script></head>", body_text)
    assert script_match is not None
    expected_sha = base64.b64encode(hashlib.sha256(script_match.group(1).encode()).digest()).decode()
    assert f"'sha256-{expected_sha}'" in headers["content-security-policy"]


def test_desktop_backend_persists_auth_state_and_rotates_on_password_change(tmp_path):
    from types import SimpleNamespace

    desktop_mod = _load("desktop_backend_launcher_mod", "desktop-backend-launcher.py")
    basic = SimpleNamespace(
        hash_password=lambda pw: f"hashed:{pw}",
        _verify_password=lambda pw, h: h == f"hashed:{pw}",
    )
    state_file = tmp_path / ".ha-desktop-auth.json"
    h1, s1 = desktop_mod._auth_state(state_file, "pw-one", basic)
    assert (state_file.stat().st_mode & 0o777) == 0o600
    h2, s2 = desktop_mod._auth_state(state_file, "pw-one", basic)
    assert (h1, s1) == (h2, s2)
    h3, s3 = desktop_mod._auth_state(state_file, "pw-two", basic)
    assert h3 == "hashed:pw-two" and s3 != s1


def test_source_channel_restores_dashboard_patches_and_holds_user_edits(tmp_path):
    sc = _load("source_channel_mod", "source-channel.py")
    repo = tmp_path / "src"
    (repo / "web").mkdir(parents=True)
    vite = repo / "web" / "vite.config.ts"
    vite.write_text("export default defineConfig({\n  plugins: [react()],\n})\n")
    for cmd in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
        ["git", "add", "."],
        ["git", "commit", "-q", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=repo, check=True)

    # Apply the add-on's own dashboard patch — restore_dashboard_patches must revert it.
    status_file = tmp_path / "patch.status"
    subprocess.run(
        [sys.executable, str(ADDON / "dashboard-patches.py"), str(repo), str(status_file)],
        check=True,
    )
    assert sc.git(repo, "diff", "--name-only") == "web/vite.config.ts"
    assert sc.restore_dashboard_patches(repo) is True
    assert sc.git(repo, "status", "--porcelain") == ""

    # User edit in the same file must NOT be reverted; hold_local_changes must pause update.
    vite.write_text(vite.read_text() + "// user edit\n")
    assert sc.restore_dashboard_patches(repo) is False
    assert sc.hold_local_changes(repo) is True


def test_manifest_290_dashboard_ui_and_backup_excludes():
    import yaml

    manifest = yaml.safe_load((ADDON / "config.yaml").read_text())
    translations = yaml.safe_load((ADDON / "translations" / "en.yaml").read_text())
    assert manifest["options"]["dashboard_ui"] == "classic"
    assert manifest["schema"]["dashboard_ui"] == "list(classic|webapp)?"
    assert "dashboard_ui" in translations["configuration"]
    assert {".hermes/tools", ".hermes/installs"} <= set(manifest["backup_exclude"])
    assert "agent-browser" not in (ADDON / "Dockerfile").read_text()
