import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from scanners import trivy_runner
from scanners.trivy_runner import (
    parse_trivy_results,
    run_trivy,
    should_skip_db_update,
)


REALISTIC_TRIVY_PAYLOAD = {
    "SchemaVersion": 2,
    "ArtifactName": "/tmp/sample-app",
    "ArtifactType": "filesystem",
    "Results": [
        {
            "Target": "requirements.txt",
            "Class": "lang-pkgs",
            "Type": "pip",
            "Vulnerabilities": [
                {
                    "VulnerabilityID": "CVE-2024-35195",
                    "PkgName": "requests",
                    "InstalledVersion": "2.31.0",
                    "FixedVersion": "2.32.0",
                    "Title": "Requests Session does not verify certs after verify=False",
                    "Severity": "medium",
                    "CweIDs": ["CWE-670"],
                },
                {
                    "VulnerabilityID": "CVE-2025-99999",
                    "PkgName": "legacy-lib",
                    "InstalledVersion": "0.9.1",
                    "Title": "Unpatched arbitrary deserialization",
                    "Severity": "CRITICAL",
                },
            ],
        },
        {
            "Target": "Dockerfile",
            "Class": "config",
            "Type": "dockerfile",
            "Misconfigurations": [
                {
                    "ID": "DS002",
                    "AVDID": "AVD-DS-0002",
                    "Title": "Image user should not be 'root'",
                    "Message": "Specify at least 1 USER command in Dockerfile with non-root user",
                    "Resolution": "Add 'USER <non root user name>' line to the Dockerfile",
                    "Severity": "high",
                    "Status": "FAIL",
                    "CauseMetadata": {
                        "StartLine": 1,
                        "EndLine": 14,
                    },
                },
                {
                    "ID": "DS001",
                    "Title": "Passing check should be ignored",
                    "Message": "OK",
                    "Severity": "LOW",
                    "Status": "PASS",
                    "CauseMetadata": {"StartLine": 1, "EndLine": 1},
                },
            ],
        },
        {
            "Target": "deploy/k8s.yaml",
            "Class": "config",
            "Type": "kubernetes",
            "Misconfigurations": [
                {
                    "ID": "KSV001",
                    "AVDID": "AVD-KSV-0001",
                    "Title": "Process can elevate its own privileges",
                    "Message": "Container 'web' should set allowPrivilegeEscalation to false",
                    "Resolution": "Set 'set containers[].securityContext.allowPrivilegeEscalation' to 'false'.",
                    "Severity": "MEDIUM",
                    "Status": "FAIL",
                    "CauseMetadata": {
                        "StartLine": 22,
                        "EndLine": 35,
                    },
                }
            ],
        },
    ],
}

MISCONFIG_ONLY_PAYLOAD = {
    "SchemaVersion": 2,
    "Results": [REALISTIC_TRIVY_PAYLOAD["Results"][1]],
}


def _create_db(cache_dir: Path, age_seconds: float = 0.0) -> Path:
    db_file = cache_dir / "db" / "trivy.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_file.write_bytes(b"mock-trivy-db")
    if age_seconds > 0:
        old_time = time.time() - age_seconds
        os.utime(db_file, (old_time, old_time))
    return db_file


def test_parse_trivy_results_vulns_and_misconfigs():
    leads = parse_trivy_results(REALISTIC_TRIVY_PAYLOAD)
    assert len(leads) == 4

    # 1. Fixed CVE with explicit CWE
    vuln_fixed = leads[0]
    assert vuln_fixed["source"] == "trivy_vuln"
    assert vuln_fixed["check_id"] == "CVE-2024-35195"
    assert vuln_fixed["file"] == "requirements.txt"
    assert vuln_fixed["start_line"] == 1
    assert vuln_fixed["end_line"] == 1
    assert vuln_fixed["severity"] == "MEDIUM"
    assert "requests" in vuln_fixed["message"]
    assert "2.31.0" in vuln_fixed["message"]
    assert "2.32.0" in vuln_fixed["message"]
    assert "Requests Session does not verify certs" in vuln_fixed["message"]
    assert vuln_fixed["metadata"] == {
        "cwe": ["CWE-670"],
        "pkg": "requests",
        "installed": "2.31.0",
        "fixed": "2.32.0",
    }

    # 2. Unfixed CVE without CweIDs
    vuln_unfixed = leads[1]
    assert vuln_unfixed["source"] == "trivy_vuln"
    assert vuln_unfixed["check_id"] == "CVE-2025-99999"
    assert vuln_unfixed["severity"] == "CRITICAL"
    assert "no fix available" in vuln_unfixed["message"]
    assert vuln_unfixed["metadata"]["pkg"] == "legacy-lib"
    assert vuln_unfixed["metadata"]["installed"] == "0.9.1"
    assert vuln_unfixed["metadata"]["fixed"] == ""
    assert vuln_unfixed["metadata"]["cwe"] == ["CWE-1395"]

    # 3. Dockerfile misconfig (PASS entry DS001 skipped)
    misconf_df = leads[2]
    assert misconf_df["source"] == "trivy_misconfig"
    assert misconf_df["check_id"] == "DS002"
    assert misconf_df["file"] == "Dockerfile"
    assert misconf_df["start_line"] == 1
    assert misconf_df["end_line"] == 14
    assert misconf_df["severity"] == "HIGH"
    assert "Image user should not be 'root'" in misconf_df["message"]
    assert "Specify at least 1 USER command" in misconf_df["message"]
    assert misconf_df["metadata"] == {
        "cwe": ["CWE-16"],
        "resolution": "Add 'USER <non root user name>' line to the Dockerfile",
    }

    # 4. YAML misconfig
    misconf_k8s = leads[3]
    assert misconf_k8s["source"] == "trivy_misconfig"
    assert misconf_k8s["check_id"] == "KSV001"
    assert misconf_k8s["file"] == "deploy/k8s.yaml"
    assert misconf_k8s["start_line"] == 22
    assert misconf_k8s["end_line"] == 35
    assert misconf_k8s["severity"] == "MEDIUM"
    assert misconf_k8s["metadata"]["cwe"] == ["CWE-16"]
    assert "allowPrivilegeEscalation" in misconf_k8s["metadata"]["resolution"]


def test_parse_trivy_results_with_target_dir_and_edge_cases():
    leads = parse_trivy_results(REALISTIC_TRIVY_PAYLOAD, target_dir=Path("/addons/demo"))
    assert leads[0]["file"] == "/addons/demo/requirements.txt"
    assert leads[2]["file"] == "/addons/demo/Dockerfile"
    assert leads[3]["file"] == "/addons/demo/deploy/k8s.yaml"

    assert parse_trivy_results({}) == []
    assert parse_trivy_results({"Results": None}) == []
    assert parse_trivy_results({"Results": []}) == []


def test_should_skip_db_update_checks_existence_age_and_offline(tmp_path):
    # No DB yet
    assert should_skip_db_update(tmp_path, max_age_hours=24, offline=False) == (False, False)
    assert should_skip_db_update(tmp_path, max_age_hours=24, offline=True) == (True, False)

    # Fresh DB (<24h)
    _create_db(tmp_path, age_seconds=60)
    assert should_skip_db_update(tmp_path, max_age_hours=24, offline=False) == (True, True)
    assert should_skip_db_update(tmp_path, max_age_hours=24, offline=True) == (True, True)

    # Stale DB (>24h)
    _create_db(tmp_path, age_seconds=30 * 3600)
    assert should_skip_db_update(tmp_path, max_age_hours=24, offline=False) == (False, True)
    assert should_skip_db_update(tmp_path, max_age_hours=24, offline=True) == (True, True)


def test_run_trivy_missing_binary_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(trivy_runner, "FALLBACK_TRIVY_BIN", tmp_path / "nonexistent-trivy")
    with patch("scanners.trivy_runner.shutil.which", return_value=None), \
         patch("scanners.trivy_runner.subprocess.run") as mock_run:
        leads = run_trivy(tmp_path, cache_dir=tmp_path / "cache")
        assert leads == []
        mock_run.assert_not_called()


def test_run_trivy_uses_fallback_binary_when_not_on_path(tmp_path, monkeypatch):
    fake_bin = tmp_path / "trivy"
    fake_bin.write_text("#!/bin/sh\n")
    monkeypatch.setattr(trivy_runner, "FALLBACK_TRIVY_BIN", fake_bin)
    cache_dir = tmp_path / "cache"
    _create_db(cache_dir, age_seconds=10)

    mock_res = MagicMock(returncode=0, stdout=json.dumps(MISCONFIG_ONLY_PAYLOAD), stderr="")
    with patch("scanners.trivy_runner.shutil.which", return_value=None), \
         patch("scanners.trivy_runner.subprocess.run", return_value=mock_res) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir)
        assert len(leads) == 1
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == str(fake_bin)


def test_run_trivy_offline_no_db_runs_misconfig_only(tmp_path):
    cache_dir = tmp_path / "cache"
    mock_res = MagicMock(returncode=0, stdout=json.dumps(MISCONFIG_ONLY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", return_value=mock_res) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir, offline=True)
        assert len(leads) == 1
        assert leads[0]["source"] == "trivy_misconfig"
        cmd = mock_run.call_args[0][0]
        assert cmd[:4] == ["/usr/bin/trivy", "fs", "--format", "json"]
        assert "--quiet" in cmd
        assert "--cache-dir" in cmd
        assert str(cache_dir) in cmd
        assert "--skip-dirs" in cmd
        assert ".git,.venv,venv,node_modules,__pycache__" in cmd
        scanners_idx = cmd.index("--scanners")
        assert cmd[scanners_idx + 1] == "misconfig"
        assert "--offline-scan" in cmd
        assert "--skip-check-update" in cmd
        assert "--skip-version-check" in cmd
        assert "--skip-db-update" not in cmd
        assert "--skip-java-db-update" not in cmd
        assert cmd[-1] == str(tmp_path)


def test_run_trivy_offline_with_db_uses_skip_update_and_offline_scan(tmp_path):
    cache_dir = tmp_path / "cache"
    _create_db(cache_dir, age_seconds=48 * 3600)  # stale, but offline=True still uses it
    mock_res = MagicMock(returncode=0, stdout=json.dumps(REALISTIC_TRIVY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", return_value=mock_res) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir, offline=True)
        assert len(leads) == 4
        cmd = mock_run.call_args[0][0]
        scanners_idx = cmd.index("--scanners")
        assert cmd[scanners_idx + 1] == "vuln,misconfig"
        assert "--offline-scan" in cmd
        assert "--skip-db-update" in cmd
        assert "--skip-check-update" in cmd
        assert "--skip-java-db-update" in cmd
        assert "--skip-version-check" in cmd


def test_run_trivy_fresh_db_online_skips_db_update_without_offline_scan(tmp_path):
    cache_dir = tmp_path / "cache"
    _create_db(cache_dir, age_seconds=120)
    mock_res = MagicMock(returncode=0, stdout=json.dumps(REALISTIC_TRIVY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", return_value=mock_res) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir, offline=False)
        assert len(leads) == 4
        cmd = mock_run.call_args[0][0]
        scanners_idx = cmd.index("--scanners")
        assert cmd[scanners_idx + 1] == "vuln,misconfig"
        assert "--skip-db-update" in cmd
        assert "--skip-version-check" in cmd
        assert "--offline-scan" not in cmd
        assert "--skip-check-update" not in cmd
        assert "--skip-java-db-update" not in cmd


def test_run_trivy_online_failure_retries_once_with_misconfig(tmp_path):
    cache_dir = tmp_path / "cache"  # no DB yet -> online vuln,misconfig attempt
    failed_res = MagicMock(returncode=1, stdout="", stderr="failed to download vulnerability DB")
    retry_res = MagicMock(returncode=0, stdout=json.dumps(MISCONFIG_ONLY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", side_effect=[failed_res, retry_res]) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir, offline=False)
        assert len(leads) == 1
        assert leads[0]["source"] == "trivy_misconfig"
        assert leads[0]["check_id"] == "DS002"
        assert mock_run.call_count == 2

        first_cmd = mock_run.call_args_list[0][0][0]
        second_cmd = mock_run.call_args_list[1][0][0]
        assert first_cmd[first_cmd.index("--scanners") + 1] == "vuln,misconfig"
        assert "--skip-db-update" not in first_cmd
        assert "--offline-scan" not in first_cmd
        assert second_cmd[second_cmd.index("--scanners") + 1] == "misconfig"
        assert "--offline-scan" in second_cmd
        assert "--skip-check-update" in second_cmd
        assert "--skip-version-check" in second_cmd
        assert "--skip-db-update" not in second_cmd


def test_run_trivy_uses_env_cache_dir_when_not_passed(tmp_path, monkeypatch):
    env_cache = tmp_path / "env-cache"
    _create_db(env_cache, age_seconds=5)
    monkeypatch.setenv("TRIVY_CACHE_DIR", str(env_cache))
    mock_res = MagicMock(returncode=0, stdout=json.dumps(MISCONFIG_ONLY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", return_value=mock_res) as mock_run:
        leads = run_trivy(tmp_path)
        assert len(leads) == 1
        cmd = mock_run.call_args[0][0]
        assert cmd[cmd.index("--cache-dir") + 1] == str(env_cache)
        assert "--skip-db-update" in cmd


def test_run_trivy_fail_open_on_subprocess_and_json_errors(tmp_path):
    cache_dir = tmp_path / "cache"
    _create_db(cache_dir, age_seconds=5)

    # TimeoutExpired
    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", side_effect=subprocess.TimeoutExpired("trivy", 10)):
        assert run_trivy(tmp_path, cache_dir=cache_dir, timeout=10) == []

    # Invalid JSON stdout
    bad_json = MagicMock(returncode=0, stdout="{not valid json", stderr="")
    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", return_value=bad_json):
        assert run_trivy(tmp_path, cache_dir=cache_dir) == []

    # Both primary and fallback fail when no DB exists
    empty_cache = tmp_path / "empty-cache"
    fail1 = MagicMock(returncode=1, stdout="", stderr="db error")
    fail2 = MagicMock(returncode=1, stdout="", stderr="misconfig error")
    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch("scanners.trivy_runner.subprocess.run", side_effect=[fail1, fail2]) as mock_run:
        assert run_trivy(tmp_path, cache_dir=empty_cache, offline=False) == []
        assert mock_run.call_count == 2


def test_run_trivy_online_timeout_retries_with_offline_misconfig(tmp_path):
    cache_dir = tmp_path / "empty_timeout_cache"  # no local DB -> online vuln,misconfig attempt
    retry_res = MagicMock(returncode=0, stdout=json.dumps(MISCONFIG_ONLY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch(
             "scanners.trivy_runner.subprocess.run",
             side_effect=[subprocess.TimeoutExpired("trivy", 15), retry_res],
         ) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir, offline=False, timeout=15)
        assert len(leads) == 1
        assert leads[0]["source"] == "trivy_misconfig"
        assert leads[0]["check_id"] == "DS002"
        assert mock_run.call_count == 2

        first_cmd = mock_run.call_args_list[0][0][0]
        second_cmd = mock_run.call_args_list[1][0][0]
        assert first_cmd[first_cmd.index("--scanners") + 1] == "vuln,misconfig"
        assert second_cmd[second_cmd.index("--scanners") + 1] == "misconfig"
        assert "--offline-scan" in second_cmd
        assert "--skip-check-update" in second_cmd
        assert "--skip-version-check" in second_cmd


def test_run_trivy_fresh_db_online_timeout_retries_with_offline_misconfig(tmp_path):
    cache_dir = tmp_path / "fresh_timeout_cache"
    _create_db(cache_dir, age_seconds=5)
    retry_res = MagicMock(returncode=0, stdout=json.dumps(MISCONFIG_ONLY_PAYLOAD), stderr="")

    with patch("scanners.trivy_runner.shutil.which", return_value="/usr/bin/trivy"), \
         patch(
             "scanners.trivy_runner.subprocess.run",
             side_effect=[subprocess.TimeoutExpired("trivy", 15), retry_res],
         ) as mock_run:
        leads = run_trivy(tmp_path, cache_dir=cache_dir, offline=False, timeout=15)
        assert len(leads) == 1
        assert leads[0]["source"] == "trivy_misconfig"
        assert leads[0]["check_id"] == "DS002"
        assert mock_run.call_count == 2

        first_cmd = mock_run.call_args_list[0][0][0]
        second_cmd = mock_run.call_args_list[1][0][0]
        assert "--skip-db-update" in first_cmd
        assert "--offline-scan" not in first_cmd
        assert second_cmd[second_cmd.index("--scanners") + 1] == "misconfig"
        assert "--offline-scan" in second_cmd
        assert "--skip-check-update" in second_cmd
        assert "--skip-version-check" in second_cmd

