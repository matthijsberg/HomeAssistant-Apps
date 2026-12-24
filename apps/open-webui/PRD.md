# PRD — Open WebUI (Hermes) Home Assistant App

- **Version:** `0.1.0`
- **Status:** In Implementation
- **Location:** `apps/open-webui/`

## Goal

Provide a clean, local-first Open WebUI frontend for multi-profile **Hermes Agent** instances running on Home Assistant OS, accessible on desktop and mobile (PWA) over direct LAN/VPN HTTPS without exposing ports to the public internet, with automatic user, role, group, and per-profile model synchronization from Home Assistant.

## Requirements

1. **Consistent HA → Hermes → Open WebUI User Sync:**
   - Mirror `apps/hermes-agent/ha-user-sync.sh` and `ingress-users.py` (`person.*` states + `config/auth/list` via `SUPERVISOR_TOKEN`).
   - Home Assistant is the sole authority for account activation and administrator roles (`system-admin` → `admin`, other active human users → `user`; never promote an ordinary user if no admin exists).
   - Bootstrap a dedicated non-human service administrator (`hermes-sync-service@<email_domain>`, independent private password in `/data/open-webui/.service_admin_password`) as Open WebUI's protected first user owning `.sync_api_key`, so every human HA account (including the initial HA admin) can be demoted or deactivated faithfully from Home Assistant.
   - Track synced identities by immutable Home Assistant `user_id` in `/data/open-webui/.ha_user_map.json` (`0600`) so email overrides and admin changes never reassign accounts; reject duplicate effective emails before mutations, and never auto-transfer an existing tracked account on slug/email reuse (leave previous account `pending` and emit an explicit `WARNING` for manual admin resolution).
   - Demote inactive/removed HA users to `pending` without deleting chat history.
   - Probe each user's live Hermes OpenAI endpoint (`http://local-hermes-agent:8080/profile/<profile>/v1/models`) and assign a unique connection `prefix_id` (`hermes-<profile>`) so qualified model IDs (`hermes-<profile>.<upstream_model_id>`) never collide even if two profiles advertise identical upstream model names.
   - Create an isolated group (`hermes-<profile>`) per user with `default_models: [<qualified_model_id>]` and restrict model access grants exclusively to that group.
   - Fail safe: preserve existing OpenAI connections during partial or total Hermes outages, and skip reconciliation if HA is unreachable or has no active admin.
   - Complete first-boot admin bootstrap on localhost before starting Nginx so an empty database is never exposed to unauthenticated signup.
2. **All Traffic via Hermes:**
   - Disable direct Ollama backend by default (`enable_ollama_api: false`).
   - Disable public self-signup (`ENABLE_SIGNUP=false`).
3. **Direct HTTPS (LAN/VPN, PWA-ready):**
   - Terminate TLS via Nginx on port `8788` using read-only `/ssl` certificates (`ssl:ro`).
   - Support WebSockets and unbuffered SSE streaming (`proxy_buffering off`).
4. **Offline & Secret Hygiene:**
   - Zero cloud password-manager dependencies.
   - Keep `hermes_api_key` strictly inside the add-on's private `/data` boundary (`/data/options.json` and Open WebUI's `/data/open-webui/webui.db` in `0700` dir) — never in `/share`, never in logs, never in cloud services. Persist `WEBUI_SECRET_KEY`, `.sync_api_key`, `.service_admin_password`, `.bootstrap_admin_password`, and `.ha_user_map.json` with `0600` permissions in `/data/open-webui/`.
   - Never apply `default_user_password` to administrator accounts.
