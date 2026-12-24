# Open WebUI (Hermes) Documentation

## Setup

1. Ensure the **Hermes Agent** Home Assistant App is running with `enable_api: true` and `auto_sync_ha_users: true`.
2. In this App's **Configuration** tab:
   - Set `hermes_api_key` to match Hermes Agent's `access_password` (`API_SERVER_KEY`).
   - Optionally set `admin_password` for the initial login of the primary human Home Assistant admin account (if left empty, a random password is generated with `0600` permissions at `/data/open-webui/.bootstrap_admin_password`, independent of the internal sync service password at `/data/open-webui/.service_admin_password`).
   - Keep `ssl: true` with your Home Assistant `fullchain.pem` / `privkey.pem` for LAN/VPN HTTPS and mobile PWA installation.
3. Start the App and open `https://<your-ha-host>:8788` on your LAN or VPN (do not expose port `8788` on your internet firewall).

## User Sync Behavior

- On first boot (with `auto_sync_ha_users: true`), a dedicated internal service administrator (`hermes-sync-service@<email_domain>`) is bootstrapped over localhost **before** Nginx opens port `8788`, preventing unauthenticated first-user signup races. If you disable `auto_sync_ha_users` on a fresh database, Open WebUI starts with zero users and the first visitor to sign up becomes admin.
- Because the internal service account occupies Open WebUI's protected first-user slot (and owns `.sync_api_key`), **every** human Home Assistant account — including the initial HA administrator — can later be demoted or removed in Home Assistant and will immediately lose privileges (`user` or `pending`) in Open WebUI without interrupting sync.
- Synced identities are pinned to immutable Home Assistant `user_id` values in `/data/open-webui/.ha_user_map.json`. If an HA user is deleted and a new HA user is created with the same `person.*` slug/email, the worker **will not** transfer the old account or chat history to the new identity; it keeps the former account `pending`, logs a clear `WARNING` (`IDENTITY CONFLICT`), and continues syncing all other users until an admin resolves the conflict.
- Reconciles continuously every `sync_interval_seconds` (default `300s`).
- Active Home Assistant `person.*` accounts receive `<profile>@<email_domain>` accounts in Open WebUI (`admin` for HA `system-admin`, `user` otherwise). Additional HA admins always receive independent random initial passwords (never `default_user_password`); reset them as needed from **Admin Panel → Users**.
- Each user gets an isolated connection prefix (`hermes-<profile>`) and group (`hermes-<profile>`) with their qualified Hermes model as default and exclusive read access grant.
- Inactive or removed HA users are demoted to `pending` (locked out while preserving chat history).
- Public signup is disabled (`ENABLE_SIGNUP=false`).

## Secret Storage & Recovery

All credentials (`hermes_api_key`, `WEBUI_SECRET_KEY`, `.sync_api_key`, `.service_admin_password`, `.bootstrap_admin_password`, `.ha_user_map.json`, and Open WebUI's database) remain strictly within the App's private `/data` storage (`0700`/`0600`), never written to `/share` or any external cloud service.

- **Admin password recovery:** Additional synced HA admins and non-admins (when `default_user_password` is empty) receive unique random initial passwords. Reset them via another admin under **Admin Panel → Users**, or sign in using the emergency service account (`hermes-sync-service@<email_domain>`) with the password stored in `/data/open-webui/.service_admin_password`.
- **Enabling sync on an existing non-empty database:** If Open WebUI already has users created while `auto_sync_ha_users` was disabled, signup is closed and automatic service-account bootstrap will log an explicit `HTTP 403` guidance message; have an existing admin create `hermes-sync-service@<email_domain>` as `admin` (or start from a fresh DB).

## Mobile PWA & Folders ("Topics")

- On Android Chrome or iOS Safari, open `https://<your-ha-host>:8788` and choose **Add to Home Screen** to install as a standalone app.
- Use Open WebUI **Folders** in the sidebar to mirror topic-based workflows.
