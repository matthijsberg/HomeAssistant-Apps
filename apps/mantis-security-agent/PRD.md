# Mantis Security Agent v1.2.0 — Product Requirements & Architecture Spec

**Status:** Draft (Phase 1 — Pending User Sign-Off on Open Decisions)  
**Target Version:** `1.2.0` (SemVer `MINOR` bump from `1.1.11`)  
**Authoritative Repo:** `/config/projects/HomeAssistant-Apps/apps/mantis-security-agent`  
**Workflow Path:** Full Path (`collaborative-software-development`)  
**Origin:** Architectural adaptations synthesized from `semgrep/defending-code-harness`, `torayeff/codeminder`, and `usestrix/strix`.

---

## 0. Open Decisions & Recommended Defaults

Because the interactive `clarify` prompt timed out, this spec uses the following **recommended defaults**. Confirm or override any of these before Phase 3 implementation starts:

1. **Authoritative Source of Truth:** `/config/projects/HomeAssistant-Apps/apps/mantis-security-agent` (`1.1.11`). *(Note: `/config/addons/mantis-security-agent` is a stale dirty `1.1.2` checkout and should be synced/retired; clarify whether standalone `matthijsberg/mantis-security-agent` still needs mirroring.)*
2. **Dependency & IaC CVE Scanner:** **Trivy** (`vuln,misconfig`, DB cached in `/data/cache/trivy`, offline fail-open fallback). *(Alternative: `osv-scanner` for lockfile CVEs only, or keeping CVE scanning external in CI.)*
3. **AST Context Slicer:** **Python stdlib `ast` + structured block/regex fallback** for `.js`, `.ts`, `.sh`, `.yaml` (zero new Python/C dependencies, zero Semgrep dependency conflict). *(Alternative: `tree-sitter` + multi-language grammar packs.)*
4. **Threat Model & FP-Rule Storage:** **Hybrid** — read repo-local `THREAT_MODEL.md` / `.mantis-fp-rules.yaml` when present on `:ro` mounts; otherwise bootstrap, store, and reuse in Mantis OKF v0.2 (`knowledge.db`) + `/data/cache/threat_models/`.
5. **LLM Cost Bounding:** **Deterministic dedup first -> batched adversarial verification + precondition triage (`triage` model) -> patch synthesis only on verified `CRITICAL`/`HIGH`/`ERROR` clusters (cap 10)**.

---

## 1. Problem Statement & Motivation

In `v1.1.11`, Mantis executes deterministic scanners (`semgrep`, `gitleaks`, `shellcheck`, `hadolint`, `surface/extractor.py`) and immediately marks every lead `"statically_confirmed"`. In `critic_and_patch`, it sends only `title + cwe + file:line + 1-line rationale` (no surrounding function or caller/callee context) for up to 5 leads, checks proposed patches only with `git apply --check`, and runs one `deep` summary call over raw un-deduplicated leads.

This creates four concrete gaps:
1. **Blind LLM triage/patching:** Without surrounding AST/call-graph context, the LLM cannot see upstream sanitization, HA Ingress auth gates, or parameter types, causing false positives and broken diff hunks.
2. **No persistent threat-model or FP anchoring:** Trust boundaries rely on an ad-hoc `context` string plus a hardcoded `CWE-939` rule in `server.py`. Known HAOS non-issues keep reappearing in scheduled biweekly audits.
3. **No adversarial verification, root-cause dedup, or precondition ranking:** Duplicate leads across lines/routes inflate finding counts, and severity reflects raw scanner heuristics rather than actual reachability and preconditions.
4. **Missing automated CVE pre-pass, TOCTOU snapshot lock, and SARIF output:** Dependency CVEs are checked manually at release time, files could drift between `waiting_confirmation` and Ingress approval, and reports are not directly consumable by GitHub Code Scanning.

---

## 2. Invariants & Non-Goals

### Hard Invariants (Unchanged from v1.x)
- **Zero host execution / read-only mounts:** Mantis remains an unprivileged HAOS container (`addons:ro`, `homeassistant_config:ro`, `all_addon_configs:ro`, `share:ro`, no Docker socket, `privileged: []`). No target code, tests, or PoCs are executed inside Mantis.
- **Secret redaction before egress:** Every code slice, threat-model snippet, and finding payload passes through `redact_secrets()` before leaving the container or hitting Langfuse.
- **Operator egress approval:** No LLM call executes for a non-auto-approved target without explicit Ingress confirmation and budget checks (`budgets.*`).
- **Backward-compatible MCP API:** Existing MCP tools (`mantis_review_diff`, `mantis_start_audit`, `mantis_get_report`, `mantis_cancel_audit`, `mantis_list_jobs`, `mantis_advise`, `mantis_export_okf`, `mantis_import_okf`) retain all required fields and behavior.

### Explicit Non-Goals for v1.2.0
- **No dynamic sandbox / PoC execution inside Mantis:** Live DAST, Playwright, and HTTP proxy testing remain external via `usestrix/strix` CLI/CI.
- **No live file mutation on target repos:** Mantis proposes unified diffs checked with `git apply --check`; applying patches and running test suites happen on the operator/Hermes side.

---

## 3. Architecture & Feature Specification (v1.2.0)

### 3.1 Pipeline Flow (Updated `execute_campaign_job`)

```text
[1] Snapshot Lock & Pre-Pass (0% -> 25%)
    - Verify snapshot_ids match approval-time snapshot_ids (abort on drift)
    - Load Threat Model + FP rules (repo-local -> OKF/cache -> optional bootstrap)
    - Run deterministic scanners: Semgrep + Gitleaks + ShellCheck + Hadolint + Trivy + Surface Extractor

[2] Deterministic Deduplication & Clustering (25% -> 40%)
    - Apply deterministic FP rules & threat-model suppressions
    - Collapse same-(file, CWE/rule) within <= 10 lines
    - Group identical missing-control patterns across files into root-cause clusters

[3] AST Context Slicing (40% -> 50%)
    - Extract 1-hop slice (containing function + callers + callees + decorators/routes)
    - Redact secrets per slice; cap slice size (default 6 KB / finding)

[4] Batched Adversarial Verification & Precondition Triage (50% -> 75%)
    - Adversarial verifier (triage model) assumes each cluster is an FP until disproven
    - Precondition rubric (reachability, attacker_control, preconditions, auth, read/write, blast_radius)
    - Assigns verification state + calibrated_severity

[5] Root-Cause Patch Synthesis & Executive Deep Assessment (75% -> 95%)
    - Generate minimal unified diffs for verified CRITICAL/HIGH/ERROR clusters (cap 10)
    - Validate via git apply --check
    - Executive assessment (deep model) grounded in verified clusters + deployment surface

[6] Reporting, SARIF 2.1.0 & OKF Indexing (95% -> 100%)
    - Persist findings, calibrated summary, Markdown report, and SARIF 2.1.0 JSON
    - Record verified Vulnerability Patterns & Threat Boundaries into OKF v0.2
```

---

### 3.2 Component Specifications

#### A. AST & 1-Hop Context Slicer (`harness/slicer.py`)
Adapted from `torayeff/codeminder` (`Slicer` + `DependencyGraph`), redesigned without external parser bloat:
- **Python (`.py`):** Uses stdlib `ast` to index all module functions/async functions/methods, line ranges (`lineno`..`end_lineno`), decorators (e.g. `@app.get`, `@router.post`), local imports, and call expressions (`ast.Call`).
  - Given `(file_path, start_line)`: finds the innermost containing function/class, 1-hop **callers** (same file + local repo imports referencing it), and 1-hop **callees** (functions defined in the same repo called inside it).
- **Non-Python fallback (`.js`, `.ts`, `.tsx`, `.sh`, `.yaml`, `Dockerfile`):** Extracts the enclosing brace/function/service block plus `+-20` context lines and matching route/entrypoint headers.
- **Safety caps:**
  - Skips denied paths (`is_path_denied`) and files `> 512 KB`.
  - Truncates assembled slices deterministically at `max_chars` (default `6000` chars per cluster) with explicit truncation markers.
  - Passes output through `redact_secrets()` before LLM inclusion.
- **Integration with `mantis_review_diff`:** When `repo_path` is passed to `mantis_review_diff`, resolve slices for changed hunks and run optional `triage` LLM verification if findings are flagged or `--deep` context is requested (preserving fast deterministic checks when `repo_path` is omitted).

#### B. Threat Model & False-Positive Rules (`harness/threat_model.py`)
Adapted from `semgrep/defending-code-harness` (`THREAT_MODEL.md` + `fp-rules`) and `vendor/mantis/mantis-threat-model`:
- **Resolution order per target:**
  1. **Repo-local:** `<target>/THREAT_MODEL.md` (and optional `<target>/.mantis-fp-rules.yaml` or `.mantis-fp-rules.txt`).
  2. **Cached / OKF:** `/data/cache/threat_models/<target_slug>.md` or OKF `Threat Boundary` concepts in `knowledge.db` matching `resource`.
  3. **Auto-bootstrap (when missing & LLM available):** After egress approval, generate a concise structured `THREAT_MODEL.md` from `build_deployment_manifest(target_dir)` + `README.md` / `ARCHITECTURE.md` (assets, entry points, Ingress/auth assumptions, trusted inputs, explicit non-issues), cache it under `/data/cache/threat_models/<target_slug>.md`, and index key boundaries into OKF (`trust_tier: unverified`).
- **Schema for `.mantis-fp-rules.yaml` (optional repo file):**
  ```yaml
  rules:
    - id: ha-ingress-internal-url
      cwe: ["CWE-939", "CWE-918"]
      path_glob: "**/*.py"
      when_context_contains: ["ingress", "haos"]
      disposition: "info"   # suppress | info
      reason: "Calls target internal HA Core / Supervisor API behind Ingress."
  ```
- Replaces the hardcoded `CWE-939` branch in `server.py` with the built-in HAOS default FP profile + target-specific rules.

#### C. Root-Cause Dedup, Adversarial Verifier & Precondition Calibration (`harness/triage.py`)
Adapted from `defending-code-harness` (`/triage` + blog post §4–§5) and `vendor/mantis/{mantis-dedupe,mantis-critic,mantis-calibrate}`:
- **Deterministic Dedup (`deduplicate_leads`):**
  1. Normalize `(rel_path, cwe, check_id)`.
  2. Merge leads in the same file + same normalized rule/CWE within `<= 10` lines.
  3. Group cross-file leads sharing the exact same `check_id` / rule into a `root_cause_cluster` (preserving `locations: [...]` so every affected line/file remains visible without spamming the LLM).
- **Batched Adversarial Verification & Precondition Rubric (`verify_and_calibrate_clusters`):**
  - Batches up to 6 clusters per `triage` LLM call (including each cluster's 1-hop AST slice + active `THREAT_MODEL.md` summary).
  - System prompt enforces an **adversarial false-positive-first stance**: look for upstream auth, Ingress gating, schema validation, constant inputs, or test/fixture-only paths (`tests/`, `fixtures/`).
  - Structured JSON output per cluster (with JSON Schema injected into system instruction + reasoning token headroom per project LLM standards):
    - `verdict`: `"confirmed"` | `"dismissed_fp"` | `"uncertain"`
    - `dismissal_reason`: string (empty when confirmed)
    - `preconditions`: `{reachability, attacker_control, preconditions_count, auth_required, read_vs_write, blast_radius}`
    - `calibrated_severity`: `"CRITICAL"` | `"HIGH"` | `"MEDIUM"` | `"LOW"` | `"INFO"`
    - `root_cause_summary`: concise 1–2 sentence technical explanation
  - Maps onto finding fields:
    - `verification`: `"adversarially_confirmed"` | `"dismissed_fp"` | `"statically_confirmed"` (if LLM skipped/offline)
    - `original_severity` preserved alongside calibrated `severity`.
    - `occurrences`: list of `{file, start_line, end_line}` for clustered duplicates.
- **Fail-open safety:** If LLM JSON parsing fails or provider is unconfigured, findings fall back cleanly to `"statically_confirmed"` with deterministic dedup still applied.

#### D. Trivy Dependency & IaC Scanner (`scanners/trivy_runner.py`, `Dockerfile`)
Adapted from `torayeff/codeminder`:
- **Dockerfile:** Install pinned `trivy` binary (multi-arch `amd64`/`arm64` via `ARG TARGETARCH`, SHA-256 verified) and set `TRIVY_CACHE_DIR=/data/cache/trivy`.
- **Execution (`run_trivy`):**
  - Runs `trivy fs --format json --quiet --scanners vuln,misconfig --skip-dirs .git,.venv,venv,node_modules,__pycache__ <target_dir>`.
  - Offline/cache logic: If `/data/cache/trivy/db/trivy.db` exists and is `< 24h` old, pass `--skip-db-update`. If DB is absent and network update fails, log warning and return `[]` (never crash the pre-pass).
  - Normalizes `Vulnerabilities` (package, installed/fixed version, CVE/CWE, severity) and `Misconfigurations` (ID, title, start/end line, severity) into Mantis's lead schema.
- **Config option (`config.yaml`):** Add `scanners.trivy_enabled: true` and `scanners.trivy_offline: false` so operators can toggle DB refresh behavior in air-gapped setups.

#### E. Snapshot-Bound Approval & TOCTOU Lock (`server.py`, `harness/jobs.py`)
Adapted from `usestrix/strix` (`--dry-run` + `--approve-sha256`):
- Persist `snapshot_ids` in `jobs` (already present in schema) and display `snapshot_ids` + `manifest_hash` in the Ingress approval card (`ui/index.html`).
- At the start of `execute_campaign_job(job_id)` (both after manual Ingress `api_approve_job` and on `auto_approve`):
  - Recompute `compute_snapshot_id` for every `local_path` target and compare against `job["snapshot_ids"]`.
  - On mismatch, abort before any LLM egress (`status: "failed"`, `stage: "snapshot_drift"`, `error_message: "Target files changed since egress approval; re-submit audit"`).
- Optional `expected_manifest_hash` parameter on `POST /api/approve/{job_id}` so the UI/API binds approval to the exact reviewed manifest.

#### F. SARIF 2.1.0 Export & UI Updates (`harness/sarif.py`, `server.py`, `ui/index.html`)
Adapted from `defending-code-harness` (`bin/vp-sandboxed sarif`) and `strix` (`findings.sarif`):
- **`harness/sarif.py` (`build_sarif_report(job)`):**
  - Emits valid SARIF 2.1.0 JSON (`tool.driver.name = "Mantis Security Agent"`, `version = "1.2.0"`, `rules[]`, `results[]`).
  - Maps `CRITICAL`/`HIGH`/`ERROR` -> `"error"`, `MEDIUM`/`WARNING` -> `"warning"`, `LOW`/`INFO` -> `"note"`.
  - Marks `dismissed_fp` findings using standard SARIF `suppressions: [{kind: "inSource"|"external", justification: dismissal_reason}]` (or omits them when `include_dismissed=false`).
- **Endpoints & MCP Tool:**
  - New HTTP endpoint: `GET /api/jobs/{job_id}/sarif` (returns `application/sarif+json`).
  - New MCP tool: `mantis_get_sarif(job_id, include_dismissed=False)`.
- **Ingress UI (`ui/index.html`):**
  - Show `snapshot_id` and `manifest_hash` on pending approval cards.
  - Display `verification` badge (`adversarially_confirmed`, `statically_confirmed`, `dismissed_fp`), precondition breakdown, and `SARIF` download button in the report modal.
  - Add a collapsible "Dismissed False Positives" section so verified findings stay uncluttered while dismissals remain auditable.

---

## 4. Hermes-Side Companion Protocol (Outside Mantis Container)

Because Mantis is strictly read-only, the **Verification Ladder** from `defending-code-harness` is executed by Hermes (or CI) when remediating Mantis findings in local worktrees:
1. Read Mantis report (`mantis_get_report` / `mantis_get_sarif`).
2. Write a **failing regression test** proving the vulnerability exists in the target repo.
3. Apply Mantis's `suggested_patch` (or author fix).
4. Verify test suite + linters pass.
5. Run a **fresh-context adversarial bypass check** (`delegate_task`) against the diff ("craft one input/route path that still hits the vulnerable sink").
6. Run a **fresh-context diff minimizer** + sibling-callsite variant sweep across the repo.
7. Before committing, run `mantis_review_diff` (with `repo_path` when inside Mantis allow-list) to confirm `CLEAN`.

External **Strix** DAST runs (`strix -n -t ./openapi.yaml -t https://...`) remain standalone on dev/CI runners; future minor updates can add `mantis_import_sarif` to ingest live Strix findings into OKF.

---

## 5. Harness² (C1–C8) Layer Mapping

- **C1 System Prompt:** Adversarial skeptic triage prompt + evidence-first precondition ordering + minimal root-cause diff prompt.
- **C2 Guardrails:** Snapshot-bound TOCTOU abort before egress; `redact_secrets()` on all slices & threat models; read-only container boundary preserved.
- **C3 Memory:** OKF v0.2 `Threat Boundary` + `Vulnerability Pattern` persistence in `knowledge.db` + `/data/cache/threat_models/`.
- **C4 Tool Guidance:** New `mantis_get_sarif` MCP tool; `mantis_review_diff` slice enrichment when `repo_path` is provided; `summary` metrics include `dismissed_fp` and `clusters_total`.
- **C5 Subagents:** Hermes-side fresh-context bypass & simplification passes via `delegate_task`.
- **C6 Skills:** Update `homeassistant-addon-development` / `collaborative-software-development` references after v1.2.0 ship if workflow changes.
- **C7 Deterministic Scripts:** `harness/slicer.py`, `harness/triage.py` (dedup), `harness/sarif.py`, `scanners/trivy_runner.py`, and full `pytest` unit + integration suite.
- **C8 Plugins & Middleware:** FastAPI `/api/jobs/{job_id}/sarif` + Ingress UI badges & manifest hash binding + Langfuse tracing for new triage/threat-model calls.

---

## 6. Files to Add / Modify (`apps/mantis-security-agent`)

- **New modules:**
  - `harness/slicer.py` — Python `ast` + regex/block 1-hop context slicer
  - `harness/threat_model.py` — Threat model & FP-rule loader/bootstrapper
  - `harness/triage.py` — Deterministic dedup, clustering, batched adversarial verifier & precondition rubric
  - `harness/sarif.py` — SARIF 2.1.0 serializer
  - `scanners/trivy_runner.py` — Trivy `vuln,misconfig` runner with cache/offline handling
- **Modified modules:**
  - `Dockerfile` — Add pinned `trivy` binary + `/data/cache/trivy`
  - `config.yaml` — Bump `version: "1.2.0"`, add `scanners` options (`trivy_enabled`, `trivy_offline`, `patch_cap`)
  - `harness/stages.py` — Wire `run_trivy` into `run_deterministic_prepass`; support structured JSON schema + thinking-token headroom in `_dispatch_llm`
  - `server.py` — Snapshot TOCTOU guard, threat-model loading, dedup -> slice -> adversarial triage -> patch pipeline, `mantis_get_sarif` MCP tool, `/api/jobs/{job_id}/sarif` endpoint, `version="1.2.0"`
  - `ui/index.html` — `snapshot_id`/`manifest_hash` display, verification badges, precondition summary, collapsible FP section, SARIF download
  - `ARCHITECTURE.md`, `README.md`, `CHANGELOG.md` — Document v1.2.0 stages, Trivy, SARIF, and threat model flow

---

## 7. Verification & Test Plan (Phase 3 Gate)

All tests must pass with zero network calls or fabricated production telemetry (fixtures only inside `tests/`):
1. **`tests/test_slicer.py`:** Python `ast` 1-hop caller/callee + decorator extraction across single and multi-file fixtures; JS/Bash block fallback; secret redaction on extracted slices; `>512 KB` skip & truncation bounds.
2. **`tests/test_threat_model.py`:** Repo-local `THREAT_MODEL.md` + `.mantis-fp-rules.yaml` precedence over OKF cache; CWE/path/context FP matching; no-anchor YAML safety.
3. **`tests/test_triage.py`:** Deterministic dedup (within-10-lines collapse, cross-file cluster grouping); batched adversarial LLM mock verifying `dismissed_fp` vs `adversarially_confirmed` + precondition severity recalibration; fail-open fallback on malformed LLM output.
4. **`tests/test_trivy_runner.py`:** Parsing real Trivy JSON schema for `Vulnerabilities` and `Misconfigurations`; offline cache `--skip-db-update` flag selection; fail-open return `[]` when binary/DB missing.
5. **`tests/test_sarif.py`:** Valid SARIF 2.1.0 output validated against `jsonschema` (already in `requirements.txt`!), severity mapping, and suppression encoding for `dismissed_fp`.
6. **`tests/test_server_mcp.py`:** End-to-end campaign pipeline with mocked LLM transport, TOCTOU `snapshot_drift` abort test, `mantis_get_sarif` MCP call, `/api/jobs/{id}/sarif` HTTP test, and `mantis_review_diff` with `repo_path` slicing.
7. **Live HAOS Container Staging (Phase 6 pre-commit gate):** Sync to `/addons/`, `ha store reload && ha apps update local_mantis_security_agent`, verify live `trivy` + `semgrep` + `gitleaks` + MCP + Ingress UI + `ha apps stats` before committing or tagging `v1.2.0`.
