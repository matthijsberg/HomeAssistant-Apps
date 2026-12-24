# Changelog

## 0.1.0

## What’s changed

- ✨ Initial Home Assistant App packaging Open WebUI (`v0.14.3-slim`) for multi-profile Hermes Agent deployments
- ✨ Added automatic HA → Hermes → Open WebUI user, role, group, and per-profile model access sync worker (`open_webui_addon.sync_worker`)
- ✨ Added direct HTTPS Nginx proxy (port `8788`, TLS 1.2/1.3, WebSockets, unbuffered SSE streaming, mobile PWA ready) using read-only `/ssl` certificates
- 🛡️ Enforced `ENABLE_SIGNUP=false`, `ENABLE_OLLAMA_API=false` default, `0600` persisted keys in `/data/open-webui`, and fail-safe reconciliation when HA or Hermes is unreachable
