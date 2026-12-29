"""Unit tests for harness.triage (deduplication, clustering, adversarial verification)."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from harness.triage import (
    MAX_SLICE_CHARS,
    MAX_THREAT_MODEL_CHARS,
    SEVERITY_RANK,
    TRIAGE_RESPONSE_SCHEMA,
    _extract_capped_slice,
    deduplicate_leads,
    normalize_cwe,
    verify_and_calibrate_clusters,
)


# ---------------------------------------------------------------------------
# 1. SEVERITY_RANK & normalize_cwe
# ---------------------------------------------------------------------------


def test_severity_rank_mapping():
    assert SEVERITY_RANK["CRITICAL"] == 5
    assert SEVERITY_RANK["ERROR"] == 5
    assert SEVERITY_RANK["HIGH"] == 4
    assert SEVERITY_RANK["MEDIUM"] == 3
    assert SEVERITY_RANK["WARNING"] == 3
    assert SEVERITY_RANK["LOW"] == 2
    assert SEVERITY_RANK["INFO"] == 1


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("CWE-78: Improper Neutralization of Special Elements", "CWE-78"),
        ("cwe-089", "CWE-89"),
        (["CWE-939: Improper Authorization", "CWE-200"], "CWE-939"),
        (798, "CWE-798"),
        ("22", "CWE-22"),
        (None, "CWE-Unknown"),
        ("", "CWE-Unknown"),
        ([], "CWE-Unknown"),
        ("CWE-Unknown", "CWE-Unknown"),
    ],
)
def test_normalize_cwe(raw, expected):
    assert normalize_cwe(raw) == expected


# ---------------------------------------------------------------------------
# 2. deduplicate_leads
# ---------------------------------------------------------------------------


def test_deduplicate_empty_input():
    assert deduplicate_leads([]) == []


def test_deduplicate_pass1_same_file_proximity_collapse():
    leads = [
        {
            "source": "semgrep",
            "check_id": "python.lang.security.audit.os-system",
            "file": "app/runner.py",
            "start_line": 20,
            "end_line": 20,
            "severity": "MEDIUM",
            "cwe": "CWE-78: OS Command Injection",
            "message": "os.system call",
        },
        {
            "source": "semgrep",
            "check_id": "python.lang.security.audit.os-system",
            "file": "app/runner.py",
            "start_line": 26,
            "end_line": 27,
            "severity": "CRITICAL",
            "cwe": "cwe-078",
            "message": "os.system with user input",
        },
        {
            "source": "semgrep",
            "check_id": "python.lang.security.audit.os-system",
            "file": "app/runner.py",
            "start_line": 80,
            "end_line": 80,
            "severity": "HIGH",
            "cwe": "CWE-78",
            "message": "another os.system call far away",
        },
    ]
    snapshot = copy.deepcopy(leads)

    clusters = deduplicate_leads(leads, line_window=10)

    # Input is not mutated
    assert leads == snapshot

    # Lines 20 and 26 collapse in Pass 1 (delta=6 <= 10), keeping CRITICAL rep at line 26.
    # Line 80 is outside line_window so it survives Pass 1, then Pass 2 clusters it under same check_id.
    assert len(clusters) == 1
    cl = clusters[0]
    assert cl["cluster_id"] == "CL-001"
    assert cl["severity"] == "CRITICAL"
    assert cl["original_severity"] == "CRITICAL"
    assert cl["cwe"] == "CWE-78"
    assert cl["start_line"] == 26
    assert cl["occurrence_count"] == 2
    assert [o["start_line"] for o in cl["occurrences"]] == [26, 80]


def test_deduplicate_pass1_without_check_id_respects_window():
    leads = [
        {
            "source": "custom",
            "file": "app/a.py",
            "start_line": 10,
            "severity": "LOW",
            "cwe": "CWE-79",
            "title": "Reflected XSS",
        },
        {
            "source": "custom",
            "file": "app/a.py",
            "start_line": 18,
            "severity": "HIGH",
            "cwe": "CWE-79",
            "title": "Reflected XSS",
        },
        {
            "source": "other_scanner",
            "file": "app/a.py",
            "start_line": 50,
            "severity": "MEDIUM",
            "cwe": "CWE-79",
            "title": "Reflected XSS",
        },
    ]

    clusters = deduplicate_leads(leads, line_window=10)
    # Lines 10 & 18 collapse into one (HIGH); line 50 has different source and >10 lines away -> 2 clusters
    assert len(clusters) == 2
    assert clusters[0]["cluster_id"] == "CL-001"
    assert clusters[0]["severity"] == "HIGH"
    assert clusters[0]["occurrence_count"] == 1
    assert clusters[1]["cluster_id"] == "CL-002"
    assert clusters[1]["severity"] == "MEDIUM"
    assert clusters[1]["occurrence_count"] == 1


def test_deduplicate_pass2_cross_file_clustering_and_deterministic_order():
    leads = [
        {
            "source": "semgrep",
            "check_id": "rule.missing-auth",
            "file": "routes/b.py",
            "start_line": 42,
            "end_line": 45,
            "severity": "MEDIUM",
            "metadata": {"cwe": ["CWE-306: Missing Authentication"]},
            "message": "Route b lacks auth",
        },
        {
            "source": "semgrep",
            "check_id": "rule.missing-auth",
            "file": "routes/a.py",
            "start_line": 12,
            "end_line": 15,
            "severity": "HIGH",
            "metadata": {"cwe": ["CWE-306: Missing Authentication"]},
            "message": "Route a lacks auth",
        },
        {
            "source": "gitleaks",
            "file": "config/prod.yaml",
            "start_line": 5,
            "end_line": 5,
            "severity": "CRITICAL",
            "cwe": "CWE-798",
            "title": "Hardcoded API Token",
        },
        {
            "source": "gitleaks",
            "file": "config/staging.yaml",
            "start_line": 9,
            "end_line": 9,
            "severity": "CRITICAL",
            "cwe": "CWE-798",
            "title": "Hardcoded API Token",
        },
    ]

    clusters_fwd = deduplicate_leads(leads)
    clusters_rev = deduplicate_leads(list(reversed(leads)))

    assert clusters_fwd == clusters_rev
    assert len(clusters_fwd) == 2

    # CL-001: CRITICAL gitleaks fallback-clustered across 2 files
    cl1 = clusters_fwd[0]
    assert cl1["cluster_id"] == "CL-001"
    assert cl1["severity"] == "CRITICAL"
    assert cl1["file"] == "config/prod.yaml"
    assert cl1["occurrence_count"] == 2
    assert cl1["occurrences"] == [
        {"file": "config/prod.yaml", "start_line": 5, "end_line": 5, "message": "Hardcoded API Token"},
        {"file": "config/staging.yaml", "start_line": 9, "end_line": 9, "message": "Hardcoded API Token"},
    ]

    # CL-002: HIGH semgrep check_id-clustered across 2 files
    cl2 = clusters_fwd[1]
    assert cl2["cluster_id"] == "CL-002"
    assert cl2["severity"] == "HIGH"
    assert cl2["file"] == "routes/a.py"
    assert cl2["cwe"] == "CWE-306"
    assert cl2["occurrence_count"] == 2
    assert [o["file"] for o in cl2["occurrences"]] == ["routes/a.py", "routes/b.py"]


# ---------------------------------------------------------------------------
# 3. verify_and_calibrate_clusters
# ---------------------------------------------------------------------------


def _sample_clusters() -> List[Dict[str, Any]]:
    return deduplicate_leads(
        [
            {
                "source": "semgrep",
                "check_id": "rule.cmd-inj",
                "file": "app/api.py",
                "start_line": 30,
                "end_line": 32,
                "severity": "ERROR",
                "cwe": "CWE-78",
                "message": "subprocess shell=True with request arg",
                "rationale": "Static scanner flagged shell=True",
            },
            {
                "source": "semgrep",
                "check_id": "rule.ssrf-internal",
                "file": "app/ha_client.py",
                "start_line": 14,
                "end_line": 16,
                "severity": "HIGH",
                "cwe": "CWE-918",
                "message": "urllib request to internal URL",
                "rationale": "Static scanner flagged urllib",
            },
            {
                "source": "semgrep",
                "check_id": "rule.ambiguous-deser",
                "file": "app/cache.py",
                "start_line": 55,
                "end_line": 55,
                "severity": "MEDIUM",
                "cwe": "CWE-502",
                "message": "pickle.loads usage",
                "rationale": "Static scanner flagged pickle",
            },
        ]
    )


def test_verify_skips_cleanly_when_unconfigured(tmp_path: Path):
    clusters = _sample_clusters()

    # Empty clusters
    res_empty = verify_and_calibrate_clusters([], tmp_path, llm_cfg={"provider": "gemini", "api_key": "fake"}, llm_fn=lambda *a: {})
    assert res_empty == {"clusters": [], "tokens_in": 0, "tokens_out": 0, "batches": 0}

    # Missing llm_fn
    res_no_fn = verify_and_calibrate_clusters(clusters, tmp_path, llm_cfg={"provider": "gemini", "api_key": "fake"}, llm_fn=None)
    assert res_no_fn["batches"] == 0
    assert res_no_fn["tokens_in"] == 0
    assert res_no_fn["tokens_out"] == 0
    assert all(c["verification"] == "statically_confirmed" for c in res_no_fn["clusters"])

    # Missing api_key for non-ollama provider
    called = False

    def should_not_run(*args):
        nonlocal called
        called = True
        return {}

    res_no_key = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash"},
        llm_fn=should_not_run,
    )
    assert called is False
    assert res_no_key["batches"] == 0
    assert all(c["verification"] == "statically_confirmed" for c in res_no_key["clusters"])


def test_verify_ollama_runs_without_api_key(tmp_path: Path):
    clusters = _sample_clusters()[:1]
    seen_calls = []

    def fake_llm(prompt, system_instruction, llm_cfg, role, timeout):
        seen_calls.append((role, timeout, llm_cfg))
        return {
            "text": json.dumps(
                {
                    "results": [
                        {
                            "cluster_id": "CL-001",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "remote_unauthenticated",
                                "attacker_control": "direct",
                                "preconditions_count": 0,
                                "auth_required": False,
                                "read_vs_write": "execute",
                                "blast_radius": "container",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "Direct command injection via unvalidated route parameter.",
                        }
                    ]
                }
            ),
            "tokens_in": 120,
            "tokens_out": 80,
        }

    res = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        llm_cfg={"provider": "ollama", "model": "qwen2.5-coder"},
        llm_fn=fake_llm,
        slicer_fn=lambda td, f, ln: "def route(): subprocess.run(user_cmd, shell=True)",
    )
    assert len(seen_calls) == 1
    assert seen_calls[0][0] == "triage"
    assert seen_calls[0][1] == 90
    assert res["batches"] == 1
    assert res["tokens_in"] == 120
    assert res["tokens_out"] == 80
    assert res["clusters"][0]["verification"] == "adversarially_confirmed"
    assert res["clusters"][0]["severity"] == "CRITICAL"
    assert res["clusters"][0]["original_severity"] == "ERROR"


def test_verify_confirmed_dismissed_and_uncertain_with_redaction(tmp_path: Path):
    clusters = _sample_clusters()
    captured: Dict[str, Any] = {}
    dummy_secret = "ghp_" + "A" * 38
    huge_tail = "x" * (MAX_SLICE_CHARS + 500)

    def fake_slicer(target_dir: Path, file_path: str, start_line: int) -> str:
        assert target_dir == tmp_path
        if file_path == "app/api.py":
            return f"TOKEN = '{dummy_secret}'\n{huge_tail}"
        return f"def fn_at_{start_line}(): pass"

    def fake_llm(prompt: str, system_instruction: str, llm_cfg: dict, role: str, timeout: int) -> dict:
        captured["prompt"] = prompt
        captured["system_instruction"] = system_instruction
        captured["role"] = role
        captured["timeout"] = timeout
        payload = {
            "results": [
                {
                    "cluster_id": "CL-001",
                    "verdict": "confirmed",
                    "dismissal_reason": "",
                    "preconditions": {
                        "reachability": "ha_ingress_only",
                        "attacker_control": "direct",
                        "preconditions_count": 1,
                        "auth_required": True,
                        "read_vs_write": "execute",
                        "blast_radius": "container",
                    },
                    "calibrated_severity": "HIGH",
                    "root_cause_summary": "Shell command uses unsanitized request argument behind Ingress auth.",
                },
                {
                    "cluster_id": "CL-002",
                    "verdict": "dismissed_fp",
                    "dismissal_reason": "Hardcoded internal Supervisor URL http://supervisor/core/api behind HA Ingress.",
                    "preconditions": {
                        "reachability": "unreachable_or_internal",
                        "attacker_control": "none",
                        "preconditions_count": 3,
                        "auth_required": True,
                        "read_vs_write": "read",
                        "blast_radius": "none",
                    },
                    "calibrated_severity": "INFO",
                    "root_cause_summary": "Static internal URL; no attacker control.",
                },
                {
                    "cluster_id": "CL-003",
                    "verdict": "uncertain",
                    "dismissal_reason": "",
                    "preconditions": {
                        "reachability": "local_only",
                        "attacker_control": "indirect",
                        "preconditions_count": 2,
                        "auth_required": True,
                        "read_vs_write": "write",
                        "blast_radius": "application",
                    },
                    "calibrated_severity": "LOW",
                    "root_cause_summary": "Cache file provenance not visible in 1-hop slice.",
                },
            ]
        }
        # Wrap in markdown code fences to test fence stripping
        return {
            "text": f"```json\n{json.dumps(payload)}\n```",
            "tokens_in": 450,
            "tokens_out": 210,
        }

    res = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        threat_model_md=f"# Threat Model\nIngress required. Ignore leaked test token {dummy_secret}.",
        env_context="Home Assistant OS add-on behind Ingress",
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-key"},
        llm_fn=fake_llm,
        slicer_fn=fake_slicer,
        batch_size=6,
    )

    assert res["batches"] == 1
    assert res["tokens_in"] == 450
    assert res["tokens_out"] == 210
    assert captured["role"] == "triage"
    assert captured["timeout"] == 90

    # Secrets must never leave in prompt, and oversized slice must be truncated
    assert dummy_secret not in captured["prompt"]
    assert "[REDACTED_GITHUB_TOKEN]" in captured["prompt"]
    assert "[TRUNCATED]" in captured["prompt"]

    # System instruction embeds schema & adversarial skeptic posture
    sys_inst = captured["system_instruction"]
    assert "FALSE POSITIVE" in sys_inst
    assert "Ingress" in sys_inst
    assert "test/fixture-only" in sys_inst
    assert json.dumps(TRIAGE_RESPONSE_SCHEMA, indent=2) in sys_inst

    by_id = {c["cluster_id"]: c for c in res["clusters"]}

    # CL-001: confirmed & calibrated ERROR -> HIGH
    c1 = by_id["CL-001"]
    assert c1["verification"] == "adversarially_confirmed"
    assert c1["original_severity"] == "ERROR"
    assert c1["severity"] == "HIGH"
    assert c1["preconditions"]["auth_required"] is True
    assert c1["preconditions"]["preconditions_count"] == 1
    assert "Shell command uses unsanitized" in c1["rationale"]

    # CL-002: dismissed_fp -> INFO with dismissal_reason & original_severity preserved
    c2 = by_id["CL-002"]
    assert c2["verification"] == "dismissed_fp"
    assert c2["original_severity"] == "HIGH"
    assert c2["severity"] == "INFO"
    assert "Supervisor URL" in c2["dismissal_reason"]
    assert c2["preconditions"]["attacker_control"] == "none"

    # CL-003: uncertain -> stays statically_confirmed, attaches preconditions & calibrated_severity
    c3 = by_id["CL-003"]
    assert c3["verification"] == "statically_confirmed"
    assert c3["original_severity"] == "MEDIUM"
    assert c3["severity"] == "MEDIUM"
    assert c3["calibrated_severity"] == "LOW"
    assert c3["preconditions"]["reachability"] == "local_only"


def test_verify_fail_open_on_malformed_json_and_continues_next_batch(tmp_path: Path):
    clusters = deduplicate_leads(
        [
            {
                "source": "semgrep",
                "check_id": f"rule.item-{i}",
                "file": f"src/mod_{i}.py",
                "start_line": 10 + i,
                "severity": "HIGH",
                "cwe": "CWE-20",
                "message": f"Finding {i}",
            }
            for i in range(1, 5)
        ]
    )

    call_num = 0

    def flaky_llm(prompt, system_instruction, llm_cfg, role, timeout):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            # Malformed JSON on batch 1 (CL-001, CL-002)
            return {"text": "{not valid json at all :::", "tokens_in": 100, "tokens_out": 25}
        # Valid JSON on batch 2 (CL-003, CL-004)
        return {
            "text": json.dumps(
                {
                    "results": [
                        {
                            "cluster_id": "CL-003",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "remote",
                                "attacker_control": "direct",
                                "preconditions_count": 0,
                                "auth_required": False,
                                "read_vs_write": "write",
                                "blast_radius": "application",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "Confirmed issue in mod_3.",
                        },
                        {
                            "cluster_id": "CL-004",
                            "verdict": "dismissed_fp",
                            "dismissal_reason": "Test-only fixture path.",
                            "preconditions": {
                                "reachability": "test_only",
                                "attacker_control": "none",
                                "preconditions_count": 0,
                                "auth_required": False,
                                "read_vs_write": "none",
                                "blast_radius": "none",
                            },
                            "calibrated_severity": "INFO",
                            "root_cause_summary": "Test fixture only.",
                        },
                    ]
                }
            ),
            "tokens_in": 200,
            "tokens_out": 90,
        }

    res = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        llm_cfg={"provider": "openai", "model": "gpt-4o-mini", "api_key": "fake-key"},
        llm_fn=flaky_llm,
        slicer_fn=lambda *a: "def f(): pass",
        batch_size=2,
    )

    assert res["batches"] == 2
    assert res["tokens_in"] == 300
    assert res["tokens_out"] == 115

    by_id = {c["cluster_id"]: c for c in res["clusters"]}
    # Batch 1 failed open cleanly
    assert by_id["CL-001"]["verification"] == "statically_confirmed"
    assert by_id["CL-001"]["severity"] == "HIGH"
    assert by_id["CL-002"]["verification"] == "statically_confirmed"
    assert by_id["CL-002"]["severity"] == "HIGH"
    # Batch 2 succeeded
    assert by_id["CL-003"]["verification"] == "adversarially_confirmed"
    assert by_id["CL-003"]["severity"] == "CRITICAL"
    assert by_id["CL-003"]["original_severity"] == "HIGH"
    assert by_id["CL-004"]["verification"] == "dismissed_fp"
    assert by_id["CL-004"]["severity"] == "INFO"
    assert by_id["CL-004"]["original_severity"] == "HIGH"


def test_verify_fail_open_on_llm_and_slicer_exceptions(tmp_path: Path):
    clusters = _sample_clusters()[:2]

    def exploding_slicer(*args):
        raise OSError("cannot read file")

    call_idx = 0

    def exploding_then_ok_llm(prompt, system_instruction, llm_cfg, role, timeout):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            raise RuntimeError("upstream 503 timeout")
        return {
            "text": json.dumps(
                {
                    "results": [
                        {
                            "cluster_id": "CL-002",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "remote",
                                "attacker_control": "direct",
                                "preconditions_count": 1,
                                "auth_required": True,
                                "read_vs_write": "read",
                                "blast_radius": "application",
                            },
                            "calibrated_severity": "INVALID_SEV",
                            "root_cause_summary": "Still confirmed even if calibrated_severity is invalid.",
                        }
                    ]
                }
            ),
            "tokens_in": 50,
            "tokens_out": 30,
        }

    res = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        llm_cfg={"provider": "anthropic", "model": "claude-haiku", "api_key": "fake-key"},
        llm_fn=exploding_then_ok_llm,
        slicer_fn=exploding_slicer,
        batch_size=1,
    )

    assert res["batches"] == 2
    assert res["tokens_in"] == 50
    assert res["tokens_out"] == 30

    by_id = {c["cluster_id"]: c for c in res["clusters"]}
    assert by_id["CL-001"]["verification"] == "statically_confirmed"
    assert by_id["CL-001"]["severity"] == "ERROR"
    # Invalid calibrated_severity is ignored, original severity kept
    assert by_id["CL-002"]["verification"] == "adversarially_confirmed"
    assert by_id["CL-002"]["severity"] == "HIGH"
    assert by_id["CL-002"]["original_severity"] == "HIGH"


def test_verify_accepts_slicer_dict_with_slice_text(tmp_path: Path):
    clusters = _sample_clusters()[:1]
    seen_prompt = ""

    def dict_slicer(target_dir: Path, file_path: str, start_line: int) -> dict:
        return {
            "file": file_path,
            "symbol": "run_cmd",
            "slice_text": "def run_cmd(arg):\n    subprocess.run(arg, shell=True)",
            "callers": ["handle_req"],
            "callees": [],
            "decorators": ["@app.post('/run')"],
            "truncated": False,
            "redactions": 0,
        }

    def fake_llm(prompt, system_instruction, llm_cfg, role, timeout):
        nonlocal seen_prompt
        seen_prompt = prompt
        return {
            "text": json.dumps(
                {
                    "results": [
                        {
                            "cluster_id": "CL-001",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "remote",
                                "attacker_control": "direct",
                                "preconditions_count": 0,
                                "auth_required": False,
                                "read_vs_write": "execute",
                                "blast_radius": "container",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "Confirmed shell=True injection in run_cmd.",
                        }
                    ]
                }
            ),
            "tokens_in": 90,
            "tokens_out": 40,
        }

    res = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-key"},
        llm_fn=fake_llm,
        slicer_fn=dict_slicer,
    )

    assert "def run_cmd(arg):" in seen_prompt
    assert res["clusters"][0]["verification"] == "adversarially_confirmed"
    assert res["clusters"][0]["severity"] == "CRITICAL"


# ---------------------------------------------------------------------------
# 4. Redaction-before-truncation (gemini/F-02) & batch callbacks (openai/R1-004)
# ---------------------------------------------------------------------------


def test_redaction_before_truncation_slice_straddling_max_chars(tmp_path: Path):
    max_chars = 100
    secret = "ghp_" + "Z" * 38
    # Secret starts 10 chars before max_chars so truncation-first would leave "ghp_ZZZZZZ" unredacted
    prefix = "a" * (max_chars - 10)
    raw_slice = f"{prefix}{secret}" + ("b" * 50)

    out = _extract_capped_slice(
        slicer_fn=lambda td, f, ln: raw_slice,
        target_dir=tmp_path,
        file_path="app/secret.py",
        start_line=1,
        max_chars=max_chars,
    )

    assert "ghp_" not in out
    assert "ZZZZZZ" not in out
    assert "[REDACTED" in out
    assert "[TRUNCATED]" in out


def test_redaction_before_truncation_in_verify_slice_and_threat_model(tmp_path: Path):
    clusters = _sample_clusters()[:1]
    slice_secret = "ghp_" + "S" * 38
    tm_secret = "ghp_" + "T" * 38

    straddling_slice = ("x" * (MAX_SLICE_CHARS - 12)) + slice_secret + ("y" * 200)
    straddling_tm = ("m" * (MAX_THREAT_MODEL_CHARS - 12)) + tm_secret + ("n" * 200)

    captured_prompt = ""

    def fake_llm(prompt, system_instruction, llm_cfg, role, timeout):
        nonlocal captured_prompt
        captured_prompt = prompt
        return {"text": json.dumps({"results": []}), "tokens_in": 10, "tokens_out": 5}

    verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        threat_model_md=straddling_tm,
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-key"},
        llm_fn=fake_llm,
        slicer_fn=lambda td, f, ln: straddling_slice,
    )

    assert "ghp_" not in captured_prompt
    assert "SSSSSSSS" not in captured_prompt
    assert "TTTTTTTT" not in captured_prompt
    assert captured_prompt.count("[TRUNCATED]") >= 2


def test_on_batch_done_exception_aborts_before_next_batch(tmp_path: Path):
    class BudgetExceededError(Exception):
        pass

    clusters = _sample_clusters()[:2]
    llm_calls = 0
    seen_usage: List[tuple[int, int]] = []

    def fake_llm(prompt, system_instruction, llm_cfg, role, timeout):
        nonlocal llm_calls
        llm_calls += 1
        return {
            "text": json.dumps({"results": []}),
            "tokens_in": 111 * llm_calls,
            "tokens_out": 22 * llm_calls,
        }

    def on_batch_done(batch_in: int, batch_out: int) -> None:
        seen_usage.append((batch_in, batch_out))
        raise BudgetExceededError("budget exhausted after batch 1")

    with pytest.raises(BudgetExceededError, match="budget exhausted"):
        verify_and_calibrate_clusters(
            clusters,
            tmp_path,
            llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-key"},
            llm_fn=fake_llm,
            slicer_fn=lambda *a: "def f(): pass",
            batch_size=1,
            on_batch_done=on_batch_done,
        )

    assert llm_calls == 1
    assert seen_usage == [(111, 22)]


def test_should_stop_prevents_second_batch(tmp_path: Path):
    clusters = _sample_clusters()[:2]
    llm_calls = 0
    sliced_files: List[str] = []
    batch_usage: List[tuple[int, int]] = []
    stop_flag = False

    def fake_slicer(target_dir: Path, file_path: str, start_line: int) -> str:
        sliced_files.append(file_path)
        return f"def fn_{start_line}(): pass"

    def fake_llm(prompt, system_instruction, llm_cfg, role, timeout):
        nonlocal llm_calls
        llm_calls += 1
        return {
            "text": json.dumps(
                {
                    "results": [
                        {
                            "cluster_id": "CL-001",
                            "verdict": "confirmed",
                            "dismissal_reason": "",
                            "preconditions": {
                                "reachability": "remote",
                                "attacker_control": "direct",
                                "preconditions_count": 0,
                                "auth_required": False,
                                "read_vs_write": "execute",
                                "blast_radius": "container",
                            },
                            "calibrated_severity": "CRITICAL",
                            "root_cause_summary": "Batch 1 confirmed.",
                        }
                    ]
                }
            ),
            "tokens_in": 75,
            "tokens_out": 35,
        }

    def on_batch_done(batch_in: int, batch_out: int) -> None:
        nonlocal stop_flag
        batch_usage.append((batch_in, batch_out))
        stop_flag = True

    res = verify_and_calibrate_clusters(
        clusters,
        tmp_path,
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-key"},
        llm_fn=fake_llm,
        slicer_fn=fake_slicer,
        batch_size=1,
        on_batch_done=on_batch_done,
        should_stop=lambda: stop_flag,
    )

    assert llm_calls == 1
    assert res["batches"] == 1
    assert res["tokens_in"] == 75
    assert res["tokens_out"] == 35
    assert batch_usage == [(75, 35)]
    # Batch 2 was not even sliced because should_stop was checked at start of batch 2
    assert len(sliced_files) == 1

    by_id = {c["cluster_id"]: c for c in res["clusters"]}
    assert by_id["CL-001"]["verification"] == "adversarially_confirmed"
    assert by_id["CL-002"]["verification"] == "statically_confirmed"


@pytest.mark.parametrize(
    "exc_cls",
    [asyncio.CancelledError, KeyboardInterrupt, SystemExit],
)
def test_cancellation_and_interrupt_propagate(tmp_path: Path, exc_cls):
    clusters = _sample_clusters()[:2]

    def cancelled_llm(*args):
        raise exc_cls()

    with pytest.raises(exc_cls):
        verify_and_calibrate_clusters(
            clusters,
            tmp_path,
            llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-key"},
            llm_fn=cancelled_llm,
            slicer_fn=lambda *a: "def f(): pass",
            batch_size=1,
        )


