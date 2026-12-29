import json
import jsonschema
import pytest

from harness.sarif import (
    SARIF_SCHEMA_URI,
    SARIF_VERSION,
    TOOL_NAME,
    _normalize_artifact_uri,
    build_sarif_report,
    map_severity_to_sarif_level,
)

# Strict offline SARIF 2.1.0 JSON Schema subset enforcing OASIS 2.1.0 constraints
# (Draft-07 compatible, zero network calls).
SARIF_210_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["$schema", "version", "runs"],
    "additionalProperties": False,
    "properties": {
        "$schema": {"type": "string", "minLength": 1},
        "version": {"type": "string", "enum": ["2.1.0"]},
        "runs": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["tool", "invocations", "results"],
                "additionalProperties": False,
                "properties": {
                    "tool": {
                        "type": "object",
                        "required": ["driver"],
                        "additionalProperties": False,
                        "properties": {
                            "driver": {
                                "type": "object",
                                "required": ["name", "version", "rules"],
                                "additionalProperties": False,
                                "properties": {
                                    "name": {"type": "string", "minLength": 1},
                                    "version": {"type": "string", "minLength": 1},
                                    "informationUri": {"type": "string", "minLength": 1},
                                    "rules": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "required": ["id", "shortDescription", "properties"],
                                            "additionalProperties": False,
                                            "properties": {
                                                "id": {"type": "string", "minLength": 1},
                                                "shortDescription": {
                                                    "type": "object",
                                                    "required": ["text"],
                                                    "additionalProperties": False,
                                                    "properties": {
                                                        "text": {"type": "string", "minLength": 1}
                                                    },
                                                },
                                                "properties": {
                                                    "type": "object",
                                                    "required": ["cwe", "tags"],
                                                    "properties": {
                                                        "cwe": {"type": "string"},
                                                        "tags": {
                                                            "type": "array",
                                                            "uniqueItems": True,
                                                            "items": {"type": "string", "minLength": 1},
                                                        },
                                                    },
                                                },
                                            },
                                        },
                                    },
                                },
                            }
                        },
                    },
                    "invocations": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["executionSuccessful", "properties"],
                            "additionalProperties": False,
                            "properties": {
                                "executionSuccessful": {"type": "boolean"},
                                "properties": {
                                    "type": "object",
                                    "required": ["job_id", "snapshot_ids"],
                                    "properties": {
                                        "job_id": {"type": "string"},
                                        "snapshot_ids": {"type": "object"},
                                    },
                                },
                            },
                        },
                    },
                    "results": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["ruleId", "level", "message", "locations", "properties"],
                            "additionalProperties": False,
                            "properties": {
                                "ruleId": {"type": "string", "minLength": 1},
                                "ruleIndex": {"type": "integer", "minimum": 0},
                                "level": {
                                    "type": "string",
                                    "enum": ["none", "note", "warning", "error"],
                                },
                                "message": {
                                    "type": "object",
                                    "required": ["text"],
                                    "additionalProperties": False,
                                    "properties": {
                                        "text": {"type": "string", "minLength": 1}
                                    },
                                },
                                "locations": {
                                    "type": "array",
                                    "minItems": 1,
                                    "items": {
                                        "type": "object",
                                        "required": ["physicalLocation"],
                                        "additionalProperties": False,
                                        "properties": {
                                            "physicalLocation": {
                                                "type": "object",
                                                "required": ["artifactLocation", "region"],
                                                "additionalProperties": False,
                                                "properties": {
                                                    "artifactLocation": {
                                                        "type": "object",
                                                        "required": ["uri"],
                                                        "additionalProperties": False,
                                                        "properties": {
                                                            "uri": {
                                                                "type": "string",
                                                                "minLength": 1,
                                                                "pattern": "^[^/]",
                                                            }
                                                        },
                                                    },
                                                    "region": {
                                                        "type": "object",
                                                        "required": ["startLine", "endLine"],
                                                        "additionalProperties": False,
                                                        "properties": {
                                                            "startLine": {"type": "integer", "minimum": 1},
                                                            "endLine": {"type": "integer", "minimum": 1},
                                                        },
                                                    },
                                                },
                                            }
                                        },
                                    },
                                },
                                "properties": {
                                    "type": "object",
                                    "required": ["cwe", "severity", "verification", "occurrence_count"],
                                    "properties": {
                                        "cwe": {"type": "string"},
                                        "severity": {"type": "string"},
                                        "verification": {"type": "string"},
                                        "occurrence_count": {"type": "integer", "minimum": 1},
                                        "preconditions": {},
                                    },
                                },
                                "suppressions": {
                                    "type": "array",
                                    "minItems": 1,
                                    "items": {
                                        "type": "object",
                                        "required": ["kind", "justification"],
                                        "additionalProperties": False,
                                        "properties": {
                                            "kind": {"type": "string", "enum": ["inSource", "external"]},
                                            "justification": {"type": "string", "minLength": 1},
                                        },
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
    },
}


@pytest.mark.parametrize(
    "severity,expected",
    [
        ("CRITICAL", "error"),
        ("HIGH", "error"),
        ("ERROR", "error"),
        ("critical", "error"),
        (" High ", "error"),
        ("MEDIUM", "warning"),
        ("WARNING", "warning"),
        ("medium", "warning"),
        ("LOW", "note"),
        ("INFO", "note"),
        ("info", "note"),
        ("UNKNOWN", "note"),
        ("", "note"),
        (None, "note"),
    ],
)
def test_map_severity_to_sarif_level(severity, expected):
    assert map_severity_to_sarif_level(severity) == expected


def _sample_job():
    return {
        "job_id": "job-abc123",
        "status": "completed",
        "snapshot_ids": {"/addons/demo": "sha256:deadbeef"},
        "findings": [
            {
                "id": "A-job-001",
                "check_id": "python.lang.security.audit.subprocess-shell-true",
                "cwe": "CWE-78",
                "title": "Subprocess shell=True injection",
                "file": "/app/runner.py",
                "start_line": 42,
                "end_line": 45,
                "severity": "HIGH",
                "rationale": "User-controlled input reaches subprocess.run with shell=True.",
                "verification": "adversarially_confirmed",
                "source": "semgrep",
                "occurrence_count": 3,
                "preconditions": {
                    "reachability": "direct",
                    "auth_required": False,
                    "blast_radius": "container_rce",
                },
            },
            {
                "id": "A-job-002",
                "check_id": "python.lang.security.audit.subprocess-shell-true",
                "cwe": "CWE-78",
                "title": "Subprocess shell=True injection",
                "file": "app/helper.py",
                "start_line": 12,
                "end_line": 12,
                "severity": "CRITICAL",
                "rationale": "Second callsite invoking shell=True.",
                "verification": "statically_confirmed",
                "source": "semgrep",
            },
            {
                "id": "A-job-003",
                "cwe": "CWE-939",
                "title": "Internal HA Supervisor URL",
                "file": "/app/ha_client.py",
                "start_line": 88,
                "end_line": 90,
                "severity": "MEDIUM",
                "rationale": "Calls http://supervisor/core/api inside HAOS network.",
                "verification": "dismissed_fp",
                "dismissal_reason": "Internal Supervisor API behind HA Ingress.",
                "source": "semgrep",
            },
        ],
    }


def test_sarif_schema_compliance_and_tool_driver_metadata():
    report = build_sarif_report(_sample_job(), include_dismissed=False, tool_version="1.2.0")
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    # Round-trip JSON serializability
    encoded = json.dumps(report)
    decoded = json.loads(encoded)
    assert decoded["$schema"] == SARIF_SCHEMA_URI
    assert decoded["version"] == SARIF_VERSION

    run = decoded["runs"][0]
    driver = run["tool"]["driver"]
    assert driver["name"] == TOOL_NAME
    assert driver["version"] == "1.2.0"
    assert driver["informationUri"].startswith("https://")

    # Rules are deduplicated: two findings share check_id, dismissed finding is excluded
    assert len(driver["rules"]) == 1
    rule = driver["rules"][0]
    assert rule["id"] == "python.lang.security.audit.subprocess-shell-true"
    assert rule["shortDescription"]["text"] == "Subprocess shell=True injection"
    assert rule["properties"]["cwe"] == "CWE-78"
    assert "security" in rule["properties"]["tags"]
    assert "CWE-78" in rule["properties"]["tags"]

    # Invocation metadata
    invocation = run["invocations"][0]
    assert invocation["executionSuccessful"] is True
    assert invocation["properties"]["job_id"] == "job-abc123"
    assert invocation["properties"]["snapshot_ids"] == {"/addons/demo": "sha256:deadbeef"}

    # Results reflect non-dismissed findings only
    results = run["results"]
    assert len(results) == 2
    assert results[0]["ruleId"] == "python.lang.security.audit.subprocess-shell-true"
    assert results[0]["ruleIndex"] == 0
    assert results[0]["level"] == "error"
    assert results[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "app/runner.py"
    assert results[0]["locations"][0]["physicalLocation"]["region"] == {"startLine": 42, "endLine": 45}
    assert results[0]["properties"]["occurrence_count"] == 3
    assert results[0]["properties"]["verification"] == "adversarially_confirmed"
    assert results[0]["properties"]["preconditions"]["blast_radius"] == "container_rce"
    assert "suppressions" not in results[0]

    # Second finding uses same deduplicated ruleIndex and omits preconditions when absent
    assert results[1]["ruleIndex"] == 0
    assert results[1]["properties"]["occurrence_count"] == 1
    assert "preconditions" not in results[1]["properties"]


def test_include_dismissed_true_emits_external_suppressions():
    report = build_sarif_report(_sample_job(), include_dismissed=True, tool_version="1.2.5")
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    run = report["runs"][0]
    assert run["tool"]["driver"]["version"] == "1.2.5"

    # Now includes both rules (check_id rule + CWE-939 fallback rule)
    rule_ids = [r["id"] for r in run["tool"]["driver"]["rules"]]
    assert rule_ids == ["python.lang.security.audit.subprocess-shell-true", "CWE-939"]

    results = run["results"]
    assert len(results) == 3

    dismissed = results[2]
    assert dismissed["ruleId"] == "CWE-939"
    assert dismissed["ruleIndex"] == 1
    assert dismissed["level"] == "warning"
    assert dismissed["properties"]["verification"] == "dismissed_fp"
    assert dismissed["suppressions"] == [
        {
            "kind": "external",
            "justification": "Internal Supervisor API behind HA Ingress.",
        }
    ]
    assert "suppressions" not in results[0]
    assert "suppressions" not in results[1]


def test_dismissed_without_reason_uses_default_justification():
    job = {
        "job_id": "job-fp-default",
        "status": "completed",
        "findings": [
            {
                "id": "F-1",
                "title": "FP Finding",
                "file": "src/a.py",
                "start_line": 5,
                "severity": "LOW",
                "verification": "dismissed_fp",
            }
        ],
    }
    report = build_sarif_report(job, include_dismissed=True)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    res = report["runs"][0]["results"][0]
    assert res["ruleId"] == "F-1"
    assert res["level"] == "note"
    assert res["suppressions"][0]["kind"] == "external"
    assert res["suppressions"][0]["justification"] == "Dismissed as false positive"


@pytest.mark.parametrize(
    "raw_file,expected_uri",
    [
        (None, "configuration"),
        ("", "configuration"),
        ("   ", "configuration"),
        ("system", "configuration"),
        ("/system", "configuration"),
        ("/", "configuration"),
        ("/etc/config.yaml", "etc/config.yaml"),
        ("///app/server.py", "app/server.py"),
        ("src/main.py", "src/main.py"),
    ],
)
def test_missing_or_leading_slash_file_fallback(raw_file, expected_uri):
    job = {
        "job_id": "job-uri",
        "findings": [
            {
                "id": "F-URI",
                "cwe": "CWE-250",
                "title": "Container runs as root",
                "file": raw_file,
                "start_line": 0,
                "end_line": -4,
                "severity": "MEDIUM",
            }
        ],
    }
    report = build_sarif_report(job)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    phys = report["runs"][0]["results"][0]["locations"][0]["physicalLocation"]
    assert phys["artifactLocation"]["uri"] == expected_uri
    assert phys["region"]["startLine"] == 1
    assert phys["region"]["endLine"] == 1


def test_line_number_bounds_and_occurrences_list_and_failed_invocation():
    job = {
        "job_id": "job-edge",
        "status": "failed",
        "snapshot_ids": {},
        "findings": [
            {
                "id": "F-LINES",
                "cwe": ["CWE-89: SQL Injection"],
                "title": "SQLi",
                "file": "/db/query.py",
                "start_line": 25,
                "end_line": 10,  # end_line < start_line must clamp to start_line
                "severity": "ERROR",
                "occurrences": [
                    {"file": "db/query.py", "start_line": 25, "end_line": 25},
                    {"file": "db/query.py", "start_line": 60, "end_line": 62},
                ],
            },
            {
                "id": "F-MISSING-LINES",
                "title": "Config warning",
                "file": None,
                "start_line": None,
                "end_line": None,
                "severity": "INFO",
            },
        ],
    }
    report = build_sarif_report(job)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    run = report["runs"][0]
    assert run["invocations"][0]["executionSuccessful"] is False

    res0 = run["results"][0]
    assert res0["ruleId"] == "CWE-89: SQL Injection"
    assert res0["properties"]["cwe"] == "CWE-89: SQL Injection"
    assert res0["properties"]["occurrence_count"] == 2
    assert res0["locations"][0]["physicalLocation"]["region"] == {"startLine": 25, "endLine": 25}

    res1 = run["results"][1]
    assert res1["ruleId"] == "F-MISSING-LINES"
    assert res1["level"] == "note"
    assert res1["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "configuration"
    assert res1["locations"][0]["physicalLocation"]["region"] == {"startLine": 1, "endLine": 1}


def test_empty_findings_produces_valid_sarif():
    report = build_sarif_report({"job_id": "job-empty", "status": "completed", "findings": []})
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    run = report["runs"][0]
    assert run["tool"]["driver"]["rules"] == []
    assert run["results"] == []
    assert run["invocations"][0]["executionSuccessful"] is True


@pytest.mark.parametrize(
    "status,expected_success",
    [
        ("completed", True),
        ("COMPLETED", True),
        (" completed ", True),
        ("waiting_confirmation", False),
        ("running", False),
        ("queued", False),
        ("failed", False),
        ("cancelled", False),
        ("interrupted", False),
        ("snapshot_drift", False),
        ("error", False),
        ("", False),
        (None, False),
    ],
)
def test_execution_successful_only_when_completed(status, expected_success):
    job = {
        "job_id": f"job-status-{status}",
        "status": status,
        "findings": [],
    }
    report = build_sarif_report(job)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)
    assert report["runs"][0]["invocations"][0]["executionSuccessful"] is expected_success


def test_single_target_absolute_path_relativization():
    job = {
        "job_id": "job-single-target",
        "status": "completed",
        "targets": [
            {"type": "local_path", "target": "/addons/demo/"},
            "/addons/demo",  # duplicate target should collapse to single distinct root
        ],
        "findings": [
            {
                "id": "TRIVY-1",
                "check_id": "CVE-2025-0001",
                "cwe": "CWE-1104",
                "title": "Vulnerable dependency",
                "file": "/addons/demo/requirements.txt",
                "start_line": 1,
                "end_line": 1,
                "severity": "HIGH",
                "source": "trivy",
            },
            {
                "id": "SEMGREP-1",
                "check_id": "python.lang.security.audit.exec",
                "cwe": "CWE-95",
                "title": "Dynamic exec",
                "file": "/addons/demo/src/runner.py",
                "start_line": 10,
                "end_line": 12,
                "severity": "MEDIUM",
                "source": "semgrep",
            },
            {
                "id": "ROOT-1",
                "check_id": "mantis.root.config",
                "cwe": "CWE-16",
                "title": "Target root finding",
                "file": "/addons/demo",
                "start_line": 1,
                "end_line": 1,
                "severity": "LOW",
                "source": "deployment_surface_extractor",
            },
            {
                "id": "SIBLING-1",
                "check_id": "mantis.sibling.prefix",
                "cwe": "CWE-22",
                "title": "Sibling directory must not strip partial prefix",
                "file": "/addons/demo2/app.py",
                "start_line": 4,
                "end_line": 4,
                "severity": "LOW",
                "source": "semgrep",
            },
        ],
    }
    report = build_sarif_report(job)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    uris = [
        r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for r in report["runs"][0]["results"]
    ]
    assert uris == [
        "requirements.txt",
        "src/runner.py",
        "configuration",
        "addons/demo2/app.py",
    ]


def test_multiple_targets_disambiguate_relative_uris():
    job = {
        "job_id": "job-multi-target",
        "status": "completed",
        "targets": [
            {"type": "local_path", "target": "/addons/alpha"},
            "/addons/beta/",
        ],
        "findings": [
            {
                "id": "T-A",
                "check_id": "CVE-2025-1001",
                "title": "Alpha requirements vuln",
                "file": "/addons/alpha/requirements.txt",
                "start_line": 1,
                "severity": "HIGH",
                "source": "trivy",
            },
            {
                "id": "T-B",
                "check_id": "CVE-2025-1002",
                "title": "Beta requirements vuln",
                "file": "/addons/beta/requirements.txt",
                "start_line": 2,
                "severity": "HIGH",
                "source": "trivy",
            },
            {
                "id": "T-A-ROOT",
                "check_id": "mantis.root.config",
                "title": "Alpha root finding",
                "file": "/addons/alpha/",
                "start_line": 1,
                "severity": "INFO",
            },
            {
                "id": "T-B-REL",
                "check_id": "python.semgrep.rel",
                "title": "Beta relative finding with target_root",
                "file": "src/main.py",
                "target_root": "/addons/beta",
                "start_line": 8,
                "severity": "MEDIUM",
            },
        ],
    }
    report = build_sarif_report(job)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)

    uris = [
        r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for r in report["runs"][0]["results"]
    ]
    assert uris == [
        "alpha/requirements.txt",
        "beta/requirements.txt",
        "alpha/configuration",
        "beta/src/main.py",
    ]


def test_nested_and_colliding_basename_target_roots():
    # Longest-first matching for nested targets
    nested_roots = ["/addons/demo", "/addons/demo/subpkg"]
    assert (
        _normalize_artifact_uri("/addons/demo/subpkg/mod.py", target_roots=nested_roots)
        == "subpkg/mod.py"
    )
    assert (
        _normalize_artifact_uri("/addons/demo/root.py", target_roots=nested_roots)
        == "demo/root.py"
    )

    # Disambiguation when distinct target roots share the same folder name
    colliding_roots = ["/repos/v1/service", "/repos/v2/service"]
    assert (
        _normalize_artifact_uri("/repos/v1/service/app.py", target_roots=colliding_roots)
        == "v1/service/app.py"
    )
    assert (
        _normalize_artifact_uri("/repos/v2/service/app.py", target_roots=colliding_roots)
        == "v2/service/app.py"
    )


@pytest.mark.parametrize(
    "raw_file,target_roots,expected_uri",
    [
        (
            "/addons/my app/my dir/config #1?v=2&pct=100%.yaml",
            ["/addons/my app"],
            "my%20dir/config%20%231%3Fv%3D2%26pct%3D100%25.yaml",
        ),
        (
            "src/[slug]/café_v1.2-beta~1.ts",
            None,
            "src/%5Bslug%5D/caf%C3%A9_v1.2-beta~1.ts",
        ),
        (
            "C:\\addons\\demo\\src\\space file.py",
            ["C:\\addons\\demo\\"],
            "src/space%20file.py",
        ),
    ],
)
def test_artifact_uri_percent_encoding(raw_file, target_roots, expected_uri):
    job = {
        "job_id": "job-uri-encode",
        "status": "completed",
        "targets": target_roots or [],
        "findings": [
            {
                "id": "F-ENC",
                "title": "Encoded path finding",
                "file": raw_file,
                "start_line": 1,
                "severity": "MEDIUM",
            }
        ],
    }
    report = build_sarif_report(job)
    jsonschema.validate(instance=report, schema=SARIF_210_SCHEMA)
    uri = report["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert uri == expected_uri
