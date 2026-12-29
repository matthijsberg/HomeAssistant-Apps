"""SARIF 2.1.0 serializer for Mantis Security Agent audit jobs."""

import posixpath
import re
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote

SARIF_SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
TOOL_NAME = "Mantis Security Agent"
TOOL_INFORMATION_URI = "https://github.com/matthijsberg/HomeAssistant-Apps"


def map_severity_to_sarif_level(severity: str) -> str:
    """Map Mantis/scanner severity strings to SARIF 2.1.0 result levels."""
    norm = str(severity or "").strip().upper()
    if norm in ("CRITICAL", "HIGH", "ERROR"):
        return "error"
    if norm in ("MEDIUM", "WARNING"):
        return "warning"
    return "note"


def _normalize_cwe(raw_cwe: Any, fallback: str = "CWE-Unknown") -> str:
    if isinstance(raw_cwe, (list, tuple)):
        for item in raw_cwe:
            text = str(item or "").strip()
            if text:
                return text
        return fallback
    text = str(raw_cwe or "").strip()
    return text if text else fallback


def _normalize_target_root(raw_root: Any) -> str:
    """Normalize a target entry (dict or string) to a POSIX path without trailing slash."""
    if raw_root is None:
        return ""
    if isinstance(raw_root, dict):
        raw_root = raw_root.get("target") or raw_root.get("path") or ""
    text = str(raw_root or "").strip().replace("\\", "/")
    if not text or text == "diff_inline":
        return ""
    collapsed = re.sub(r"/+", "/", text)
    norm = posixpath.normpath(collapsed).rstrip("/")
    if norm in ("", "/", "."):
        return ""
    return norm


def _extract_target_roots(targets: Any) -> List[str]:
    """Extract unique normalized POSIX target roots sorted longest-first."""
    if not targets:
        return []
    seen = set()
    roots: List[str] = []
    for entry in targets:
        norm = _normalize_target_root(entry)
        if norm and norm not in seen:
            seen.add(norm)
            roots.append(norm)
    roots.sort(key=lambda root: (-len(root), root))
    return roots


def _build_target_prefixes(normalized_roots: Sequence[str]) -> Dict[str, str]:
    """Build disambiguating relative prefixes when multiple distinct target roots exist."""
    if len(normalized_roots) <= 1:
        return {root: "" for root in normalized_roots}

    parts_by_root = {
        root: [part for part in root.split("/") if part]
        for root in normalized_roots
    }
    depth = {root: 1 for root in normalized_roots}

    while True:
        candidates = {
            root: "/".join(parts_by_root[root][-depth[root]:]) if parts_by_root[root] else "target"
            for root in normalized_roots
        }
        by_prefix: Dict[str, List[str]] = {}
        for root, prefix in candidates.items():
            by_prefix.setdefault(prefix, []).append(root)

        colliding = [roots for roots in by_prefix.values() if len(roots) > 1]
        if not colliding:
            return candidates

        progressed = False
        for roots in colliding:
            for root in roots:
                if depth[root] < len(parts_by_root[root]):
                    depth[root] += 1
                    progressed = True
        if not progressed:
            result: Dict[str, str] = {}
            for idx, root in enumerate(normalized_roots, start=1):
                prefix = candidates[root]
                if len(by_prefix[prefix]) > 1:
                    result[root] = f"{prefix}_{idx}"
                else:
                    result[root] = prefix
            return result


def _normalize_artifact_uri(
    file_path: Any,
    target_roots: Optional[Sequence[Any]] = None,
    finding_target_root: Any = None,
) -> str:
    if file_path is None:
        return "configuration"
    raw = str(file_path).strip().replace("\\", "/")
    if not raw:
        return "configuration"

    roots = _extract_target_roots(target_roots)
    f_root = _normalize_target_root(finding_target_root)
    if f_root and not roots:
        roots = [f_root]

    prefixes = _build_target_prefixes(roots)
    multi_target = len(roots) > 1

    collapsed = re.sub(r"/+", "/", raw)
    norm_path = posixpath.normpath(collapsed)

    candidate_roots: List[str] = []
    if f_root:
        candidate_roots.append(f_root)
    for root in roots:
        if root not in candidate_roots:
            candidate_roots.append(root)

    matched_root: Optional[str] = None
    rel_path: Optional[str] = None
    for root in candidate_roots:
        if norm_path == root:
            matched_root = root
            rel_path = ""
            break
        if norm_path.startswith(root + "/"):
            matched_root = root
            rel_path = norm_path[len(root) + 1:]
            break

    if matched_root is not None:
        prefix = prefixes.get(matched_root, "")
        if not prefix and multi_target:
            prefix = PurePosixPath(matched_root).name
        if not rel_path or rel_path == ".":
            uri = f"{prefix}/configuration" if prefix else "configuration"
        else:
            uri = f"{prefix}/{rel_path}" if prefix else rel_path
    else:
        is_abs = norm_path.startswith("/")
        uri = norm_path.lstrip("/")
        if not uri or uri == "." or uri.lower() == "system":
            uri = "configuration"
        elif not is_abs and multi_target and f_root:
            prefix = prefixes.get(f_root) or PurePosixPath(f_root).name
            if prefix and uri != prefix and not uri.startswith(prefix + "/"):
                uri = f"{prefix}/{uri}"

    return quote(uri, safe="/-._~")


def _safe_int(value: Any, default: int) -> int:
    if value is None or isinstance(value, bool) or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _resolve_rule_id(finding: Dict[str, Any]) -> str:
    check_id = str(finding.get("check_id") or "").strip()
    if check_id:
        return check_id
    cwe = _normalize_cwe(finding.get("cwe"), fallback="")
    if cwe:
        return cwe
    finding_id = str(finding.get("id") or "").strip()
    if finding_id:
        return finding_id
    return "MANTIS-FINDING"


def _build_message_text(finding: Dict[str, Any], rule_id: str) -> str:
    title = str(finding.get("title") or "").strip()
    rationale = str(
        finding.get("rationale")
        or finding.get("message")
        or finding.get("description")
        or ""
    ).strip()
    if title and rationale:
        if rationale == title or rationale.startswith(title):
            return rationale
        return f"{title}: {rationale}"
    return title or rationale or rule_id


def _build_rule_tags(cwe: str, source: Any) -> List[str]:
    tags: List[str] = ["security"]
    if cwe and cwe != "CWE-Unknown" and cwe not in tags:
        tags.append(cwe)
    src = str(source or "").strip()
    if src and src not in tags:
        tags.append(src)
    return tags


def _resolve_occurrence_count(finding: Dict[str, Any]) -> int:
    raw_count = finding.get("occurrence_count")
    if raw_count is not None:
        return max(1, _safe_int(raw_count, 1))
    occurrences = finding.get("occurrences")
    if isinstance(occurrences, list) and len(occurrences) > 0:
        return len(occurrences)
    return 1


def build_sarif_report(
    job: dict,
    include_dismissed: bool = False,
    tool_version: str = "1.2.0",
) -> dict:
    """Serialize a Mantis audit job dict into a SARIF 2.1.0 compliant report."""
    job_data = job or {}
    findings = job_data.get("findings") or []
    target_roots = _extract_target_roots(job_data.get("targets", []))

    rules_by_id: Dict[str, int] = {}
    rules: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []

    for finding in findings:
        if not isinstance(finding, dict):
            continue

        verification = str(finding.get("verification") or "statically_confirmed")
        is_dismissed = verification == "dismissed_fp"
        if is_dismissed and not include_dismissed:
            continue

        rule_id = _resolve_rule_id(finding)
        cwe = _normalize_cwe(finding.get("cwe"))

        if rule_id not in rules_by_id:
            rule_index = len(rules)
            rules_by_id[rule_id] = rule_index
            short_desc = str(finding.get("title") or rule_id).strip() or rule_id
            rules.append(
                {
                    "id": rule_id,
                    "shortDescription": {"text": short_desc},
                    "properties": {
                        "cwe": cwe,
                        "tags": _build_rule_tags(cwe, finding.get("source")),
                    },
                }
            )
        else:
            rule_index = rules_by_id[rule_id]

        uri = _normalize_artifact_uri(
            finding.get("file"),
            target_roots=target_roots,
            finding_target_root=finding.get("target_root"),
        )
        start_line = max(1, _safe_int(finding.get("start_line"), 1))
        end_line = max(start_line, _safe_int(finding.get("end_line"), start_line))

        result_properties: Dict[str, Any] = {
            "cwe": cwe,
            "severity": str(finding.get("severity") or "INFO").upper(),
            "verification": verification,
            "occurrence_count": _resolve_occurrence_count(finding),
        }
        if finding.get("preconditions"):
            result_properties["preconditions"] = finding["preconditions"]

        result: Dict[str, Any] = {
            "ruleId": rule_id,
            "ruleIndex": rule_index,
            "level": map_severity_to_sarif_level(finding.get("severity", "INFO")),
            "message": {"text": _build_message_text(finding, rule_id)},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": uri},
                        "region": {
                            "startLine": start_line,
                            "endLine": end_line,
                        },
                    }
                }
            ],
            "properties": result_properties,
        }

        if is_dismissed and include_dismissed:
            justification = (
                str(finding.get("dismissal_reason") or "").strip()
                or "Dismissed as false positive"
            )
            result["suppressions"] = [
                {
                    "kind": "external",
                    "justification": justification,
                }
            ]

        results.append(result)

    status = str(job_data.get("status") or "").strip().lower()
    execution_successful = status == "completed"

    return {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": str(tool_version),
                        "informationUri": TOOL_INFORMATION_URI,
                        "rules": rules,
                    }
                },
                "invocations": [
                    {
                        "executionSuccessful": execution_successful,
                        "properties": {
                            "job_id": job_data.get("job_id") or "",
                            "snapshot_ids": job_data.get("snapshot_ids") or {},
                        },
                    }
                ],
                "results": results,
            }
        ],
    }
