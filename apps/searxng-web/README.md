# SearXNG Web Gateway

Home Assistant App combining a self-hosted **SearXNG** metasearch engine (with per-engine switches and automatic CAPTCHA fallback) and a direct SSRF-safe **HTTP/PDF-to-Markdown** web extractor on a single internal HTTP endpoint (`http://local-searxng-web:8080`).

## Features

- **Switchable Search Engines in HA App Configuration:** Choose your `primary_engine` (`google`, `duckduckgo`, `bing`, `brave`, `startpage`, `qwant`, or `all_enabled`) and toggle individual engines on/off in the HA Configuration tab.
- **Automatic CAPTCHA / Empty-Result Fallback:** When Google temporarily triggers a CAPTCHA or returns 0 results, the gateway automatically retries your configured `fallback_engines` (default: `duckduckgo,bing`) transparently.
- **Direct Web Extraction (`/extract`):** Fetches public web pages and PDFs directly over your home connection with per-hop SSRF protection, realistic browser headers, and clean Markdown extraction (`trafilatura` + `pypdf`). Flags WAF/403/429/JS-SPA blocks via `needs_fallback: true` so clients (like Hermes `local-web`) only spend backup API credits (e.g. Firecrawl) on blocked pages.
- **Zero External Port Exposure by Default:** Reachable over HA internal Docker DNS (`http://local-searxng-web:8080`).
