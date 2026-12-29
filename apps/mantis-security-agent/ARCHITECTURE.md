# Architecture Specification — Mantis Security Agent

**Component:** Home Assistant Add-on (`mantis_security_agent`)  
**Transport:** Model Context Protocol (MCP) Streamable HTTP (`/mcp`) & Legacy SSE (`/sse`)  
**Ingress Web UI:** Home Assistant Ingress on port 8000 (`/`)  
**Security Model:** Static-first, read-only Supervisor mounts, zero host execution, human-in-the-loop Ingress egress approval.

---

## 1. Boundary & File Isolation

The add-on operates as an unprivileged container with no Docker socket and no root host privileges.

```
Host Filesystem (HAOS)             Mantis Container Boundary
┌───────────────────────────┐     ┌────────────────────────────────────┐
│ /addons/ (local source)   │────▶│ /addons (read-only)                │
│ /homeassistant/ (config)  │────▶│ /homeassistant (read-only)         │
│ /addon_configs/           │────▶│ /addon_configs (read-only)         │
│ /share/projects/          │────▶│ /share (read-only)                 │
└───────────────────────────┘     └────────────────────────────────────┘
                                  Private Write-Isolated Paths:
                                  - /data/jobs.db (SQLite state queue)
                                  - /data/cache/ (OKF, Trivy DB, & threat model cache)
                                  - /data/workspaces/ (Ephemeral scratch)
```

---

## 2. v1.2.0 Campaign Pipeline & Egress Approval Flow

```text
1. mantis_start_audit -> validate_target_path -> compute_snapshot_id -> egress_manifest (manifest_hash)
2. Ingress UI / API approval binds manifest_hash -> execute_campaign_job verifies snapshot_ids (TOCTOU lock)
3. Deterministic Pre-Pass: Semgrep + Gitleaks + ShellCheck + Hadolint + Trivy + Deployment Surface Extractor
4. Threat Model & FP Rules: repo-local THREAT_MODEL.md/.mantis-fp-rules.yaml -> cache -> OKF -> LLM bootstrap
5. Deduplication & 1-Hop AST Slicing (harness/slicer.py) -> Batched Adversarial Verification & Precondition Rubric
6. Patch Synthesis (verified CRITICAL/HIGH/ERROR up to patch_cap) + git apply --check + Executive Deep Review
7. Calibrated Report + SARIF 2.1.0 (/api/jobs/<id>/sarif & mantis_get_sarif) + OKF v0.2 Indexing
```
