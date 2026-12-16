# SearXNG Web Gateway Documentation

## Configuration

Configure the app in **Settings -> Apps -> SearXNG Web Gateway -> Configuration**:

- **Primary Search Engine (`primary_engine`)**: Default engine used on `/search` (`google`, `duckduckgo`, `bing`, `brave`, `startpage`, `qwant`, or `all_enabled`). Restart the app after changing.
- **Automatic Fallback (`auto_fallback_enabled`)**: When enabled, retries `fallback_engines` in order whenever the primary engine returns empty results or hits a CAPTCHA.
- **Engine Switches (`enable_*`)**: Toggle individual SearXNG upstream engines on or off.

## HTTP API (Internal DNS: `http://local-searxng-web:8080`)

- `GET /health` — Health status, active engine configuration, and search/extract counters.
- `GET /search?q=<query>&format=json` — 100% SearXNG JSON API compatible search endpoint with automatic fallback. Optional `&engines=...` overrides the primary engine for a single request.
- `POST /extract` — JSON body `{"urls": ["https://..."], "format": "markdown"}`. Returns clean Markdown + `needs_fallback` indicator per URL.
