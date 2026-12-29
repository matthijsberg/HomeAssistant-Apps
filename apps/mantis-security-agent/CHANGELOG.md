# Changelog

All notable changes to the Mantis Security Agent are documented in this file.

## [1.2.0] - 2026-12-29

## What’s changed

## 🚀 New features

- 🚀 Added Python stdlib AST & non-Python block 1-hop context slicer (`harness/slicer.py`) feeding caller/callee/decorator context into campaign triage, patch synthesis, and `mantis_review_diff(repo_path=...)`
- 🚀 Added hybrid threat-model & false-positive rule engine (`harness/threat_model.py`) supporting repo-local `THREAT_MODEL.md` / `.mantis-fp-rules.{yaml,txt}`, OKF cache, and surface-grounded bootstrapping
- 🚀 Added deterministic root-cause deduplication and batched adversarial skeptic verification + precondition-based severity calibration (`harness/triage.py`)
- 🚀 Added Trivy `v0.77.0` (`vuln,misconfig`) scanner (`scanners/trivy_runner.py`) with offline `/data/cache/trivy` DB caching and fail-open fallback
- 🚀 Added SARIF 2.1.0 export (`harness/sarif.py`), `mantis_get_sarif` MCP tool, and `GET /api/jobs/{job_id}/sarif` endpoint (with `include_dismissed` suppression support)
- 🚀 Upgraded Ingress Web UI (`ui/index.html`) with `manifest_hash` / `snapshot_ids` cards, verification & precondition badges, collapsed dismissed false positives, and one-click SARIF download

## 🛡️ Security

- 🛡️ Added TOCTOU `snapshot_drift` verification before campaign execution and optional `manifest_hash` binding on `POST /api/approve/{job_id}`
- 🛡️ Enforced `_NoAnchorLoader` YAML parsing and secret redaction across sliced code, threat models, and triage prompts
- 🛡️ Raised LLM completion token headroom (`max_tokens=8192`) in `harness/stages.py` to prevent reasoning-token truncation on structured JSON responses

## 🧰 Maintenance

- 🧰 Added `PRD.md` v1.2.0 architecture specification and expanded test coverage to 151 tests across all new and hardened modules
- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_5640671be5`, Verdict: CLEAN]

## [1.1.11] - 2026-12-23

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Consolidated Dependabot PR #30 updates (verified via `uv pip compile` on Python 3.11 + full pytest suite): `uvicorn==0.58.0`, `semgrep==1.190.0`, `pyyaml==6.0.5`, and `python-multipart==0.0.37`

## 🛡️ Security

- 🛡️ Upgraded `pyyaml` from `6.0.4` to `6.0.5` (`CVE-2026-142207` remediation)

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_3bc8da17d0`, Verdict: CLEAN]

## [1.1.10] - 2026-12-13

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Consolidated Dependabot PR #26 updates (verified via `uv pip compile` on Python 3.11 + full pytest suite): `uvicorn==0.56.0` and `semgrep==1.189.0`
- ⬆️ Upgraded Gitleaks source builder toolchain to `golang:1.27.5-bookworm`

## 🛡️ Security

- 🛡️ Upgraded `github.com/klauspost/compress` from `v1.18.7` to `v1.20.2` in the Gitleaks source build, remediating HIGH `CVE-2026-116591`
- 🛡️ Removed unused build-only `python3-pip` apt package and uninstalled `pip` from `/opt/venv` after dependency installation, removing the vendored `pip/_vendor/bom.cdx.json` `setuptools@70.3.0` (`CVE-2025-47273`) metadata from the runtime image

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent [Job: `rev_5834592f9d`, Verdict: CLEAN]

## [1.1.9] - 2026-12-06

## What’s changed

## ⬆️ Dependency updates

- ⬆️ Consolidated Dependabot PR #25 updates (verified via `uv pip compile` on Python 3.11 + full pytest suite): `uvicorn==0.55.0`, `httpx==0.29.0`, and `semgrep==1.188.0`

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_f569cd81b9`, Verdict: CLEAN]

## [1.1.8] - 2026-11-29

## What’s changed

## 🚀 New features

- 🚀 Added optional, fail-open Langfuse LLM tracing (`harness/langfuse_tracer.py`) wired into `harness/stages.py` (`call_llm`), asynchronously reporting secret-redacted prompts, responses, models, token counts, latencies, and errors under `environment: mantis`
- 🚀 Added optional `langfuse` configuration block (`base_url`, `public_key`, `secret_key`) in `config.yaml` and `run.sh` (inactive when unconfigured)

## 🧰 Maintenance

- 🧰 Resolved ShellCheck SC2155 warning in `run.sh`
- 🛡️ Verified clean security diff review via Mantis Security Agent (`gemini-4-argon`) [Job: `rev_9391790163`, Verdict: CLEAN]

## [1.1.7] - 2026-11-29

## What’s changed

## 🛡️ Security

- 🛡️ Switched bundled `gitleaks` v8.30.1 to a multi-stage source build using `golang:1.27.4-bookworm` with patched Go modules (`github.com/klauspost/compress@v1.18.7`, `golang.org/x/crypto`, `golang.org/x/sys`, `golang.org/x/text`, `github.com/ulikunitz/xz`, `github.com/nwaples/rardecode/v2`), remediating `CVE-2026-63209` and 40+ Go stdlib/module CVEs

## 🧰 Maintenance

- 🛡️ Verified clean security diff review via Mantis Security Agent (gemini-4-argon) [Job: rev_b206f7d6c9, Verdict: CLEAN]

## [1.1.6] - 2026-11-29

### Security
- Replaced dynamic SQL query strings in `harness/okf.py` (`query_okf_concepts`) and `harness/jobs.py` (`update_job_status`) with static parameterized SQL queries, resolving Semgrep CWE-89 finding and adding SQL injection regression tests.

### Changed
- Enabled `shellcheck -x -P SCRIPTDIR` in `scanners/shellcheck_runner.py` so sourced shell libraries are followed accurately, eliminating false-positive SC1091/SC2034 noise in audit campaigns.
- Consolidated Dependabot PR #24 Python dependency updates (verified via `uv pip compile` on Python 3.11): `pydantic==2.14.4`, `pyyaml==6.0.4` (fixes merge-key DoS `#937`), and `semgrep==1.187.0`.

## [1.1.5] - 2026-11-22

### Security
- Upgraded bundled Gitleaks binary from `v8.24.0` to `v8.30.1` (SHA-256 verified), remediating 1 CRITICAL (`CVE-2025-68121`) and 40 HIGH Go stdlib/crypto CVEs.
- Upgraded `pip` and `setuptools` inside `/opt/venv` during image build to remediate `CVE-2024-6345` and `CVE-2025-47273`.

## [1.1.4] - 2026-11-22

### Changed
- Upgraded `semgrep` from `1.185.0` to `1.186.0` (Dependabot PR #23, verified compatible with `uv pip compile` on Python 3.11 and full test suite).
- Verified clean security diff review via Mantis Security Agent (`rev_70f5855974`, Verdict: CLEAN).

## [1.1.3] - 2026-11-19

### Changed
- Consolidated Dependabot Python dependency updates (compatible with `semgrep==1.185.0`): `fastapi==0.141.1` (`starlette==1.10.0`), `uvicorn==0.54.0`, `pydantic==2.14.3`, `httpx==0.28.1`, `httpx-sse==0.4.3`, `semgrep==1.185.0`, `pyyaml==6.0.3`, `yamllint==1.38.0`, `aiofiles==25.1.0`, `jsonschema==4.25.1`, `python-multipart==0.0.34`.

## [1.1.2] - 2026-11-16

### Added
- OpenRouter provider support (including `z-ai/glm-5.3`), provider credential/base URL resolution from `APP_OPTIONS["providers"]` / environment, and executive deep AI assessment in audit reports.
- `auto_approve_scheduled_paths` add-on option (default `[]`) allowing unattended scheduled audits only for explicitly allow-listed paths.

### Changed
- Excluded `.venv`, `node_modules`, `.git`, `vendor`, and cache directories from snapshot hashing and Semgrep SAST scans, and capped file reads at 512 KB.
- Limited inline triage patch synthesis to top 5 CRITICAL/HIGH/ERROR findings per run.

## [1.1.1] - 2026-11-02

### Changed
- Dependency security reconciliation: upgraded `jinja2` to `3.1.6` and `python-multipart` to `0.0.33`, remediating 32 dependency CVEs.
- Removed unused external `mcp` SDK dependency in favor of native FastAPI JSON-RPC MCP implementation, resolving version constraint deadlock with `semgrep`.
- Verified clean build and full test suite pass (13/13 tests) against Python 3.11 Debian Bookworm target.
- Verified zero CVEs and clean security audit via OSV.dev.

## [1.1.0] - 2026-10-13

### Added
- Native MCP JSON-RPC 2.0 interface supporting synchronous diff reviews (`mantis_review_diff`) and security campaigns.
- Open Knowledge Format (OKF v0.2) integration with automated concept extraction.
- Gitleaks v8.24.0 integration for deterministic secret scanning.
