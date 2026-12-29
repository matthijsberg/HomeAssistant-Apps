import os
import json
import asyncio
import secrets
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

import server
from server import app
from harness.jobs import init_db, create_job, get_job, update_job_status
from harness.budget import check_and_update_budget as real_check_and_update_budget
from harness.snapshot import compute_snapshot_id
from harness.okf import init_okf_table, query_okf_concepts

client = TestClient(app)


def test_ingress_dashboard():
    response = client.get("/")
    assert response.status_code == 200
    assert "Mantis Security Agent" in response.text


def test_mcp_initialize():
    assert app.version == "1.2.0"
    payload = {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "initialize",
        "params": {}
    }
    response = client.post("/mcp", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["result"]["serverInfo"]["name"] == "mantis-security-agent"
    assert data["result"]["serverInfo"]["version"] == "1.2.0"


def test_mcp_tools_list():
    payload = {
        "jsonrpc": "2.0",
        "id": "2",
        "method": "tools/list",
        "params": {}
    }
    response = client.post("/mcp", json=payload)
    assert response.status_code == 200
    data = response.json()
    tools = [t["name"] for t in data["result"]["tools"]]
    assert "mantis_review_diff" in tools
    assert "mantis_start_audit" in tools
    assert "mantis_get_report" in tools
    assert "mantis_get_sarif" in tools


def test_mcp_review_diff_clean():
    diff_content = """
    --- a/math.py
    +++ b/math.py
    @@ -1,3 +1,3 @@
    -def add(a, b): return a - b
    +def add(a, b): return a + b
    """
    payload = {
        "jsonrpc": "2.0",
        "id": "3",
        "method": "tools/call",
        "params": {
            "name": "mantis_review_diff",
            "arguments": {"diff": diff_content}
        }
    }
    response = client.post("/mcp", json=payload)
    assert response.status_code == 200
    res_data = json.loads(response.json()["result"]["content"][0]["text"])
    assert res_data["status"] == "completed"
    assert res_data["verdict"] == "CLEAN"


def test_mcp_review_diff_flagged():
    bad_diff = """
    --- a/runner.py
    +++ b/runner.py
    @@ -1,2 +1,3 @@
    +import subprocess
    +subprocess.Popen(user_cmd, shell=True)
    """
    payload = {
        "jsonrpc": "2.0",
        "id": "4",
        "method": "tools/call",
        "params": {
            "name": "mantis_review_diff",
            "arguments": {"diff": bad_diff}
        }
    }
    response = client.post("/mcp", json=payload)
    assert response.status_code == 200
    res_data = json.loads(response.json()["result"]["content"][0]["text"])
    assert res_data["status"] == "completed"
    assert res_data["verdict"] == "FLAGGED"
    assert len(res_data["findings"]) >= 1
    assert res_data["findings"][0]["cwe"] == "CWE-78"


def test_resolve_provider_config_openrouter(monkeypatch):
    monkeypatch.setitem(server.APP_OPTIONS, "providers", {"openrouter": {"api_key": "test-openrouter-placeholder"}})
    cfg = server._resolve_provider_config({"provider": "openrouter", "model": "z-ai/glm-5.3"}, "deep")
    assert cfg["provider"] == "openrouter"
    assert cfg["model"] == "z-ai/glm-5.3"
    assert cfg["api_key"] == "test-openrouter-placeholder"
    assert cfg["base_url"] == "https://openrouter.ai/api/v1"


def test_auto_approve_scheduled_paths_default_blocked(monkeypatch):
    monkeypatch.setitem(server.APP_OPTIONS, "auto_approve_scheduled_paths", [])
    assert server._targets_match_auto_approve(["/homeassistant/projects/HomeAssistant-Apps/apps"]) is False

    monkeypatch.setitem(
        server.APP_OPTIONS,
        "auto_approve_scheduled_paths",
        ["/homeassistant/projects/HomeAssistant-Apps/apps"],
    )
    assert server._targets_match_auto_approve(["/homeassistant/projects/HomeAssistant-Apps/apps"]) is True
    assert server._targets_match_auto_approve(["/homeassistant/projects/HomeAssistant-Apps/apps/langfuse"]) is True
    assert server._targets_match_auto_approve(["/homeassistant/secrets"]) is False


def test_sarif_mcp_tool_and_http_endpoint():
    job_id = f"job_sarif_{secrets.token_hex(4)}"
    findings = [
        {
            "id": "A-sarif-001",
            "cwe": "CWE-78",
            "check_id": "python.subprocess-shell",
            "title": "Command injection via shell=True",
            "file": "app/runner.py",
            "start_line": 12,
            "end_line": 12,
            "severity": "CRITICAL",
            "rationale": "Untrusted command passed to subprocess with shell=True",
            "verification": "adversarially_confirmed",
            "source": "semgrep",
        },
        {
            "id": "A-sarif-002",
            "cwe": "CWE-79",
            "check_id": "python.xss-benign",
            "title": "Test fixture HTML output",
            "file": "tests/fixture.py",
            "start_line": 5,
            "end_line": 5,
            "severity": "INFO",
            "rationale": "Static test fixture",
            "verification": "dismissed_fp",
            "dismissal_reason": "Test-only fixture not exposed in production",
            "source": "semgrep",
        },
    ]
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": "/tmp/demo"}],
        status="completed",
        snapshot_ids={"/tmp/demo": "content:abc123"},
        db_path=server.JOBS_DB,
    )
    update_job_status(job_id, status="completed", progress=100, stage="report", findings=findings, db_path=server.JOBS_DB)

    # HTTP endpoint (default excludes dismissed)
    resp = client.get(f"/api/jobs/{job_id}/sarif")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/sarif+json")
    sarif = resp.json()
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["tool"]["driver"]["version"] == "1.2.0"
    assert len(sarif["runs"][0]["results"]) == 1
    assert sarif["runs"][0]["results"][0]["ruleId"] == "python.subprocess-shell"
    assert sarif["runs"][0]["results"][0]["level"] == "error"

    # HTTP endpoint with include_dismissed=true
    resp_all = client.get(f"/api/jobs/{job_id}/sarif?include_dismissed=true")
    assert resp_all.status_code == 200
    sarif_all = resp_all.json()
    assert len(sarif_all["runs"][0]["results"]) == 2
    dismissed_res = [r for r in sarif_all["runs"][0]["results"] if r["ruleId"] == "python.xss-benign"][0]
    assert dismissed_res["suppressions"][0]["kind"] == "external"
    assert "Test-only fixture" in dismissed_res["suppressions"][0]["justification"]

    # HTTP 404 on unknown job
    assert client.get("/api/jobs/nonexistent_job_xyz/sarif").status_code == 404

    # MCP mantis_get_sarif tool
    mcp_resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "sarif-1",
            "method": "tools/call",
            "params": {
                "name": "mantis_get_sarif",
                "arguments": {"job_id": job_id, "include_dismissed": True},
            },
        },
    )
    assert mcp_resp.status_code == 200
    mcp_sarif = json.loads(mcp_resp.json()["result"]["content"][0]["text"])
    assert mcp_sarif["version"] == "2.1.0"
    assert len(mcp_sarif["runs"][0]["results"]) == 2


def test_api_approve_job_manifest_hash_mismatch_and_valid(tmp_path, monkeypatch):
    repo_dir = tmp_path / "approve_repo"
    repo_dir.mkdir()
    (repo_dir / "main.py").write_text("print('ok')\n", encoding="utf-8")

    monkeypatch.setitem(server.APP_OPTIONS, "allow_list", [str(tmp_path)])
    executed_jobs = []

    async def fake_execute(jid: str):
        executed_jobs.append(jid)

    monkeypatch.setattr(server, "execute_campaign_job", fake_execute)

    # Start audit 1 -> waiting_confirmation
    start_resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "appr-1",
            "method": "tools/call",
            "params": {
                "name": "mantis_start_audit",
                "arguments": {"targets": [{"type": "local_path", "target": str(repo_dir)}]},
            },
        },
    )
    assert start_resp.status_code == 200
    start_data = json.loads(start_resp.json()["result"]["content"][0]["text"])
    job_id = start_data["job_id"]
    job = get_job(job_id, db_path=server.JOBS_DB)
    assert job is not None
    expected_hash = job["manifest_hash"]
    assert expected_hash

    # Mismatched manifest_hash -> 409
    bad_resp = client.post(f"/api/approve/{job_id}", json={"manifest_hash": "0000000000000000"})
    assert bad_resp.status_code == 409
    assert bad_resp.json()["detail"] == "Manifest hash mismatch"
    job_after_bad = get_job(job_id, db_path=server.JOBS_DB)
    assert job_after_bad is not None
    assert job_after_bad["status"] == "waiting_confirmation"
    assert executed_jobs == []

    # Valid manifest_hash -> 200 approved
    ok_resp = client.post(f"/api/approve/{job_id}", json={"manifest_hash": expected_hash})
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] == "approved"
    job_after_ok = get_job(job_id, db_path=server.JOBS_DB)
    assert job_after_ok is not None
    assert job_after_ok["status"] == "running"
    assert executed_jobs == [job_id]

    # Empty-body approval still works seamlessly
    start_resp2 = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "appr-2",
            "method": "tools/call",
            "params": {
                "name": "mantis_start_audit",
                "arguments": {"targets": [{"type": "local_path", "target": str(repo_dir)}]},
            },
        },
    )
    job_id2 = json.loads(start_resp2.json()["result"]["content"][0]["text"])["job_id"]
    empty_resp = client.post(f"/api/approve/{job_id2}")
    assert empty_resp.status_code == 200
    assert empty_resp.json()["status"] == "approved"
    assert executed_jobs == [job_id, job_id2]


def test_execute_campaign_job_toctou_snapshot_drift_aborts_before_llm(tmp_path, monkeypatch):
    repo_dir = tmp_path / "drift_repo"
    repo_dir.mkdir()
    target_file = repo_dir / "app.py"
    target_file.write_text("def hello():\n    return 'v1'\n", encoding="utf-8")

    snap_before, _ = compute_snapshot_id(repo_dir)
    job_id = f"job_drift_{secrets.token_hex(4)}"
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_dir.resolve())}],
        status="running",
        snapshot_ids={str(repo_dir.resolve()): snap_before},
        egress_manifest={
            "context": "HAOS add-on",
            "models": {
                "triage": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                "deep": {"provider": "gemini", "model": "gemini-2.5-pro", "api_key": "mock-key"},
            },
        },
        db_path=server.JOBS_DB,
    )

    # Mutate file AFTER approval snapshot was captured
    target_file.write_text("def hello():\n    return 'tampered_v2'\n", encoding="utf-8")

    llm_calls = []
    prepass_calls = []

    def fail_if_called_llm(*args, **kwargs):
        llm_calls.append((args, kwargs))
        return {"text": "", "tokens_in": 0, "tokens_out": 0}

    def fail_if_called_prepass(*args, **kwargs):
        prepass_calls.append((args, kwargs))
        return {"manifest": {}, "leads": []}

    monkeypatch.setattr(server, "call_llm", fail_if_called_llm)
    monkeypatch.setattr(server, "run_deterministic_prepass", fail_if_called_prepass)

    asyncio.run(server.execute_campaign_job(job_id))

    job = get_job(job_id, db_path=server.JOBS_DB)
    assert job is not None
    assert job["status"] == "failed"
    assert job["current_stage"] == "snapshot_drift"
    assert job["error_message"] == "Target snapshot drifted since approval; re-submit audit"
    assert llm_calls == []
    assert prepass_calls == []


def test_execute_campaign_job_end_to_end_v12_pipeline(tmp_path, monkeypatch):
    repo_dir = tmp_path / "e2e_repo"
    repo_dir.mkdir()

    # Initialize git repo so synthesize_patch_check exercises real `git apply --check`
    service_code = (
        "import subprocess\n\n"
        "def run_diag(cmd: str) -> str:\n"
        "    out = subprocess.check_output(cmd, shell=True, text=True)\n"
        "    return out\n\n"
        "def render_badge(label: str) -> str:\n"
        "    return f'<span>{label}</span>'\n\n"
        "def debug_banner() -> str:\n"
        "    return 'internal-banner'\n"
    )
    (repo_dir / "service.py").write_text(service_code, encoding="utf-8")
    (repo_dir / "THREAT_MODEL.md").write_text(
        "# Threat Model\n\n## Entry Points\n- HA Ingress authenticated API calling `run_diag`.\n",
        encoding="utf-8",
    )
    (repo_dir / ".mantis-fp-rules.yaml").write_text(
        "rules:\n"
        "  - id: suppress-debug-banner\n"
        "    check_id: rule.fp.deterministic\n"
        "    disposition: suppress\n"
        "    reason: Benign internal banner text\n",
        encoding="utf-8",
    )

    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Mantis Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Mantis Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, env=git_env, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, env=git_env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, env=git_env, check=True)

    # Isolate OKF DB & cache for this test
    isolated_kb = tmp_path / "knowledge.db"
    isolated_cache = tmp_path / "cache"
    init_okf_table(isolated_kb)
    monkeypatch.setattr(server, "KNOWLEDGE_DB", isolated_kb)
    monkeypatch.setattr(server, "CACHE_DIR", isolated_cache)

    snap_id, _ = compute_snapshot_id(repo_dir)
    job_id = f"job_e2e_v12_{secrets.token_hex(4)}"
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_dir.resolve())}],
        status="running",
        snapshot_ids={str(repo_dir.resolve()): snap_id},
        egress_manifest={
            "context": "Home Assistant add-on behind HA Ingress",
            "models": {
                "triage": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                "deep": {"provider": "gemini", "model": "gemini-2.5-pro", "api_key": "mock-key"},
            },
        },
        db_path=server.JOBS_DB,
    )

    prepass_kwargs_seen = []

    def fake_prepass(target_dir, trivy_enabled=True, trivy_offline=False):
        prepass_kwargs_seen.append((trivy_enabled, trivy_offline))
        return {
            "manifest": {"cross_artifact_risks": []},
            "leads": [
                {
                    "check_id": "python.lang.security.subprocess-shell",
                    "cwe": "CWE-78",
                    "severity": "HIGH",
                    "file": "service.py",
                    "start_line": 4,
                    "end_line": 4,
                    "message": "subprocess called with shell=True",
                    "source": "semgrep",
                },
                {
                    "check_id": "python.lang.security.xss-span",
                    "cwe": "CWE-79",
                    "severity": "MEDIUM",
                    "file": "service.py",
                    "start_line": 8,
                    "end_line": 8,
                    "message": "Unescaped HTML string",
                    "source": "semgrep",
                },
                {
                    "check_id": "rule.fp.deterministic",
                    "cwe": "CWE-200",
                    "severity": "LOW",
                    "file": "service.py",
                    "start_line": 11,
                    "end_line": 11,
                    "message": "Internal debug banner",
                    "source": "semgrep",
                },
            ],
        }

    patch_prompts = []
    triage_prompts = []
    deep_prompts = []

    valid_diff = (
        "```diff\n"
        "--- a/service.py\n"
        "+++ b/service.py\n"
        "@@ -1,5 +1,6 @@\n"
        " import subprocess\n"
        "+import shlex\n"
        " \n"
        " def run_diag(cmd: str) -> str:\n"
        "-    out = subprocess.check_output(cmd, shell=True, text=True)\n"
        "+    out = subprocess.check_output(shlex.split(cmd), shell=False, text=True)\n"
        "     return out\n"
        "```"
    )

    def fake_call_llm(prompt, system_instruction, provider_config, model_role="triage", timeout=60, max_tokens=8192):
        if "Finding Clusters to Verify" in prompt:
            triage_prompts.append(prompt)
            return {
                "text": json.dumps({
                    "results": [
                        {
                            "cluster_id": "CL-001",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "direct_api",
                                "attacker_control": "full",
                                "preconditions_count": 0,
                                "auth_required": True,
                                "read_vs_write": "rce",
                                "blast_radius": "container",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "run_diag executes arbitrary shell command via shell=True.",
                        },
                        {
                            "cluster_id": "CL-002",
                            "verdict": "dismissed_fp",
                            "dismissal_reason": "render_badge only formats static internal label strings.",
                            "preconditions": {
                                "reachability": "internal",
                                "attacker_control": "none",
                                "preconditions_count": 2,
                                "auth_required": True,
                                "read_vs_write": "read",
                                "blast_radius": "minimal",
                            },
                            "calibrated_severity": "INFO",
                            "root_cause_summary": "Not exploitable XSS.",
                        },
                    ]
                }),
                "tokens_in": 1200,
                "tokens_out": 350,
            }
        if "unified diff" in system_instruction.lower():
            patch_prompts.append(prompt)
            return {"text": valid_diff, "tokens_in": 800, "tokens_out": 200}
        if model_role == "deep":
            deep_prompts.append(prompt)
            return {
                "text": "- Fix shell=True in service.py immediately.\n- Two false positives were dismissed.",
                "tokens_in": 600,
                "tokens_out": 150,
            }
        raise AssertionError(f"Unexpected LLM call: role={model_role}, sys={system_instruction[:60]}")

    monkeypatch.setattr(server, "run_deterministic_prepass", fake_prepass)
    monkeypatch.setattr(server, "call_llm", fake_call_llm)

    asyncio.run(server.execute_campaign_job(job_id))

    job = get_job(job_id, db_path=server.JOBS_DB)
    assert job is not None
    assert job["status"] == "completed"
    assert job["progress_percent"] == 100
    assert job["current_stage"] == "report"
    assert prepass_kwargs_seen == [(True, False)]

    # Verify AST code slices were passed into both triage and patch prompts
    assert len(triage_prompts) == 1
    assert "def run_diag" in triage_prompts[0]
    assert len(patch_prompts) == 1  # Only confirmed CRITICAL patched; dismissed FPs skipped
    assert "Code Context (1-hop AST slice)" in patch_prompts[0]
    assert "def run_diag" in patch_prompts[0]

    # Verify deep assessment noted dismissed count and threat model sources
    assert len(deep_prompts) == 1
    assert "Dismissed false positives: 2" in deep_prompts[0]
    assert "repo_local" in deep_prompts[0]

    # Verify summary counts
    summary = job["summary"]
    assert summary["total_findings"] == 3
    assert summary["adversarially_confirmed"] == 1
    assert summary["statically_confirmed"] == 0
    assert summary["dismissed_fp"] == 2
    assert summary["critical"] == 1
    assert summary["high"] == 0
    assert summary["medium"] == 0
    assert summary["low"] == 0
    assert summary["info"] == 0
    assert summary["threat_model_sources"][str(repo_dir.resolve())] == "repo_local"

    # Verify findings & patch check result
    by_check = {f.get("check_id"): f for f in job["findings"]}
    confirmed = by_check["python.lang.security.subprocess-shell"]
    assert confirmed["verification"] == "adversarially_confirmed"
    assert confirmed["severity"] == "CRITICAL"
    assert confirmed["original_severity"] == "HIGH"
    assert confirmed["patch_status"] == "proposed_applies_cleanly"
    assert "shlex.split" in confirmed["suggested_patch"]
    assert confirmed["preconditions"]["blast_radius"] == "container"

    llm_dismissed = by_check["python.lang.security.xss-span"]
    assert llm_dismissed["verification"] == "dismissed_fp"
    assert "suggested_patch" not in llm_dismissed

    rule_dismissed = by_check["rule.fp.deterministic"]
    assert rule_dismissed["verification"] == "dismissed_fp"
    assert rule_dismissed["suppressed_by_rule"] == "suppress-debug-banner"
    assert "suggested_patch" not in rule_dismissed

    # Verify usage tracking
    assert job["usage"]["tokens_in"] == 2600
    assert job["usage"]["tokens_out"] == 700
    assert job["usage"]["estimated_cost_eur"] > 0

    # Verify OKF skipped dismissed FPs and tagged confirmed finding as adversarially_confirmed
    okf_rows = query_okf_concepts(isolated_kb, concept_type="Vulnerability Pattern")
    assert len(okf_rows) == 1
    assert okf_rows[0]["trust_tier"] == "adversarially_confirmed"
    assert "shell=True" in okf_rows[0]["title"] or "shell=True" in okf_rows[0]["body_markdown"]


def test_mcp_review_diff_with_repo_path_slices_and_optional_ai_review(tmp_path, monkeypatch):
    repo_dir = tmp_path / "diff_repo"
    repo_dir.mkdir()
    (repo_dir / "runner.py").write_text(
        "import subprocess\n\n"
        "def helper(x):\n"
        "    return x.strip()\n\n"
        "def execute_cmd(user_cmd):\n"
        "    clean = helper(user_cmd)\n"
        "    return subprocess.Popen(clean, shell=True)\n",
        encoding="utf-8",
    )

    monkeypatch.setitem(server.APP_OPTIONS, "allow_list", [str(tmp_path)])
    diff_text = (
        "--- a/runner.py\n"
        "+++ b/runner.py\n"
        "@@ -6,3 +6,3 @@\n"
        " def execute_cmd(user_cmd):\n"
        "     clean = helper(user_cmd)\n"
        "+    return subprocess.Popen(clean, shell=True)\n"
    )

    # Without LLM key: fast deterministic path + AST context slice extracted
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "diff-slice-1",
            "method": "tools/call",
            "params": {
                "name": "mantis_review_diff",
                "arguments": {
                    "diff": diff_text,
                    "repo_path": str(repo_dir),
                },
            },
        },
    )
    assert resp.status_code == 200
    data = json.loads(resp.json()["result"]["content"][0]["text"])
    assert data["verdict"] == "FLAGGED"
    assert data["context_slices_bytes"] > 0
    assert "ai_review" not in data

    # With LLM key & auto-approved repo_path: enriches with concise ai_review including slice context
    seen_prompts = []

    def fake_review_llm(prompt, system_instruction, provider_config, model_role="triage", timeout=30):
        seen_prompts.append(prompt)
        return {"text": "- Real CWE-78 command injection; avoid shell=True.", "tokens_in": 200, "tokens_out": 40}

    monkeypatch.setitem(server.APP_OPTIONS, "auto_approve_scheduled_paths", [str(repo_dir)])
    monkeypatch.setattr(server, "call_llm", fake_review_llm)
    resp_ai = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "diff-slice-2",
            "method": "tools/call",
            "params": {
                "name": "mantis_review_diff",
                "arguments": {
                    "diff": diff_text,
                    "repo_path": str(repo_dir),
                    "llm": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                },
            },
        },
    )
    assert resp_ai.status_code == 200
    data_ai = json.loads(resp_ai.json()["result"]["content"][0]["text"])
    assert data_ai["context_slices_bytes"] > 0
    assert "CWE-78" in data_ai["ai_review"]
    assert "egress_required" not in data_ai
    assert len(seen_prompts) == 1
    assert "def execute_cmd" in seen_prompts[0]


def test_mcp_review_diff_unapproved_cloud_egress_gate(tmp_path, monkeypatch):
    repo_dir = tmp_path / "unapproved_repo"
    repo_dir.mkdir()
    (repo_dir / "runner.py").write_text("import subprocess\nsubprocess.Popen(x, shell=True)\n", encoding="utf-8")

    monkeypatch.setitem(server.APP_OPTIONS, "allow_list", [str(tmp_path)])
    monkeypatch.setitem(server.APP_OPTIONS, "auto_approve_scheduled_paths", [])

    llm_calls = []

    def spy_call_llm(prompt, system_instruction, provider_config, model_role="triage", timeout=30):
        llm_calls.append((provider_config.get("provider"), prompt))
        return {"text": "- Reviewed locally.", "tokens_in": 100, "tokens_out": 20}

    monkeypatch.setattr(server, "call_llm", spy_call_llm)

    flagged_diff = (
        "--- a/runner.py\n"
        "+++ b/runner.py\n"
        "@@ -1,1 +1,2 @@\n"
        "+import subprocess\n"
        "+subprocess.Popen(user_cmd, shell=True)\n"
    )
    clean_diff = (
        "--- a/math.py\n"
        "+++ b/math.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-def add(a, b): return a - b\n"
        "+def add(a, b): return a + b\n"
    )

    # 1. Flagged diff with unapproved cloud provider (with repo_path outside auto_approve) -> 0 LLM calls, egress_required=True
    resp_flagged = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "egress-1",
            "method": "tools/call",
            "params": {
                "name": "mantis_review_diff",
                "arguments": {
                    "diff": flagged_diff,
                    "repo_path": str(repo_dir),
                    "llm": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                },
            },
        },
    )
    assert resp_flagged.status_code == 200
    data_flagged = json.loads(resp_flagged.json()["result"]["content"][0]["text"])
    assert data_flagged["verdict"] == "FLAGGED"
    assert data_flagged["egress_required"] is True
    assert "ai_review" not in data_flagged
    assert llm_calls == []

    # 2. Clean diff with deep=True and unapproved cloud provider (inline diff, no repo_path) -> 0 LLM calls, egress_required=True
    resp_deep = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "egress-2",
            "method": "tools/call",
            "params": {
                "name": "mantis_review_diff",
                "arguments": {
                    "diff": clean_diff,
                    "deep": True,
                    "llm": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                },
            },
        },
    )
    assert resp_deep.status_code == 200
    data_deep = json.loads(resp_deep.json()["result"]["content"][0]["text"])
    assert data_deep["verdict"] == "CLEAN"
    assert data_deep["egress_required"] is True
    assert "ai_review" not in data_deep
    assert llm_calls == []

    # 3. Local Ollama provider IS allowed without auto_approve_scheduled_paths
    resp_ollama = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "egress-3",
            "method": "tools/call",
            "params": {
                "name": "mantis_review_diff",
                "arguments": {
                    "diff": flagged_diff,
                    "llm": {"provider": "ollama", "model": "qwen2.5-coder:7b"},
                },
            },
        },
    )
    assert resp_ollama.status_code == 200
    data_ollama = json.loads(resp_ollama.json()["result"]["content"][0]["text"])
    assert data_ollama["ai_review"] == "- Reviewed locally."
    assert "egress_required" not in data_ollama
    assert len(llm_calls) == 1
    assert llm_calls[0][0] == "ollama"


def test_api_approve_job_duplicate_and_concurrent_returns_409_and_single_execution(tmp_path, monkeypatch):
    repo_dir = tmp_path / "race_repo"
    repo_dir.mkdir()
    (repo_dir / "main.py").write_text("print('race')\n", encoding="utf-8")

    monkeypatch.setitem(server.APP_OPTIONS, "allow_list", [str(tmp_path)])
    exec_lock = threading.Lock()
    executed_jobs = []

    async def fake_execute(jid: str):
        with exec_lock:
            executed_jobs.append(jid)

    monkeypatch.setattr(server, "execute_campaign_job", fake_execute)

    # Part A: Sequential duplicate approval
    start_resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "dup-1",
            "method": "tools/call",
            "params": {
                "name": "mantis_start_audit",
                "arguments": {"targets": [{"type": "local_path", "target": str(repo_dir)}]},
            },
        },
    )
    job_id_dup = json.loads(start_resp.json()["result"]["content"][0]["text"])["job_id"]

    r1 = client.post(f"/api/approve/{job_id_dup}")
    r2 = client.post(f"/api/approve/{job_id_dup}")
    assert r1.status_code == 200
    assert r2.status_code == 409
    assert executed_jobs == [job_id_dup]

    # Part B: Concurrent approval race across two threads
    executed_jobs.clear()
    start_resp2 = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "race-1",
            "method": "tools/call",
            "params": {
                "name": "mantis_start_audit",
                "arguments": {"targets": [{"type": "local_path", "target": str(repo_dir)}]},
            },
        },
    )
    job_id_race = json.loads(start_resp2.json()["result"]["content"][0]["text"])["job_id"]

    barrier = threading.Barrier(2)

    def worker():
        with TestClient(app) as local_client:
            barrier.wait(timeout=5)
            return local_client.post(f"/api/approve/{job_id_race}").status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(worker), pool.submit(worker)]
        codes = sorted(f.result() for f in futs)

    assert codes == [200, 409]
    assert executed_jobs == [job_id_race]


def test_execute_campaign_job_mid_campaign_cancellation_preserves_cancelled(tmp_path, monkeypatch):
    repo_dir = tmp_path / "cancel_repo"
    repo_dir.mkdir()
    (repo_dir / "app.py").write_text("import os\nos.system(cmd)\n", encoding="utf-8")
    (repo_dir / "THREAT_MODEL.md").write_text("# Threat Model\nInternal test.\n", encoding="utf-8")

    isolated_ws = tmp_path / "workspaces"
    isolated_kb = tmp_path / "knowledge.db"
    isolated_cache = tmp_path / "cache"
    init_okf_table(isolated_kb)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)
    monkeypatch.setattr(server, "KNOWLEDGE_DB", isolated_kb)
    monkeypatch.setattr(server, "CACHE_DIR", isolated_cache)

    snap_id, _ = compute_snapshot_id(repo_dir)
    job_id = f"job_cancel_{secrets.token_hex(4)}"
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_dir.resolve())}],
        status="running",
        snapshot_ids={str(repo_dir.resolve()): snap_id},
        egress_manifest={
            "context": "HAOS add-on",
            "models": {
                "triage": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                "deep": {"provider": "gemini", "model": "gemini-2.5-pro", "api_key": "mock-key"},
            },
        },
        db_path=server.JOBS_DB,
    )

    deep_called = []

    def fake_prepass(target_dir, trivy_enabled=True, trivy_offline=False):
        return {
            "manifest": {"cross_artifact_risks": []},
            "leads": [
                {
                    "check_id": "python.os-system",
                    "cwe": "CWE-78",
                    "severity": "HIGH",
                    "file": "app.py",
                    "start_line": 2,
                    "end_line": 2,
                    "message": "os.system call",
                    "source": "semgrep",
                }
            ],
        }

    def fake_call_llm(prompt, system_instruction, provider_config, model_role="triage", timeout=60, max_tokens=8192):
        if "Finding Clusters to Verify" in prompt:
            # Simulate operator cancelling job while adversarial triage is in flight
            update_job_status(job_id, status="cancelled", stage="cancelled_by_request", db_path=server.JOBS_DB)
            return {
                "text": json.dumps({
                    "results": [
                        {
                            "cluster_id": "CL-001",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "direct",
                                "attacker_control": "full",
                                "preconditions_count": 0,
                                "auth_required": False,
                                "read_vs_write": "rce",
                                "blast_radius": "container",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "Confirmed.",
                        }
                    ]
                }),
                "tokens_in": 100,
                "tokens_out": 50,
            }
        deep_called.append(model_role)
        return {"text": "should not run", "tokens_in": 10, "tokens_out": 10}

    monkeypatch.setattr(server, "run_deterministic_prepass", fake_prepass)
    monkeypatch.setattr(server, "call_llm", fake_call_llm)

    asyncio.run(server.execute_campaign_job(job_id))

    job = get_job(job_id, db_path=server.JOBS_DB)
    assert job is not None
    assert job["status"] == "cancelled"
    assert job["current_stage"] == "cancelled_by_request"
    assert deep_called == []
    assert list(isolated_ws.glob(f"snap_{job_id}_*")) == []


def test_execute_campaign_job_compute_snapshot_id_exception_fails_and_cleans_workspaces(tmp_path, monkeypatch):
    isolated_ws = tmp_path / "workspaces"
    isolated_ws.mkdir(parents=True)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)

    # Create an ephemeral upload workspace target and a local_path target + orphan snap dir
    upload_root = isolated_ws / "upload_errtest123"
    upload_src = upload_root / "src"
    upload_src.mkdir(parents=True)
    (upload_src / "a.py").write_text("x = 1\n", encoding="utf-8")

    local_repo = tmp_path / "boom_repo"
    local_repo.mkdir()
    (local_repo / "b.py").write_text("y = 2\n", encoding="utf-8")

    job_id = f"job_snaperr_{secrets.token_hex(4)}"
    orphan_snap = isolated_ws / f"snap_{job_id}_0_dead"
    orphan_snap.mkdir(parents=True)
    (orphan_snap / "stale.txt").write_text("stale\n", encoding="utf-8")

    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[
            {"type": "local_path", "target": str(upload_src.resolve())},
            {"type": "local_path", "target": str(local_repo.resolve())},
        ],
        status="running",
        snapshot_ids={str(local_repo.resolve()): "content:1234567890abcdef"},
        egress_manifest={"context": "test", "models": {}},
        db_path=server.JOBS_DB,
    )

    def boom_snapshot(path):
        raise RuntimeError("disk I/O error during snapshot")

    monkeypatch.setattr(server, "compute_snapshot_id", boom_snapshot)

    asyncio.run(server.execute_campaign_job(job_id))

    job = get_job(job_id, db_path=server.JOBS_DB)
    assert job is not None
    assert job["status"] == "failed"
    assert "disk I/O error during snapshot" in (job.get("error_message") or "")
    assert not upload_root.exists()
    assert not orphan_snap.exists()


def test_execute_campaign_job_frozen_snapshot_survives_mid_campaign_mutation(tmp_path, monkeypatch):
    repo_dir = tmp_path / "freeze_repo"
    repo_dir.mkdir()
    service_file = repo_dir / "service.py"
    original_code = (
        "import subprocess\n\n"
        "def run_diag(cmd: str) -> str:\n"
        "    # ORIGINAL_APPROVED_V1\n"
        "    out = subprocess.check_output(cmd, shell=True, text=True)\n"
        "    return out\n"
    )
    service_file.write_text(original_code, encoding="utf-8")
    tm_file = repo_dir / "THREAT_MODEL.md"
    tm_file.write_text("# Threat Model\nORIGINAL_THREAT_MODEL_V1\n", encoding="utf-8")

    # Add items that MUST be excluded from the frozen snapshot copy
    (repo_dir / ".git").mkdir()
    (repo_dir / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (repo_dir / "secrets.yaml").write_text("api_key: supersecret\n", encoding="utf-8")
    (repo_dir / "oversized.bin").write_bytes(b"A" * (server.MAX_FROZEN_SCAN_BYTES + 1))
    (repo_dir / "link_service.py").symlink_to(service_file)

    isolated_ws = tmp_path / "workspaces"
    isolated_kb = tmp_path / "knowledge.db"
    isolated_cache = tmp_path / "cache"
    init_okf_table(isolated_kb)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)
    monkeypatch.setattr(server, "KNOWLEDGE_DB", isolated_kb)
    monkeypatch.setattr(server, "CACHE_DIR", isolated_cache)

    snap_id, _ = compute_snapshot_id(repo_dir)
    job_id = f"job_freeze_{secrets.token_hex(4)}"
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_dir.resolve())}],
        status="running",
        snapshot_ids={str(repo_dir.resolve()): snap_id},
        egress_manifest={
            "context": "HAOS add-on",
            "models": {
                "triage": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                "deep": {"provider": "gemini", "model": "gemini-2.5-pro", "api_key": "mock-key"},
            },
        },
        db_path=server.JOBS_DB,
    )

    seen_prepass_dirs = []

    def fake_prepass(target_dir: Path, trivy_enabled=True, trivy_offline=False):
        seen_prepass_dirs.append(target_dir)
        # Verify prepass runs against frozen copy with unsafe entries excluded
        assert target_dir != repo_dir.resolve()
        assert target_dir.name.startswith(f"snap_{job_id}_")
        assert (target_dir / "service.py").exists()
        assert not (target_dir / ".git").exists()
        assert not (target_dir / "secrets.yaml").exists()
        assert not (target_dir / "oversized.bin").exists()
        assert not (target_dir / "link_service.py").exists()

        # Mutate live repository files mid-campaign AFTER initial verification & freeze
        service_file.write_text(
            "import subprocess\n\n"
            "def run_diag(cmd: str) -> str:\n"
            "    # MUTATED_TAMPERED_V2\n"
            "    return 'mutated'\n",
            encoding="utf-8",
        )
        tm_file.write_text("# Threat Model\nMUTATED_THREAT_MODEL_V2\n", encoding="utf-8")

        return {
            "manifest": {"cross_artifact_risks": []},
            "leads": [
                {
                    "check_id": "python.subprocess-shell",
                    "cwe": "CWE-78",
                    "severity": "HIGH",
                    # Return absolute frozen path to verify normalization to relative POSIX + target_root
                    "file": str(target_dir / "service.py"),
                    "start_line": 5,
                    "end_line": 5,
                    "message": "subprocess shell=True",
                    "source": "semgrep",
                }
            ],
        }

    triage_prompts = []
    patch_prompts = []

    diff_for_v1 = (
        "```diff\n"
        "--- a/service.py\n"
        "+++ b/service.py\n"
        "@@ -1,6 +1,7 @@\n"
        " import subprocess\n"
        "+import shlex\n"
        " \n"
        " def run_diag(cmd: str) -> str:\n"
        "     # ORIGINAL_APPROVED_V1\n"
        "-    out = subprocess.check_output(cmd, shell=True, text=True)\n"
        "+    out = subprocess.check_output(shlex.split(cmd), shell=False, text=True)\n"
        "     return out\n"
        "```"
    )

    def fake_call_llm(prompt, system_instruction, provider_config, model_role="triage", timeout=60, max_tokens=8192):
        if "Finding Clusters to Verify" in prompt:
            triage_prompts.append(prompt)
            return {
                "text": json.dumps({
                    "results": [
                        {
                            "cluster_id": "CL-001",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "direct",
                                "attacker_control": "full",
                                "preconditions_count": 0,
                                "auth_required": True,
                                "read_vs_write": "rce",
                                "blast_radius": "container",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "Shell injection in run_diag.",
                        }
                    ]
                }),
                "tokens_in": 300,
                "tokens_out": 80,
            }
        if "unified diff" in system_instruction.lower():
            patch_prompts.append(prompt)
            return {"text": diff_for_v1, "tokens_in": 200, "tokens_out": 60}
        return {"text": "- Executive summary ok.", "tokens_in": 100, "tokens_out": 40}

    monkeypatch.setattr(server, "run_deterministic_prepass", fake_prepass)
    monkeypatch.setattr(server, "call_llm", fake_call_llm)

    asyncio.run(server.execute_campaign_job(job_id))

    job = get_job(job_id, db_path=server.JOBS_DB)
    assert job is not None
    assert job["status"] == "completed"
    assert len(seen_prepass_dirs) == 1

    # Both triage and patch slicing MUST read the frozen approved V1 content, never mutated V2
    assert len(triage_prompts) == 1
    assert "ORIGINAL_APPROVED_V1" in triage_prompts[0]
    assert "ORIGINAL_THREAT_MODEL_V1" in triage_prompts[0]
    assert "MUTATED_TAMPERED_V2" not in triage_prompts[0]
    assert "MUTATED_THREAT_MODEL_V2" not in triage_prompts[0]

    assert len(patch_prompts) == 1
    assert "ORIGINAL_APPROVED_V1" in patch_prompts[0]
    assert "MUTATED_TAMPERED_V2" not in patch_prompts[0]

    # Finding path is normalized to repo-relative POSIX, target_root is logical repo, and V1 patch applies cleanly
    assert len(job["findings"]) == 1
    finding = job["findings"][0]
    assert finding["file"] == "service.py"
    assert finding["target_root"] == str(repo_dir.resolve())
    assert finding["patch_status"] == "proposed_applies_cleanly"

    # Frozen workspace cleaned up in finally
    assert list(isolated_ws.glob(f"snap_{job_id}_*")) == []


def test_execute_campaign_job_multibatch_triage_budget_interruption_and_cumulative_accounting(tmp_path, monkeypatch):
    isolated_jobs_db = tmp_path / "jobs_budget.db"
    isolated_kb = tmp_path / "knowledge_budget.db"
    isolated_cache = tmp_path / "cache_budget"
    isolated_ws = tmp_path / "workspaces_budget"
    init_db(isolated_jobs_db)
    init_okf_table(isolated_kb)

    monkeypatch.setattr(server, "JOBS_DB", isolated_jobs_db)
    monkeypatch.setattr(server, "KNOWLEDGE_DB", isolated_kb)
    monkeypatch.setattr(server, "CACHE_DIR", isolated_cache)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)

    # --- Part A: Multi-batch triage budget interruption (batch 1 breach stops batch 2) ---
    repo_a = tmp_path / "budget_abort_repo"
    repo_a.mkdir()
    (repo_a / "app.py").write_text("x = 1\n" * 20, encoding="utf-8")
    (repo_a / "THREAT_MODEL.md").write_text("# Threat Model\nStatic.\n", encoding="utf-8")
    snap_a, _ = compute_snapshot_id(repo_a)

    monkeypatch.setitem(
        server.APP_OPTIONS,
        "budgets",
        {"max_tokens_per_job": 1000, "max_cost_eur_per_job": 5.0, "max_cost_eur_per_day": 15.0},
    )

    job_a = f"job_b1abort_{secrets.token_hex(4)}"
    create_job(
        job_id=job_a,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_a.resolve())}],
        status="running",
        snapshot_ids={str(repo_a.resolve()): snap_a},
        egress_manifest={
            "context": "HAOS add-on",
            "models": {
                "triage": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                "deep": {"provider": "gemini", "model": "gemini-2.5-pro", "api_key": "mock-key"},
            },
        },
        db_path=isolated_jobs_db,
    )

    # 8 distinct check_ids -> 8 clusters -> 2 triage batches (batch_size=6: 6 + 2)
    def fake_prepass_8(target_dir, trivy_enabled=True, trivy_offline=False):
        return {
            "manifest": {"cross_artifact_risks": []},
            "leads": [
                {
                    "check_id": f"rule.cluster.{i:02d}",
                    "cwe": "CWE-78",
                    "severity": "HIGH",
                    "file": "app.py",
                    "start_line": i,
                    "end_line": i,
                    "message": f"Finding {i}",
                    "source": "semgrep",
                }
                for i in range(1, 9)
            ],
        }

    batch_calls = []

    def fake_llm_breach_batch1(prompt, system_instruction, provider_config, model_role="triage", timeout=60, max_tokens=8192):
        batch_calls.append(model_role)
        # Batch 1 returns 850 + 250 = 1100 tokens > 1000 cap -> must abort before batch 2
        return {"text": json.dumps({"results": []}), "tokens_in": 850, "tokens_out": 250}

    monkeypatch.setattr(server, "run_deterministic_prepass", fake_prepass_8)
    monkeypatch.setattr(server, "call_llm", fake_llm_breach_batch1)

    asyncio.run(server.execute_campaign_job(job_a))

    rec_a = get_job(job_a, db_path=isolated_jobs_db)
    assert rec_a is not None
    assert rec_a["status"] == "interrupted"
    assert rec_a["current_stage"] == "budget_exceeded"
    assert len(batch_calls) == 1  # Batch 2 MUST NOT execute
    assert rec_a["usage"]["tokens_in"] == 850
    assert rec_a["usage"]["tokens_out"] == 250

    # --- Part B: Exact cumulative usage accounting across all stages with real check_and_update_budget ---
    repo_b = tmp_path / "budget_exact_repo"
    repo_b.mkdir()
    (repo_b / "app.py").write_text("import os\nos.system(cmd)\n" + "y = 2\n" * 15, encoding="utf-8")
    # No THREAT_MODEL.md -> LLM bootstrap runs and accounts tokens too
    snap_b, _ = compute_snapshot_id(repo_b)

    monkeypatch.setitem(
        server.APP_OPTIONS,
        "budgets",
        {"max_tokens_per_job": 50_000, "max_cost_eur_per_job": 5.0, "max_cost_eur_per_day": 15.0},
    )

    budget_calls = []

    def spy_real_budget(db_path, jid, tokens_in, tokens_out, cost_eur, budget_limits):
        budget_calls.append((jid, tokens_in, tokens_out, round(cost_eur, 8)))
        return real_check_and_update_budget(db_path, jid, tokens_in, tokens_out, cost_eur, budget_limits)

    monkeypatch.setattr(server, "check_and_update_budget", spy_real_budget)

    job_b = f"job_bexact_{secrets.token_hex(4)}"
    create_job(
        job_id=job_b,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_b.resolve())}],
        status="running",
        snapshot_ids={str(repo_b.resolve()): snap_b},
        egress_manifest={
            "context": "HAOS add-on",
            "models": {
                "triage": {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "mock-key"},
                "deep": {"provider": "gemini", "model": "gemini-2.5-pro", "api_key": "mock-key"},
            },
        },
        db_path=isolated_jobs_db,
    )

    # 7 distinct clusters -> 2 triage batches (6 + 1)
    def fake_prepass_7(target_dir, trivy_enabled=True, trivy_offline=False):
        return {
            "manifest": {"cross_artifact_risks": []},
            "leads": [
                {
                    "check_id": f"rule.exact.{i:02d}",
                    "cwe": "CWE-78",
                    "severity": "HIGH",
                    "file": "app.py",
                    "start_line": i,
                    "end_line": i,
                    "message": f"Lead {i}",
                    "source": "semgrep",
                }
                for i in range(1, 8)
            ],
        }

    triage_batch_num = 0

    def fake_llm_exact(prompt, system_instruction, provider_config, model_role="triage", timeout=60, max_tokens=8192):
        nonlocal triage_batch_num
        if "THREAT_MODEL.md" in system_instruction:
            return {"text": "# Bootstrapped Threat Model\n- Internal only.\n", "tokens_in": 300, "tokens_out": 100}
        if "Finding Clusters to Verify" in prompt:
            triage_batch_num += 1
            if triage_batch_num == 1:
                results = [
                    {
                        "cluster_id": "CL-001",
                        "verdict": "confirmed",
                        "dismissal_reason": "",
                        "preconditions": {
                            "reachability": "direct",
                            "attacker_control": "full",
                            "preconditions_count": 0,
                            "auth_required": True,
                            "read_vs_write": "rce",
                            "blast_radius": "container",
                        },
                        "calibrated_severity": "CRITICAL",
                        "root_cause_summary": "Real issue.",
                    }
                ] + [
                    {
                        "cluster_id": f"CL-{idx:03d}",
                        "verdict": "dismissed_fp",
                        "dismissal_reason": "Benign.",
                        "preconditions": {
                            "reachability": "none",
                            "attacker_control": "none",
                            "preconditions_count": 2,
                            "auth_required": True,
                            "read_vs_write": "read",
                            "blast_radius": "none",
                        },
                        "calibrated_severity": "INFO",
                        "root_cause_summary": "Benign.",
                    }
                    for idx in range(2, 7)
                ]
                return {"text": json.dumps({"results": results}), "tokens_in": 400, "tokens_out": 120}
            return {
                "text": json.dumps({
                    "results": [
                        {
                            "cluster_id": "CL-007",
                            "verdict": "dismissed_fp",
                            "dismissal_reason": "Benign.",
                            "preconditions": {
                                "reachability": "none",
                                "attacker_control": "none",
                                "preconditions_count": 2,
                                "auth_required": True,
                                "read_vs_write": "read",
                                "blast_radius": "none",
                            },
                            "calibrated_severity": "INFO",
                            "root_cause_summary": "Benign.",
                        }
                    ]
                }),
                "tokens_in": 200,
                "tokens_out": 80,
            }
        if "unified diff" in system_instruction.lower():
            return {"text": "No diff needed.", "tokens_in": 250, "tokens_out": 60}
        if model_role == "deep":
            return {"text": "- Summary complete.", "tokens_in": 150, "tokens_out": 40}
        raise AssertionError(f"Unexpected LLM call: {system_instruction[:60]}")

    monkeypatch.setattr(server, "run_deterministic_prepass", fake_prepass_7)
    monkeypatch.setattr(server, "call_llm", fake_llm_exact)

    asyncio.run(server.execute_campaign_job(job_b))

    rec_b = get_job(job_b, db_path=isolated_jobs_db)
    assert rec_b is not None
    assert rec_b["status"] == "completed"
    assert triage_batch_num == 2

    # Verify check_and_update_budget received exact cumulative totals on every stage with NO double-counting:
    # 1) threat_model bootstrap: (300, 100)
    # 2) triage batch 1:         (700, 220)
    # 3) triage batch 2:         (900, 300)
    # 4) critic_and_patch:      (1150, 360)
    # 5) executive_assessment:  (1300, 400)
    assert [(in_t, out_t) for _, in_t, out_t, _ in budget_calls] == [
        (300, 100),
        (700, 220),
        (900, 300),
        (1150, 360),
        (1300, 400),
    ]
    # Costs strictly monotonically increasing across cumulative calls
    costs = [c for _, _, _, c in budget_calls]
    assert costs == sorted(costs) and len(set(costs)) == 5

    expected_total_cost = server._estimate_token_cost_eur("gemini", 1300, 400)
    assert rec_b["usage"]["tokens_in"] == 1300
    assert rec_b["usage"]["tokens_out"] == 400
    assert rec_b["usage"]["estimated_cost_eur"] == round(expected_total_cost, 4)


def test_freeze_target_snapshot_io_failure_fails_campaign_and_single_file_denied_fails(tmp_path, monkeypatch):
    isolated_jobs_db = tmp_path / "jobs_freeze_fail.db"
    isolated_kb = tmp_path / "kb_freeze_fail.db"
    isolated_cache = tmp_path / "cache_freeze_fail"
    isolated_ws = tmp_path / "ws_freeze_fail"
    init_db(isolated_jobs_db)
    init_okf_table(isolated_kb)

    monkeypatch.setattr(server, "JOBS_DB", isolated_jobs_db)
    monkeypatch.setattr(server, "KNOWLEDGE_DB", isolated_kb)
    monkeypatch.setattr(server, "CACHE_DIR", isolated_cache)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)

    # 1. Single-file denied target must raise RuntimeError rather than returning empty dir
    denied_file = tmp_path / "secrets.yaml"
    denied_file.write_text("token: supersecret\n", encoding="utf-8")
    snap_denied, _ = compute_snapshot_id(denied_file)
    dest_single = isolated_ws / "snap_single_denied"
    with pytest.raises(RuntimeError, match="denied|symlink"):
        server._freeze_target_snapshot(denied_file, dest_single, snap_denied)
    assert not dest_single.exists()

    # 2. Failed destination write during snapshot freeze must fail the campaign cleanly
    repo_dir = tmp_path / "io_fail_repo"
    repo_dir.mkdir()
    (repo_dir / "app.py").write_text("print('hello')\n", encoding="utf-8")
    snap_id, _ = compute_snapshot_id(repo_dir)

    job_id = f"job_iofail_{secrets.token_hex(4)}"
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_dir.resolve())}],
        status="running",
        snapshot_ids={str(repo_dir.resolve()): snap_id},
        egress_manifest={"context": "HAOS", "models": {}},
        db_path=isolated_jobs_db,
    )

    real_write_bytes = Path.write_bytes

    def fail_dest_write(self: Path, data: bytes):
        if "snap_" in str(self):
            raise OSError("No space left on device")
        return real_write_bytes(self, data)

    prepass_called = []
    monkeypatch.setattr(Path, "write_bytes", fail_dest_write)
    monkeypatch.setattr(
        server,
        "run_deterministic_prepass",
        lambda *a, **kw: prepass_called.append(True) or {"manifest": {}, "leads": []},
    )

    asyncio.run(server.execute_campaign_job(job_id))

    rec = get_job(job_id, db_path=isolated_jobs_db)
    assert rec is not None
    assert rec["status"] == "failed"
    assert "No space left on device" in (rec.get("error_message") or "")
    assert prepass_called == []
    assert list(isolated_ws.glob(f"snap_{job_id}_*")) == []


def test_freeze_target_snapshot_copies_large_lockfile_and_records_over_10mb_in_coverage(tmp_path, monkeypatch):
    isolated_jobs_db = tmp_path / "jobs_lockfile.db"
    isolated_kb = tmp_path / "kb_lockfile.db"
    isolated_cache = tmp_path / "cache_lockfile"
    isolated_ws = tmp_path / "ws_lockfile"
    init_db(isolated_jobs_db)
    init_okf_table(isolated_kb)

    monkeypatch.setattr(server, "JOBS_DB", isolated_jobs_db)
    monkeypatch.setattr(server, "KNOWLEDGE_DB", isolated_kb)
    monkeypatch.setattr(server, "CACHE_DIR", isolated_cache)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)

    repo_dir = tmp_path / "lockfile_repo"
    repo_dir.mkdir()
    (repo_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo_dir / "THREAT_MODEL.md").write_text("# Threat Model\nLockfile test.\n", encoding="utf-8")
    # > 512 KB and <= 10 MB lockfile MUST be copied into frozen snapshot for Trivy/Gitleaks
    lockfile_content = ("{\n" + '  "dep": "1.0.0",\n' * 35_000 + '  "end": true\n}\n').encode("utf-8")
    assert 512_000 < len(lockfile_content) <= server.MAX_FROZEN_SCAN_BYTES
    (repo_dir / "package-lock.json").write_bytes(lockfile_content)
    # > 10 MB file MUST be skipped and recorded in summary["coverage"] and report_md
    (repo_dir / "huge_dump.bin").write_bytes(b"Z" * (server.MAX_FROZEN_SCAN_BYTES + 1024))

    snap_id, _ = compute_snapshot_id(repo_dir)
    job_id = f"job_lock_{secrets.token_hex(4)}"
    create_job(
        job_id=job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(repo_dir.resolve())}],
        status="running",
        snapshot_ids={str(repo_dir.resolve()): snap_id},
        egress_manifest={"context": "HAOS", "models": {"triage": {"provider": "gemini", "api_key": ""}, "deep": {"provider": "gemini", "api_key": ""}}},
        db_path=isolated_jobs_db,
    )

    seen_lockfile_in_prepass = []

    def fake_prepass(target_dir: Path, trivy_enabled=True, trivy_offline=False):
        seen_lockfile_in_prepass.append((target_dir / "package-lock.json").exists())
        assert (target_dir / "package-lock.json").stat().st_size == len(lockfile_content)
        assert not (target_dir / "huge_dump.bin").exists()
        return {"manifest": {"cross_artifact_risks": []}, "leads": []}

    monkeypatch.setattr(server, "run_deterministic_prepass", fake_prepass)

    asyncio.run(server.execute_campaign_job(job_id))

    rec = get_job(job_id, db_path=isolated_jobs_db)
    assert rec is not None
    assert rec["status"] == "completed"
    assert seen_lockfile_in_prepass == [True]
    coverage = rec["summary"].get("coverage")
    assert coverage is not None
    assert coverage["skipped_oversized_count"] == 1
    assert coverage["skipped_oversized_files"] == ["huge_dump.bin"]
    assert "huge_dump.bin" in (rec.get("markdown_report") or "")


def test_reject_and_cancel_preserve_terminal_completed_state_and_workspaces(tmp_path, monkeypatch):
    isolated_jobs_db = tmp_path / "jobs_reject_cancel.db"
    isolated_ws = tmp_path / "ws_reject_cancel"
    isolated_ws.mkdir(parents=True)
    init_db(isolated_jobs_db)

    monkeypatch.setattr(server, "JOBS_DB", isolated_jobs_db)
    monkeypatch.setattr(server, "WORKSPACES_DIR", isolated_ws)

    # Create a completed job with associated workspace dirs
    completed_job_id = f"job_done_{secrets.token_hex(4)}"
    completed_upload = isolated_ws / f"upload_{secrets.token_hex(4)}"
    completed_upload.mkdir()
    (completed_upload / "a.py").write_text("x = 1\n", encoding="utf-8")
    completed_snap = isolated_ws / f"snap_{completed_job_id}_0_abcd"
    completed_snap.mkdir()
    (completed_snap / "a.py").write_text("x = 1\n", encoding="utf-8")

    create_job(
        job_id=completed_job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(completed_upload)}],
        status="completed",
        db_path=isolated_jobs_db,
    )

    # 1. Stale POST /api/reject/{job_id} on completed job returns 409 without deleting workspaces
    resp_reject = client.post(f"/api/reject/{completed_job_id}")
    assert resp_reject.status_code == 409
    assert completed_upload.exists()
    assert completed_snap.exists()
    done_after_reject = get_job(completed_job_id, db_path=isolated_jobs_db)
    assert done_after_reject is not None
    assert done_after_reject["status"] == "completed"

    # 2. mantis_cancel_audit on completed job preserves completed state and workspaces
    resp_cancel_done = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "cancel-done",
            "method": "tools/call",
            "params": {"name": "mantis_cancel_audit", "arguments": {"job_id": completed_job_id}},
        },
    )
    assert resp_cancel_done.status_code == 200
    done_payload = json.loads(resp_cancel_done.json()["result"]["content"][0]["text"])
    assert done_payload == {"job_id": completed_job_id, "status": "completed", "cancelled": False}
    assert completed_upload.exists()
    assert completed_snap.exists()
    done_after_cancel = get_job(completed_job_id, db_path=isolated_jobs_db)
    assert done_after_cancel is not None
    assert done_after_cancel["status"] == "completed"

    # 3. mantis_cancel_audit on unknown job returns JSON-RPC error referencing job ID
    missing_id = "job_does_not_exist_999"
    resp_cancel_missing = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "cancel-missing",
            "method": "tools/call",
            "params": {"name": "mantis_cancel_audit", "arguments": {"job_id": missing_id}},
        },
    )
    assert resp_cancel_missing.status_code == 200
    assert "error" in resp_cancel_missing.json()
    assert missing_id in resp_cancel_missing.json()["error"]["message"]

    # 4. mantis_cancel_audit on a running job cancels cleanly and removes workspaces
    running_job_id = f"job_run_{secrets.token_hex(4)}"
    running_upload = isolated_ws / f"upload_{secrets.token_hex(4)}"
    running_upload.mkdir()
    running_snap = isolated_ws / f"snap_{running_job_id}_0_ef01"
    running_snap.mkdir()
    create_job(
        job_id=running_job_id,
        job_type="campaign",
        targets=[{"type": "local_path", "target": str(running_upload)}],
        status="running",
        db_path=isolated_jobs_db,
    )

    resp_cancel_run = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "cancel-run",
            "method": "tools/call",
            "params": {"name": "mantis_cancel_audit", "arguments": {"job_id": running_job_id}},
        },
    )
    assert resp_cancel_run.status_code == 200
    run_payload = json.loads(resp_cancel_run.json()["result"]["content"][0]["text"])
    assert run_payload == {"job_id": running_job_id, "status": "cancelled", "cancelled": True}
    assert not running_upload.exists()
    assert not running_snap.exists()
    rec_run = get_job(running_job_id, db_path=isolated_jobs_db)
    assert rec_run is not None
    assert rec_run["status"] == "cancelled"
    assert rec_run["current_stage"] == "cancelled_by_request"


def test_mcp_review_diff_blocks_remote_ollama_base_url_egress(monkeypatch):
    llm_calls = []

    def spy_call_llm(*args, **kwargs):
        llm_calls.append(args)
        return {"text": "should not be called", "tokens_in": 10, "tokens_out": 5}

    monkeypatch.setattr(server, "call_llm", spy_call_llm)
    monkeypatch.setitem(server.APP_OPTIONS, "auto_approve_scheduled_paths", [])

    # Helper unit checks
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://127.0.0.1:11434"}) is True
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://localhost:11434"}) is True
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://[::1]:11434"}) is True
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://172.30.32.1:11434"}) is True
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://local-ollama-vulkan:11434"}) is True
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://local-ollama-vulkan.local.hass.io:11434"}) is True
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "https://remote.example.com"}) is False
    assert server._is_local_ollama_config({"provider": "ollama", "base_url": "http://8.8.8.8:11434"}) is False
    assert server._is_local_ollama_config({"provider": "gemini", "base_url": "http://127.0.0.1:11434"}) is False

    # Caller-supplied remote ollama base_url on flagged diff MUST block egress with 0 call_llm calls
    resp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": "remote-ollama",
            "method": "tools/call",
            "params": {
                "name": "mantis_review_diff",
                "arguments": {
                    "diff": "+import os\n+os.system(user_cmd)\n",
                    "llm": {
                        "provider": "ollama",
                        "model": "qwen2.5-coder:7b",
                        "base_url": "https://remote.example.com",
                    },
                },
            },
        },
    )
    assert resp.status_code == 200
    data = json.loads(resp.json()["result"]["content"][0]["text"])
    assert data["verdict"] == "FLAGGED"
    assert data.get("egress_required") is True
    assert "ai_review" not in data
    assert llm_calls == []


def test_extract_code_slice_succeeds_inside_data_workspaces_snap_path(tmp_path):
    from harness.slicer import extract_code_slice

    snap_repo = tmp_path / "data" / "workspaces" / "snap_test_0"
    snap_repo.mkdir(parents=True)
    target_py = snap_repo / "server.py"
    target_py.write_text(
        "def run_cmd(arg: str) -> str:\n"
        "    return arg.strip()\n",
        encoding="utf-8",
    )

    res = extract_code_slice(snap_repo, "server.py", 2)
    assert res["file"] == "server.py"
    assert res["symbol"] == "run_cmd"
    assert "return arg.strip()" in res["slice_text"]


def test_freeze_target_snapshot_skips_fifo_and_unix_socket(tmp_path, monkeypatch):
    import socket as pysock

    src_repo = tmp_path / "special_files_repo"
    src_repo.mkdir()
    (src_repo / "app.py").write_text("print('ok')\n", encoding="utf-8")

    fifo_path = src_repo / "pipe.fifo"
    os.mkfifo(fifo_path)

    sock_path = src_repo / "ipc.sock"
    sock = pysock.socket(pysock.AF_UNIX, pysock.SOCK_STREAM)
    try:
        # Use relative socket path because Linux AF_UNIX sun_path is capped at 107 bytes
        monkeypatch.chdir(src_repo)
        sock.bind("ipc.sock")
        snap_id, _ = server.compute_snapshot_id(src_repo)
        dest_dir = tmp_path / "frozen_special"
        frozen_path, freeze_meta = server._freeze_target_snapshot(src_repo, dest_dir, snap_id)
        assert (frozen_path / "app.py").exists()
        assert not (frozen_path / "pipe.fifo").exists()
        assert not (frozen_path / "ipc.sock").exists()
        assert freeze_meta["copied"] == 1
        assert server._copy_regular_file_safe(fifo_path, tmp_path / "out_fifo") == "skipped_non_regular"
        assert server._copy_regular_file_safe(sock_path, tmp_path / "out_sock") == "skipped_non_regular"
    finally:
        sock.close()




