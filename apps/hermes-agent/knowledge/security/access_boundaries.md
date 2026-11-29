---
id: security/access_boundaries
title: "Access Boundaries and Secret Handling"
type: "Security Invariant"
description: "Authentication per entry point, credential rules, secret file modes and container confinement."
status: active
trust: unverified
tags: [security, auth, nginx, secrets, apparmor]
generated:
  by: "agent:claude-opus-5.5"
  at: "2026-10-01T00:00:00Z"
sources:
  - id: api-server
    resource: "api-server.sh"
    title: "Credential validation and serialization"
  - id: nginx
    resource: "nginx.conf.tpl, nginx-ports.conf.tpl, nginx-render.sh"
    title: "Ingress and direct-port routing"
  - id: manifest
    resource: "config.yaml, apparmor.txt"
    title: "Add-on manifest and AppArmor profile"
---

# Access Boundaries and Secret Handling

## Entry points
| Entry | Auth | Notes |
|---|---|---|
| HA Ingress (49169) | Home Assistant session | Only `172.30.32.2` (Supervisor ingress proxy) may connect, except `/health` (since 2.7.0). Role from `X-Remote-User-Id` (since 2.8.0, see below). Dashboard token injected server-side by nginx. |
| Direct HTTP/HTTPS (8080/8443) | Basic auth `hermes:<access_password>` | `/hermes/`, `/terminal/` return 403 when no password is set. |
| `/v1/*` OpenAI API | Bearer `access_password` | `/v1/health` is public liveness; `/v1/models` verifies auth. |
| Desktop backend (9119) | `access_password` | Opt-in; full agent control; trusted LAN/VPN only. |

## Ingress roles (since 2.8.0)
`panel_admin: false`. `ingress-users.py` (venv Python, Supervisor token) reads HA
users (`config/auth/list` over the Core websocket; `system-admin` group = admin)
and person entities at start and every 10 minutes, and `nginx-render.sh` turns them
into maps on `$http_x_remote_user_id` (trusted because only the Supervisor reaches
ingress): `admin` → all profiles and terminals; `user` → own profile's dashboard
with `X-Hermes-Role: user`; anything else → 403. No answer from HA → no maps →
closed. Direct ports send `X-Hermes-Role: admin` (shared `access_password`).

## Loopback services
ttyd (root shells, no own auth) listens on unix sockets in `/run/hermes-ttyd`
(`0750 root:nogroup`; nginx workers run as `nobody:nogroup`) since 2.7.0, not on
127.0.0.1. Dashboards still listen on 127.0.0.1 but, since 2.8.0,
`dashboard-launcher.py` rejects every HTTP/WebSocket request without
`X-Hermes-Proxy-Secret` (minted per App start, only in the `0600` nginx config and
`/run/hermes-dashboard/proxy-headers`), and applies the non-admin endpoint policy
(`user_may_access`). The session token comes from `HERMES_DASHBOARD_SESSION_TOKEN`.
The Hermes API ports require `API_SERVER_KEY`.

## Coding-agent user (since 2.7.0)
`claude` / `agy` (`/usr/local/bin`, symlinks to `hermes-coding-agent-wrapper`) run
as `coder` via `setpriv --no-new-privs` with `env -i`; only `CODING_AGENT_<NAME>`
entries from `env_vars` are passed (as `<NAME>`). ACLs at App start: `rwX` + default
ACL on `coding_agent_dirs`, `--x` on their ancestors, `---` on every other entry
beside those ancestors, on unused roots and on `/data` (`/backup` is not mapped since 2.8.1). Root's git
keeps `safe.directory` unset so coder-owned repositories are refused.
Known gap: workspace code later executed by Hermes as root.

## Credential rules (enforced before nginx or Hermes start)
With `enable_api`, `access_password` must be ≥ 16 printable ASCII characters after
trimming, must not be a known placeholder, and must not contain `'`, `\`, dotenv
interpolation, or line breaks. `env_vars` / `profile_env_vars` must be single-line with
shell-identifier names. Rejected values are never echoed.

## Secret-bearing files
| File | Mode | Content |
|---|---|---|
| `<profile>/.env` | 0600 | Provider keys, `API_SERVER_KEY` |
| `/config/.hermes_profile` | 0600 (since 2.4.0) | `HASS_TOKEN`, `GITHUB_TOKEN` |
| `/etc/nginx/.htpasswd` | 0644 | apr1 hash only; unprivileged nginx workers must read it (2.3.2 notes claimed 0600) |
| `<profile>/config.yaml` | 0600 (since 2.5.0) | `HASS_TOKEN` in the HA MCP server block |
| `$CERTS_DIR/*.key` | 0600 | Self-signed TLS keys |

## Messaging allowlists
A profile whose `.env` has no `*_ALLOWED_USERS`/`*_ALLOWED_CHATS` value and no
`*_ALLOW_ALL_USERS` gets `GATEWAY_ALLOWED_USERS=homeassistant` (since 2.6.0). Home
Assistant events are always authorised by Hermes, so nothing changes today; a
messaging platform enabled later stays closed until its own allowlist is set.
User-set allowlists are never modified.

## TLS verification
No component disables certificate checks (removed in 2.5.0: `NODE_TLS_REJECT_UNAUTHORIZED=0`
in the MCP block and `curl -k` in HA user sync). Use the default internal
`http://supervisor/core`, or a custom `https://` URL with a valid certificate.

## Supply chain
The HA MCP server is pinned (`@orellbuehler/homeassistant-mcp@<version>` in
`ha_mcp_config.py`); bump it deliberately after reviewing the release.

## AppArmor confinement
`apparmor.txt` mirrors Docker's `docker-default` (capability set, signal/ptrace peers,
`/proc` and `/sys` write denials, no `mount`) and additionally denies writes to
`/run.sh`, `/usr/local/{lib,bin}/hermes-*` and nginx templates.
- **Rollout invariant:** the profile ships with `complain`. Allow-rule gaps are logged
  as `apparmor="ALLOWED"` (`ha host logs -t audit`) and never block. `deny` rules are
  enforced regardless of mode.
- Observation started 2026-10-01 20:11 UTC (see [`log.md`](../log.md)). The previous
  allow-all profile still mediated ptrace and broke Chromium's crash handler; the
  explicit same-profile `ptrace` rule fixes that.
- Switch to enforce (drop `complain`) only after an observation window with no
  `ALLOWED` entries for `local_hermes_agent`, covering a restart, a `hermes update`,
  dashboard use, a terminal session and a periodic backup.
