# Update Log

## 2026-10-01
* **Creation**: Established OKF v0.2 bundle with 7 concepts (architecture, security, operations, integrations).
* **Upstream sync**: Ported upstream v1.3.1–v1.3.4 into add-on 2.4.0; recorded in [`upstream-lineage`](architecture/upstream_lineage.md).
* **Incident**: Dashboards crashed on every start since 2026-09-29 (`ModuleNotFoundError: ruamel`) after Hermes became self-managed; invariant added to [`python-runtime`](architecture/python_runtime.md).
* **Incident**: `hermes update` stopped all three gateways as unmanaged (2026-10-01 21:20); resolved by the `--external-supervisor` handback in [`gateway-supervision`](architecture/gateway_supervision.md).
* **Fix**: Without `homeassistant_token`, `HASS_URL` is forced to `http://supervisor/core` ([`home-assistant`](integrations/home_assistant.md)).
* **Correction**: 2.3.2 notes claimed `chmod 600` for `.htpasswd` and `.hermes_profile`; neither was implemented. `.hermes_profile` is now 0600; `.htpasswd` stays 0644 by design ([`access-boundaries`](security/access_boundaries.md)).
* **Hardening (2.5.0)**: MCP server pinned and TLS bypasses removed; profile `config.yaml` now `0600` and comment-preserving ([`home-assistant`](integrations/home_assistant.md), [`access-boundaries`](security/access_boundaries.md)).
* **Hardening (2.5.0)**: `docker-default`-based AppArmor profile introduced in complain mode with an explicit promotion rule ([`access-boundaries`](security/access_boundaries.md)).
* **Fix (2.5.0)**: Persistent per-name port slots ([`profile-topology`](architecture/profile_topology.md)); SQLite-consistent periodic backups ([`backups`](operations/backups.md)); sensors work without the API server; version derived from the build.
* **Incident (2.4.0 live)**: Gateways started without Telegram after the Python 3.14 venv migration because the launcher's `/dev/null` root mask broke Hermes' dependency selection; fixed in 2.5.0 ([`python-runtime`](architecture/python_runtime.md)). Dashboards and the venv migration were confirmed working on the live install.
* **Verification (2.5.0 live)**: Telegram and WhatsApp connected, all profile routes 200, auth enforced, sensors online, secrets 0600, MCP via Supervisor proxy. AppArmor complain-mode observation started 2026-10-01 20:11 UTC; zero events so far. The old profile had denied Chromium crashpad ptrace (2026-09-30).

## 2026-10-01 (evening)
* **Incident**: Between 2026-09-29 19:00 and 2026-09-30 19:00 every profile `config.yaml` lost its customised settings (primary profile 28, the two other profiles ~22: model, memory provider `mnemosyne`, delegation model, image generation, session reset, …). Agents kept running on auto-detected Gemini, which caused the auxiliary "Nous Portal" warnings. Root cause not determined; the change predates add-on 2.4.0. Restored from the 2026-09-29 periodic backups by deep-merging missing keys only (current values win); pre-restore copies kept as `config.yaml.pre-restore-20261001`.
* **Lesson**: the periodic backups of [`backups`](operations/backups.md) were the only intact source; keep them enabled.
* **2.6.0**: MQTT discovery sensors, Supervisor watchdog, closed-by-default messaging allowlist, Assist conversation integration ([`assist-conversation`](integrations/assist_conversation.md)).

## 2026-11-02
* **Security (2.7.0)**: Ingress accepted any container on the `hassio` network (unauthenticated root terminal reachable from other Apps); restricted to `172.30.32.2`. ttyd moved from 127.0.0.1 TCP to private unix sockets ([`access-boundaries`](security/access_boundaries.md)).
* **2.7.0**: Toolchain pinned (uv/Node per Hermes `pm/lock.json`, Go and Homebrew installer with SHA-256). Opt-in Claude Code / Antigravity CLIs running as unprivileged `coder` with ACL-scoped workspaces.
* **AppArmor check**: profile `local_hermes_agent` loaded in complain mode; zero events in the available journal (2026-11-02 02:16 → 20:46). Window had no restart, so promotion to enforce is deferred until after 2.8.0 has run for a few days.
* **2.8.0**: Upstream v1.3.5–v1.3.9 ported ([`upstream-lineage`](architecture/upstream_lineage.md)). Dashboards require a per-start proxy secret; per-HA-user ingress roles with `panel_admin: false`.
* **Verification (2.8.0 live)**: gateways run as `/usr/local/lib/hermes-cli/hermes` after interpreter re-entry, Telegram connected, sensors on with version 2.8.0. Dashboards 403 without secret / 200 via nginx; ingress maps: matthijs admin, charlotte and mees user; nginx config 0600; no ttyd TCP listeners. `coder`: projects and `/share/addons` read/write, `/data/options.json`, `/config/.hermes`, `/backup`, `/share` cookies denied. Not yet verified: sidebar as a non-admin user, CLI logins.

## 2026-11-03
* **2.8.1**: `/backup` map dropped; Hermes backups moved to `/share/hermes/backups` ([`backups`](operations/backups.md)). Profile caches excluded from the HA add-on backup.
* **Migration (live)**: 50 files / 12.6 GB copied from `/backup/hermes` with rsync, all SHA-256 verified, originals removed. Leftover pre-profile link `/config/.hermes/backups` repointed by hand to `/share/hermes/backups/hermes`.
* **Verification (2.8.1 live)**: `/backup` absent in the container; profile links and the `hermes backup` wrapper point to `/share/hermes/backups`; sensors on, version 2.8.1; `coder` denied on `/share/hermes`, allowed on `/share/addons`.
* **Finding (HA backups)**: the 2026-11-03 automatic HA backup (created via Google Drive Backup with HA's automatic settings) held 12 of 26 selected add-ons; `local_hermes_agent` was missing. VS Code add-on accounted for 21 GB. Owner is fixing HA backup settings separately.

## 2026-11-29
* **2.8.2**: Monorepo synchronized with live v2.8.1 SHA-256 toolchain pins; `apt-get upgrade -y` added to `Dockerfile` for Bookworm CVEs; `ha-user-sync.sh` `profiles_from_list` fail-closed fix; ShellCheck cleanups in `run.sh`.
* **2.9.0**: Ported upstream `WolframRavenwolf/hermes-ha-addon` v1.3.11–v1.3.14 (`e3c10d2`): `pnpm`-workspace native dashboard build, `ruamel.yaml` source-channel support, persistent Desktop auth state (`.ha-desktop-auth.json`), and `auto_update` dashboard-patch preservation. Added `dashboard_ui` (`classic` | `webapp`) switch with authenticated HA Ingress iframe bridge for the new Hermes v0.23.0+ Desktop-in-a-browser Webapp, hardened non-admin access guards for Hermes v0.23.x privileged routes, excluded `.hermes/tools` and `.hermes/installs` (~2.8 GB) from HA backups, and removed obsolete `agent-browser` from `Dockerfile`.
