# Mantis Security Agent — Home Assistant Add-on

Autonomous, sandboxed code & configuration security auditing service based on Google Mantis (`google/mantis`), exposing a Model Context Protocol (MCP) server for Hermes Agent, multi-agent workflows, and developer CI.

---

## Features

- **Static-First & Zero Host Execution**: No target code or untrusted scripts run on the Home Assistant OS host.
- **Deterministic Pre-Pass**: Combines Semgrep CE, Gitleaks secret detection, ShellCheck, Hadolint, Trivy (CVEs & IaC misconfigurations), and a custom Home Assistant deployment-surface extractor.
- **Threat-Model & AST Slicing**: Resolves repo-local `THREAT_MODEL.md` / `.mantis-fp-rules.yaml` or OKF-cached boundaries, deduplicates root-cause clusters, and extracts 1-hop Python AST / block context slices before adversarial LLM verification & precondition calibration.
- **Human Egress Approval (`confirm` mode)**: No code leaves the host without explicit operator approval via the Home Assistant Ingress web panel, bound to `manifest_hash` and `snapshot_ids` (aborting on TOCTOU `snapshot_drift`).
- **MCP Server & SARIF 2.1.0**: Native JSON-RPC 2.0 interface supporting synchronous PR reviews (`mantis_review_diff`), asynchronous repo campaigns (`mantis_start_audit`), and SARIF 2.1.0 exports (`mantis_get_sarif`).
- **Read-Only Invariant**: All repository mounts are read-only; remediation patches are returned strictly as unified diffs verified with `git apply --check`.

---

## MCP Tools

- `mantis_review_diff`: Fast synchronous security review of a git diff/patch (with optional `repo_path` 1-hop AST context slicing).
- `mantis_start_audit`: Asynchronous deep security campaign across repos or HA configs.
- `mantis_get_report`: Poll status, retrieve findings, and inspect advisory report.
- `mantis_get_sarif`: Export audit results as SARIF 2.1.0 JSON (optionally including dismissed false positives as suppressions).
- `mantis_cancel_audit`: Cancel an active or waiting audit job.
- `mantis_list_jobs`: List recent security review jobs with metrics and status.
- `mantis_advise`: Query OKF v0.2 security guidance and trust boundaries.
- `mantis_export_okf` / `mantis_import_okf`: Exchange OKF v0.2 concept bundles.
