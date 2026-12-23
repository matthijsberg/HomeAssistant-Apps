# Changelog

All notable changes to **SearXNG Web Gateway** follow Semantic Versioning.

## [0.1.1] - 2026-12-23

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Consolidated Dependabot PR #30 update (verified via `uv pip compile` on Python 3.12 + full pytest suite): `pypdf==7.4.1`

## 🧰 Maintenance

- 🏷️ Bumped version to `0.1.1` across `config.yaml`, `pyproject.toml`, and `searxng_web.__version__`
- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_3bc8da17d0`, Verdict: CLEAN]

## [0.1.0] - 2026-12-16

## What’s changed

- 🚀 Initial Home Assistant App release (`searxng_web`) combining pinned SearXNG (`24d2ed53d`) and a FastAPI + Trafilatura + PyPDF web gateway on `http://local-searxng-web:8080`.
- 🔀 Added HA App Configuration switches for `primary_engine` (`google`, `duckduckgo`, `bing`, `brave`, `startpage`, `qwant`, `all_enabled`), per-engine toggles (`enable_*`), and automatic CAPTCHA/empty-result fallback (`fallback_engines`).
- 📄 Added `POST /extract` direct HTTP/PDF-to-Markdown extraction with per-hop SSRF validation and WAF/Cloudflare/JS-SPA block detection (`needs_fallback`).

## 🧰 Maintenance

- 🏷️ Initial release version `0.1.0` across `config.yaml`, `pyproject.toml`, and `searxng_web.__version__`.
- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_a15c181dc0`, Verdict: CLEAN].
