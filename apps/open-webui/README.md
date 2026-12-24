# Open WebUI (Hermes) — Home Assistant App

Self-hosted [Open WebUI](https://github.com/open-webui/open-webui) (`v0.14.3-slim`) packaged as a Home Assistant App with:

- **Direct HTTPS + Mobile PWA** via Nginx on port `8788` using your Home Assistant `/ssl` certificates (`ssl:ro`) for LAN/VPN access.
- **Automatic HA → Hermes → Open WebUI User Sync:** discovers active human Home Assistant users (`person.*` + `config/auth/list`), mirrors Hermes Agent's profile naming and admin role rules, configures per-profile Hermes OpenAI endpoints, and isolates each user to their own Hermes profile via dedicated Open WebUI groups and model access grants.
- **100% Local & Offline:** no cloud secret managers, no analytics/telemetry, and `ENABLE_OLLAMA_API=false` by default so all conversations flow through Hermes Agent.

## Testing

```bash
pytest apps/open-webui/tests/ -q
```
