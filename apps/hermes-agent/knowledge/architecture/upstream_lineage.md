---
id: architecture/upstream_lineage
title: "Upstream Lineage and Sync Procedure"
type: "Architectural Decision"
description: "Which upstream hermes-ha-addon release this fork is based on, what has been ported since, and how to sync future releases."
status: active
trust: unverified
tags: [upstream, fork, sync, versioning]
generated:
  by: "agent:claude-opus-5.5"
  at: "2026-10-01T00:00:00Z"
sources:
  - id: upstream-repo
    resource: "https://github.com/WolframRavenwolf/hermes-ha-addon"
    title: "Upstream Hermes Agent Home Assistant add-on (Wolfram Ravenwolf)"
  - id: upstream-changelog
    resource: "https://github.com/WolframRavenwolf/hermes-ha-addon/blob/main/hermes_agent/CHANGELOG.md"
    title: "Upstream CHANGELOG"
---

# Upstream Lineage and Sync Procedure

## Context
This add-on is a fork of `WolframRavenwolf/hermes-ha-addon`. The fork uses its own
SemVer line (2.x) and does **not** share version numbers with upstream (1.x).
Upstream changes must therefore be tracked explicitly; a version comparison alone
says nothing about which upstream fixes are present.

## Lineage (normative record)

| Fork version | Upstream base / ports | Notes |
|---|---|---|
| 2.0.0 – 2.1.0 | upstream **v1.3.0** (`05b4ee7`) | Fork point. HA user sync, MCP, sensors, voice skill added. |
| 2.2.0 | partial hand-port of v1.3.1/v1.3.2 | `api-server.sh` credential validation, `backup_exclude`, `hermes-gateway` symlink, owned `.env` keys. Gateway supervisor stack **not** ported. |
| 2.4.0 | full port of **v1.3.1 → v1.3.4** (`d6de622`) | Gateway supervisor/launcher/logger, `.python-version` pin + venv rebuild, `gateway.standalone` for named profiles, credential-rule translations. |
| 2.8.0 | port of **v1.3.5 → v1.3.9** (`64cdcb5`) | Launchers taken verbatim from v1.3.10 (gateway, desktop, dashboard + fork access guard), `source-channel.py`, `/health/detailed`. Not ported: v1.3.10 persistent-home probe (fork probe differs); v1.3.9 Go retry (fork pins newer Go with checksums). |
| 2.9.0 | port of **v1.3.11 → v1.3.14** (`e3c10d2`) | `pnpm`-workspace native dashboard build (`v1.3.11`/`v1.3.12`), `ruamel.yaml` fallback & dirty-worktree guards in `source-channel.py` (`v1.3.12`/`v1.3.14`), persistent Desktop auth state `.ha-desktop-auth.json` (`v1.3.13`), `render_landing_page()` + `emit_token_maps` guard (`v1.3.11`). Fork additions: `dashboard_ui: classic|webapp` switch + Ingress iframe CSP/sessionStorage bridge for Hermes v0.23.0+ Webapp, non-admin route hardening for v0.23.x endpoints, `.hermes/tools` & `.hermes/installs` backup excludes, removal of obsolete `agent-browser`. |
| 2.9.3 | port of **v1.3.15** (`95ae280`) | `fetch_release_tag()` in `source-channel.py` so `hermes --version` shows exact Stable release tags (`v1.0.3`); Node `26.15.0` & Go `1.27.5` toolchain bumps; non-admin deny-list expanded for Hermes `v1.0.3` routes (`/api/peer`, `/api/relay`, `/api/pool/claim`, `/api/messaging/relay`). Note: upstream `v1.3.16` opt-in direct Webapp port not ported (fork serves Webapp securely behind HA Ingress via `dashboard_ui: webapp`). |
| 2.9.4 | audited against upstream **v1.3.16** (`bd667d1`) & Hermes **v1.0.8** | Node `26.15.1` toolchain bump (SHA-256 verified, patches Node 26 `JSON.parse` CVE, matches Hermes `v1.0.8` `pm/lock.json`); removed unused base-image `/usr/bin/tempio` Go 1.26.5 binary; expanded non-admin deny-list for `/api/cloud`, `/api/pairing`, and `/api/webhooks`. |

Upstream `docs/verification/` smoke records and `tests/` are **not** vendored; they
assume upstream's `run.sh` layout. See [testing gap](#known-divergences).

## Known divergences (intentional)
- Ingress roles per Home Assistant user (`ingress-users.py`, `panel_admin: false`).
- `log()` helper with level filtering and timestamps replaces upstream's bare `echo`.
- `api-server.sh` accepts `profile_env_vars` for profiles that are not in the
  `profiles` option, because HA user sync adds profiles at runtime.
- TLS generation lives in `tls-certs.sh`; backups in `backup-setup.sh`; HA user sync
  in `ha-user-sync.sh`.
- `kill_port` pre-cleans stale listeners and the WhatsApp bridge (port 3000) before
  the primary gateway starts.
- Dashboards are supervised and restarted (upstream starts them once). Their
  session token and a proxy secret are minted by `run.sh` (since 2.8.0), so a
  restart needs no nginx reload; `dashboard-launcher.py` adds the access guard.
- Upstream helper `cleanup_gateway_descendants` is unused upstream and was not ported.
- The venv probe disables lazy installs (upstream 1.3.10 probes the persistent home instead).
- Ports come from persistent per-name slots, not the profile index (identical on a
  fresh install, so upstream's port tests still pass).
- `ADDON_VERSION` comes from Supervisor's `BUILD_VERSION`, falling back to the manifest
  copied to `/usr/local/lib/hermes-addon-config.yaml`.

## Sync procedure
1. Clone upstream and diff from the last recorded port commit:
   `git diff d6de622 <new-tag> -- hermes_agent tests`.
2. Port per file; keep the divergences above.
3. Run upstream's suite against the fork in a scratch tree (copy upstream, replace
   `hermes_agent/` with the fork, rewrite `log "` → `echo "` in the copy, unset
   `SUPERVISOR_TOKEN` so HA user sync stays offline). Expected fork-only failures:
   version/changelog metadata, helper-lookup style, `%%ACCESS_LOG%%`, and
   `kill_port` in the extracted shutdown harness.
4. Record the new upstream commit in the table above and in [`log.md`](../log.md).
