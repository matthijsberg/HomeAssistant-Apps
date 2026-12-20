# Changelog — Ollama (Vulkan) Home Assistant App

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.40.25] - 2026-12-20

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine from `v0.40.22` to `v0.40.25` (multi-arch `amd64`/`arm64`; adds `Nemotron 3.5 Decision 8B`, `Clef 2`, `MolmoWeb2`, `llama.cpp` b13494, and headless Linux signin improvements)

## 🛡️ Security

- 🛡️ Remediated all 7 HIGH Go stdlib & `golang.org/x/net` CVEs in `/usr/bin/ollama` (`CVE-2026-97044`, `CVE-2026-97047`, `CVE-2026-97048`, `CVE-2026-97049`, `CVE-2026-97053`) via upstream Go `1.26.12` + `golang.org/x/net v0.64.0` build

## 🧰 Maintenance

- 🏷️ Synchronized `config.yaml`, `build.yaml`, `Dockerfile`, `pyproject.toml`, `uv.lock`, `run.sh`, `index.html`, and unit tests to `v0.40.25`
- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_7edddb49ae`, Verdict: CLEAN]

## [0.40.22] - 2026-12-13

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine to `v0.40.22` (thinking levels for Qwen4, EmbeddingGemma 2 token budget fix, malformed registry response crash fix, and updated `llama.cpp`)

## 🧰 Maintenance

- 🏷️ Synchronized `config.yaml`, `build.yaml`, `Dockerfile`, `pyproject.toml`, `uv.lock`, `run.sh`, `index.html`, and unit tests to `v0.40.22`
- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_5834592f9d`, Verdict: CLEAN]

## [0.40.21] - 2026-12-04

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine to `v0.40.21` (adds `Qwen4-35B-A3B`, `Medgemma 2`, `llama.cpp` b12973, and OpenAI-compatible endpoint fixes)
- ⬆️ Update Bashio to `v0.20.0` with build-time SHA-256 verification
- ⬆️ Upgrade Ubuntu 24.04.5 LTS OS packages (`apt-get upgrade -y`) and Mesa 26.3 Vulkan drivers (`ppa:ernstp/mesarc`)
- ⬆️ Vendor SHA-256-verified `marked@18.4.0` and `dompurify@3.5.1` locally into `/opt/ollama-webui/static/` (air-gapped UI, zero runtime CDN dependency)
- ⬆️ Upgrade Python lockfile (`uv.lock`): `pyyaml` 6.0.4, `certifi` 2026.11.20, `idna` 3.21, `charset-normalizer` 3.5.3, `packaging` 26.4, `ruff` 0.17.6

## 🚀 Performance & GPU fixes

- ⚡ Fix silent Mesa 26.3 Vulkan failure: dynamically resolve `intel_icd.json` / `radeon_icd.json` (and legacy `.x86_64.json`) via `find_vulkan_icd`, restoring full Intel Arc iGPU acceleration instead of 2-thread CPU fallback
- ⚡ Add configurable `kv_cache_type` (`q8_0` default, `q4_0` for 75% KV-cache VRAM savings on 35B / 65k-context workloads, `f16`) and apply Flash Attention / KV cache settings in both GPU and CPU modes
- ⚡ Add `qwen4` to the add-on `model` schema list and persist `/root/.ollama` to `/data/ollama_state` so the Ed25519 key is not regenerated on every boot

## 🛡️ Security

- 🛡️ **Critical:** Fix arbitrary container file read in `web_server.py` by relocating Web UI files to `/opt/ollama-webui/` and replacing `SimpleHTTPRequestHandler` with `BaseHTTPRequestHandler` + strict static allowlist
- 🛡️ Drop unnecessary `full_access: true`, `privileged` capabilities (`SYS_ADMIN`, `SYS_RAWIO`, `SYS_PTRACE`), and unused `config:rw` mount (raises Home Assistant Security Rating from 1 to 6 while preserving full `/dev/dri` Vulkan compute)
- 🛡️ Remove wildcard `OLLAMA_ORIGINS="*"` and `Access-Control-Allow-Origin: *`; enforce CSRF `Origin` + `application/json` checks supporting Home Assistant Ingress (`X-Ingress-Path` / `X-Forwarded-Host`)
- 🛡️ Harden `web_server.py` against header injection (strict ASCII `message_id` allowlist), path traversal (`validate_api_path`), slow-loris / memory DoS (`BoundedThreadingTCPServer`, 30s total upload deadline via `read1()`, RFC 9112 strict chunked framing, 16-worker / 128 MiB global session caps), and DOM XSS in `index.html`

## 🐛 Bug fixes

- 🐛 Honor `enable_vulkan: false` config option cleanly (previously ignored)
- 🐛 Make per-model `ollama pull` and preload non-fatal so one incompatible or failing model tag cannot crash the entire add-on
- 🐛 Fix `ollama serve` PID masking by using process substitution (`> >(...)`) instead of a pipe, and supervise both Ollama and Web UI with `wait -n` + interruptible `INIT_PID` shutdown handling
- 🐛 Construct `curl` JSON payloads safely via `jq -n --arg` and bind watchdog to the first confirmed installed model

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: rev_ff5bb2c061, Verdict: CLEAN]
- 🤝 Verified via 3-provider Council review (Gemini 4 Neon 10/10, Claude Opus 5.5 9/10, OpenAI GPT-6.2 Sol 8/10 + final chunk-token fix) with 18/18 unit & security regression tests passing
- 🏷️ Synchronized `build.yaml`, `Dockerfile`, `config.yaml`, `translations/en.yaml`, `pyproject.toml`, `uv.lock`, `DOCS.md`, OKF knowledge bundle, and Web UI badge to `v0.40.21`

## [0.40.19] - 2026-11-29

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine to v0.40.19 (includes v0.40.18 `llama.cpp` b12651 & v0.40.19 `llama-server` bump, faster short histories, draft proposals, and compact Engram history buffers)

## 🛡️ Security

- 🛡️ Added `apt-get upgrade -y` to `Dockerfile` build stage to remediate 10 `libexpat1` (`2.6.1-2ubuntu0.7`) CVEs and 6 `libc6`/`libc-bin` (`2.39-0ubuntu8.12`) CVEs

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (gemini-4-argon) [Job: rev_b206f7d6c9, Verdict: CLEAN]
- 🏷️ Synchronized `build.yaml`, `Dockerfile`, `pyproject.toml`, `uv.lock`, Web UI badge, and unit tests to v0.40.19

## [0.40.17] - 2026-11-22

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine to v0.40.17 (Vulkan mmap for integrated GPUs fixing `Failed to allocate pinned memory` load failures on shared memory, context shift setting change without model reload)

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: rev_70f5855974, Verdict: CLEAN]
- 🏷️ Synchronized `build.yaml`, `Dockerfile`, `pyproject.toml`, `uv.lock`, Web UI badge, and unit tests to v0.40.17

## [0.40.16] - 2026-11-16

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine to v0.40.16 (reduced memory usage on Qwen3.8 Flash Next, `/v1/responses` truncation fix, `/v1/models` empty list fix, updated llama.cpp)
- 📌 Pin `ollama/ollama:0.40.16` in `build.yaml` and `Dockerfile` (eliminating unpinned `:latest` tag)

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (openrouter/z-ai/glm-5.3) [Job: rev_33660e7627, Verdict: CLEAN]
- 🏷️ Synchronized Web UI version badge and pyproject.toml to v0.40.16

## [0.40.15] - 2026-11-08

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Update Ollama upstream inference engine to v0.40.15
- ⬆️ Update Bashio to v0.19.0

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (gemini-4-argon) [Job: rev_65167e1e86, Verdict: CLEAN]
- 🏷️ Synchronized Web UI version badge and pyproject.toml to v0.40.15

## [0.8.0] - 2026-11-03

### Added
- **Live Chunked Streaming (`web_server.py` & `index.html`)**: Switched chat completions to HTTP/1.1 chunked streaming (`Transfer-Encoding: chunked`) with native `ReadableStream` decoding. Eliminates the 60s idle reverse proxy timeout on long generations (such as code generation on 35B models).
- **Mobile Reconnection Resilience (`SessionManager` & `/api/chat_resume`)**: Background worker thread buffers Ollama response tokens on the host. If a mobile 5G or Wi-Fi connection drops mid-stream, the generation continues uninterrupted and the browser automatically re-attaches and resumes via `/api/chat_resume?id=<message_id>&offset=<token_count>`.
- **Reasoning / Thinking Model Visualization**: Dedicated live-updating collapsible card (`🧠 Denkproces`) for reasoning models (e.g. `ornith-1.5:35b` / DeepSeek-R1) displaying thought steps in real time before code/content output.
- **LocalStorage State Persistence**: Multi-turn chat history and active in-flight requests persist in browser `localStorage`, seamlessly recovering conversations across browser restarts or page reloads.
- **Chat Management**: Added `🧹 Wis chat` button in the Web UI to reset conversation history cleanly.

---

## [0.7.3] - 2026-11-01

### Fixed
- **Strip Forwarded Transfer-Encoding Header (`web_server.py`)**: Fixed critical bug where `Transfer-Encoding: chunked` from HA Supervisor Ingress was forwarded in `requests` headers to Ollama while passing a decoded `bytes` body, causing Ollama's Go HTTP server to reject or hang on malformed chunk framing.
- **Conversational Multi-Turn Memory (`index.html`)**: Added `chatHistory` array to `sendMessage()` so chat turns preserve conversational context and support both `/api/chat` and `/api/generate` responses.

---

## [0.7.2] - 2026-11-01

### Added
- **Direct LAN Port Mapping (`8099/tcp`)**: Added direct port `8099` mapping to allow opening the Web UI directly on the local network (`http://<ha-ip>:8099/`), bypassing Home Assistant Ingress iframes.

### Fixed
- **Ingress Chunked Request Body Decoding (`web_server.py`)**: Fixed critical bug where Home Assistant Supervisor Ingress proxies POST request bodies with `Transfer-Encoding: chunked`. Previously, `web_server.py` only checked `Content-Length`, forwarding empty payload `data=None` to Ollama which caused Ollama to wait until a 300s read timeout occurred.

---

## [0.7.1] - 2026-11-01

### Added
- **Mobile-First Responsive Web UI (`index.html`)**: HTML `<form>` submission handling to support mobile touch virtual keyboards (Android Gboard / iOS) on Enter/Go key.
- **In-Chat Diagnostics**: Replaced browser `alert()` popups with in-chat diagnostic messages for model loading, connection testing, and deletion.
- **Auto-Selection**: Guaranteed selection of default model (`qwen2.5:7b`) on initial dropdown populate across mobile WebViews.
- **Cache-Busting & Version Header**: Integrated `v0.7.1` version badge and no-cache meta tags to prevent stale WebView asset caching.

### Fixed
- **CORS Preflight (`web_server.py`)**: Added full `do_OPTIONS` handler with `Access-Control-Allow-Origin: *` to prevent `Error: Failed to fetch` on browser JSON requests.
- **Stream Stalling & Framing**: Fixed unchunked HTTP stream hang by delivering clean buffered responses with explicit `Content-Length`.
- **Ingress Path Normalization**: Automatically strips redundant leading slashes (`//api/chat` -> `/api/chat`) passed by Home Assistant Ingress.

### Changed
- **Default Resource Allocation**: Set `context_length: 8192` and `num_parallel: 1` as standard to avoid VRAM over-allocation and 5-minute allocation timeouts on shared Intel Arc memory.

---

## [0.7.0] - 2026-11-01

### Added
- **Ollama Core Upgrade**: Upgraded base engine to official Ollama `v0.40.13` (October 2026).
- **Mesa Vulkan 26 Drivers**: Integrated `ppa:ernstp/mesarc` delivering Mesa 26.2 for Intel Arrow Lake (ARL) Xe-LPG graphics support.
- **Unified Host Memory**: Enabled `GGML_VK_PREFER_HOST_MEMORY=1` allowing iGPU to access the full 48 GB host RAM (41.1 GiB available).
- **Elimination of llvmpipe**: Explicit ICD configuration via `VK_DRIVER_FILES` and `GGML_VK_VISIBLE_DEVICES="0"` to completely disable software CPU rendering.
- **Persistent Shader Cache**: Mapped `MESA_SHADER_CACHE_DIR="/share/ollama_models/.mesa_cache"` on persistent NVMe storage.
- **Flash Attention & KV-Cache**: Enabled `OLLAMA_FLASH_ATTENTION=1` with `OLLAMA_KV_CACHE_TYPE=q8_0` for 50% reduced context memory usage.
- **Open Knowledge Format (OKF v0.2)**: Comprehensive knowledge bundle documenting architecture invariants, memory bounds, watchdog supervision, and performance tuning.
- **Automated Verification Harness**: Added `scripts/setup.sh`, manifest validation, OKF validation, security audits, and automated pytest suite.
