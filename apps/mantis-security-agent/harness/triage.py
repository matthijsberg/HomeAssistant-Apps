"""Deterministic lead deduplication, root-cause clustering, and batched adversarial triage."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from harness.egress import redact_secrets

SEVERITY_RANK: Dict[str, int] = {
    "CRITICAL": 5,
    "ERROR": 5,
    "HIGH": 4,
    "MEDIUM": 3,
    "WARNING": 3,
    "LOW": 2,
    "INFO": 1,
}

VALID_CALIBRATED_SEVERITIES = frozenset({"CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"})

MAX_SLICE_CHARS = 6000
MAX_THREAT_MODEL_CHARS = 4000
MAX_OCCURRENCES_IN_PROMPT = 5

_CWE_RE = re.compile(r"CWE-(\d+)", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

TRIAGE_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": ["results"],
    "additionalProperties": False,
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "cluster_id",
                    "verdict",
                    "dismissal_reason",
                    "preconditions",
                    "calibrated_severity",
                    "root_cause_summary",
                ],
                "additionalProperties": False,
                "properties": {
                    "cluster_id": {"type": "string"},
                    "verdict": {
                        "type": "string",
                        "enum": ["confirmed", "dismissed_fp", "uncertain"],
                    },
                    "dismissal_reason": {"type": "string"},
                    "preconditions": {
                        "type": "object",
                        "required": [
                            "reachability",
                            "attacker_control",
                            "preconditions_count",
                            "auth_required",
                            "read_vs_write",
                            "blast_radius",
                        ],
                        "properties": {
                            "reachability": {"type": "string"},
                            "attacker_control": {"type": "string"},
                            "preconditions_count": {"type": "integer", "minimum": 0},
                            "auth_required": {"type": "boolean"},
                            "read_vs_write": {"type": "string"},
                            "blast_radius": {"type": "string"},
                        },
                    },
                    "calibrated_severity": {
                        "type": "string",
                        "enum": ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"],
                    },
                    "root_cause_summary": {"type": "string"},
                },
            },
        }
    },
}


def normalize_cwe(val: Any) -> str:
    """Normalize diverse CWE representations (str, list, int, verbose Semgrep strings) to 'CWE-<num>'."""
    if val is None:
        return "CWE-Unknown"

    if isinstance(val, (list, tuple)):
        first_non_empty: Optional[str] = None
        for item in val:
            normalized = normalize_cwe(item)
            if _CWE_RE.fullmatch(normalized):
                return normalized
            if first_non_empty is None and normalized != "CWE-Unknown":
                first_non_empty = normalized
        return first_non_empty or "CWE-Unknown"

    if isinstance(val, int) and not isinstance(val, bool):
        return f"CWE-{val}" if val > 0 else "CWE-Unknown"

    text = str(val).strip()
    if not text:
        return "CWE-Unknown"

    match = _CWE_RE.search(text)
    if match:
        return f"CWE-{int(match.group(1))}"

    if text.isdigit():
        num = int(text)
        return f"CWE-{num}" if num > 0 else "CWE-Unknown"

    return text


def _severity_rank(severity: Any) -> int:
    return SEVERITY_RANK.get(str(severity or "").strip().upper(), 0)


def _to_int_line(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _extract_cwe(lead: Dict[str, Any]) -> str:
    raw = lead.get("cwe")
    if not raw:
        meta = lead.get("metadata")
        if isinstance(meta, dict):
            raw = meta.get("cwe")
    return normalize_cwe(raw)


def _extract_title(lead: Dict[str, Any]) -> str:
    for key in ("title", "message", "description"):
        val = lead.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _extract_check_id(lead: Dict[str, Any]) -> str:
    val = lead.get("check_id")
    if val is not None and str(val).strip():
        return str(val).strip()
    return ""


def _representative_sort_key(lead: Dict[str, Any]) -> tuple:
    return (
        -_severity_rank(lead.get("severity")),
        str(lead.get("file") or ""),
        _to_int_line(lead.get("start_line")),
        _to_int_line(lead.get("end_line")),
        _extract_check_id(lead),
        _extract_title(lead),
    )


def deduplicate_leads(leads: list[dict], line_window: int = 10) -> list[dict]:
    """
    Two-pass deterministic lead deduplication & root-cause clustering.

    Pass 1 (same-file proximity):
      Collapse leads sharing (file, normalized_cwe, check_id_or_title) when
      abs(line_a - line_b) <= line_window, keeping the highest-severity representative.

    Pass 2 (cross-file root-cause clustering):
      Group surviving leads sharing the exact same non-empty check_id, or else
      (source, normalized_cwe, title), into one root-cause cluster with deterministic
      cluster_id (CL-001, ...), occurrence_count, and occurrences list.
    """
    if not leads:
        return []

    window = max(0, int(line_window))

    # Pass 1: Same-file proximity collapse
    p1_buckets: Dict[tuple, List[tuple[int, Dict[str, Any]]]] = {}
    for orig_idx, raw_lead in enumerate(leads):
        lead = dict(raw_lead)
        file_path = str(lead.get("file") or "").strip()
        norm_cwe = _extract_cwe(lead)
        check_id = _extract_check_id(lead)
        title = _extract_title(lead)
        check_id_or_title = check_id or title

        lead["cwe"] = norm_cwe
        lead["severity"] = str(lead.get("severity") or "WARNING").strip().upper()
        p1_key = (file_path, norm_cwe, check_id_or_title)
        p1_buckets.setdefault(p1_key, []).append((orig_idx, lead))

    pass1_survivors: List[Dict[str, Any]] = []
    for p1_key in sorted(p1_buckets.keys()):
        entries = p1_buckets[p1_key]
        entries.sort(
            key=lambda pair: (
                _to_int_line(pair[1].get("start_line")),
                -_severity_rank(pair[1].get("severity")),
                _to_int_line(pair[1].get("end_line")),
                pair[0],
            )
        )

        proximity_groups: List[List[Dict[str, Any]]] = []
        last_line: Optional[int] = None
        for _, item in entries:
            cur_line = _to_int_line(item.get("start_line"))
            if not proximity_groups or last_line is None or abs(cur_line - last_line) > window:
                proximity_groups.append([item])
            else:
                proximity_groups[-1].append(item)
            last_line = cur_line

        for group in proximity_groups:
            rep = min(group, key=_representative_sort_key)
            pass1_survivors.append(dict(rep))

    # Pass 2: Cross-file root-cause clustering
    p2_groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for item in pass1_survivors:
        check_id = _extract_check_id(item)
        if check_id:
            p2_key: tuple = ("check_id", check_id)
        else:
            source = str(item.get("source") or "").strip()
            norm_cwe = _extract_cwe(item)
            title = _extract_title(item)
            p2_key = ("fallback", source, norm_cwe, title)
        p2_groups.setdefault(p2_key, []).append(item)

    clusters: List[Dict[str, Any]] = []
    for members in p2_groups.values():
        rep = dict(min(members, key=_representative_sort_key))
        rep_sev = str(rep.get("severity") or "WARNING").strip().upper()
        rep["severity"] = rep_sev
        rep.setdefault("original_severity", rep_sev)
        rep.setdefault("verification", "statically_confirmed")

        occurrences = [
            {
                "file": str(m.get("file") or ""),
                "start_line": m.get("start_line"),
                "end_line": m.get("end_line") if m.get("end_line") is not None else m.get("start_line"),
                "message": str(m.get("message") or m.get("title") or m.get("description") or ""),
            }
            for m in members
        ]
        occurrences.sort(
            key=lambda o: (
                o["file"],
                _to_int_line(o["start_line"]),
                _to_int_line(o["end_line"]),
                o["message"],
            )
        )

        rep["occurrence_count"] = len(occurrences)
        rep["occurrences"] = occurrences
        clusters.append(rep)

    # Deterministic ordering: highest severity first, then file/line
    clusters.sort(key=_representative_sort_key)
    for idx, cluster in enumerate(clusters, start=1):
        cluster["cluster_id"] = f"CL-{idx:03d}"

    return clusters


def _build_system_instruction() -> str:
    schema_json = json.dumps(TRIAGE_RESPONSE_SCHEMA, indent=2)
    return (
        "You are an adversarial security skeptic performing rigorous vulnerability triage.\n"
        "DEFAULT ASSUMPTION: Assume every finding cluster is a FALSE POSITIVE unless the provided "
        "code slice, threat model, and environment context prove a concrete, reachable exploit path.\n\n"
        "For EACH cluster in the batch, explicitly verify:\n"
        "1. Reachability: Is the sink reachable from an untrusted entrypoint, or is it dead code, "
        "unreachable, or confined to test/fixture-only paths (e.g. tests/, fixtures/, mocks)?\n"
        "2. Sanitization & Input Control: Is the input constant, statically bounded, parameterized, "
        "or strictly validated/sanitized upstream before reaching the sink?\n"
        "3. Auth & Trust Boundaries: Does Home Assistant Ingress gating, container network isolation, "
        "authentication middleware, or an explicit trust boundary in the Threat Model mitigate or "
        "eliminate the risk?\n"
        "4. Preconditions & Impact: Assess reachability, attacker_control, preconditions_count, "
        "auth_required, read_vs_write, and blast_radius to assign a calibrated_severity.\n\n"
        "Verdict rules:\n"
        "- 'confirmed': Concrete reachable vulnerability; set calibrated_severity based on real "
        "preconditions and blast radius.\n"
        "- 'dismissed_fp': False positive, test/fixture-only, sanitized, constant input, or explicitly "
        "mitigated by Ingress/auth/threat-model boundary; explain concretely in dismissal_reason.\n"
        "- 'uncertain': Context slice is insufficient to confirm or refute.\n\n"
        "Respond ONLY with a single valid JSON object (no surrounding prose) conforming strictly "
        "to this JSON Schema:\n"
        f"{schema_json}"
    )


def _extract_capped_slice(
    slicer_fn: Optional[Callable],
    target_dir: Path,
    file_path: str,
    start_line: Any,
    max_chars: int = MAX_SLICE_CHARS,
) -> str:
    if slicer_fn is None or not file_path or start_line is None:
        return ""
    try:
        raw = slicer_fn(target_dir, file_path, start_line)
    except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        return ""

    if isinstance(raw, dict):
        text = str(
            raw.get("slice_text")
            or raw.get("slice")
            or raw.get("code")
            or raw.get("text")
            or raw.get("content")
            or ""
        )
    else:
        text = str(raw or "")

    if not text:
        return ""

    clean_slice, _ = redact_secrets(text)
    if len(clean_slice) > max_chars:
        clean_slice = clean_slice[:max_chars] + "\n... [TRUNCATED]"

    return clean_slice


def _build_batch_prompt(
    batch: List[Dict[str, Any]],
    target_dir: Path,
    slicer_fn: Optional[Callable],
    clean_threat_model: str,
    clean_env_context: str,
) -> str:
    parts: List[str] = []
    if clean_env_context:
        parts.append(f"## Environment Context\n{clean_env_context}\n")
    if clean_threat_model:
        parts.append(f"## Threat Model\n{clean_threat_model}\n")

    parts.append("## Finding Clusters to Verify\n")
    for cluster in batch:
        cid = cluster.get("cluster_id", "")
        cwe = cluster.get("cwe", "CWE-Unknown")
        sev = cluster.get("severity", "MEDIUM")
        check_id = _extract_check_id(cluster)
        source = cluster.get("source") or "scanner"
        title = _extract_title(cluster)
        rationale = str(cluster.get("rationale") or cluster.get("message") or title)
        file_path = str(cluster.get("file") or "")
        start_line = cluster.get("start_line")
        end_line = cluster.get("end_line")
        occ_count = cluster.get("occurrence_count", 1)

        block_lines = [
            f"### Cluster {cid}",
            f"- Severity: {sev}",
            f"- CWE: {cwe}",
            f"- Source: {source}" + (f" ({check_id})" if check_id else ""),
            f"- Location: {file_path}:{start_line}" + (f"-{end_line}" if end_line and end_line != start_line else ""),
            f"- Occurrences: {occ_count}",
            f"- Title: {title}",
            f"- Rationale: {rationale}",
        ]

        occurrences = cluster.get("occurrences")
        if isinstance(occurrences, list) and len(occurrences) > 1:
            sample = occurrences[:MAX_OCCURRENCES_IN_PROMPT]
            locs = ", ".join(f"{o.get('file', '')}:{o.get('start_line', '')}" for o in sample)
            if len(occurrences) > MAX_OCCURRENCES_IN_PROMPT:
                locs += f" (+{len(occurrences) - MAX_OCCURRENCES_IN_PROMPT} more)"
            block_lines.append(f"- Sample locations: {locs}")

        code_slice = _extract_capped_slice(slicer_fn, target_dir, file_path, start_line)
        if code_slice:
            block_lines.append(f"- 1-Hop Code Slice:\n```\n{code_slice}\n```")
        else:
            block_lines.append("- 1-Hop Code Slice: (unavailable)")

        parts.append("\n".join(block_lines) + "\n")

    parts.append(
        "Evaluate every cluster above independently as an adversarial skeptic and return ONLY the JSON object."
    )
    clean_prompt, _ = redact_secrets("\n".join(parts))
    return clean_prompt


def _parse_llm_json(raw_text: Any) -> Optional[Dict[str, Any]]:
    """Parse LLM JSON response, tolerating optional markdown code fences. Fail-open returns None."""
    if not isinstance(raw_text, str):
        return None
    stripped = raw_text.strip()
    if not stripped:
        return None

    candidates: List[str] = [stripped]

    fence_match = _CODE_FENCE_RE.search(stripped)
    if fence_match:
        candidates.insert(0, fence_match.group(1).strip())

    first_brace = stripped.find("{")
    last_brace = stripped.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(stripped[first_brace : last_brace + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
            return parsed
    return None


def verify_and_calibrate_clusters(
    clusters: list[dict],
    target_dir: Path,
    threat_model_md: str = "",
    env_context: str = "",
    llm_cfg: dict | None = None,
    llm_fn: Callable | None = None,
    slicer_fn: Callable | None = None,
    batch_size: int = 6,
    on_batch_done: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict:
    """
    Run batched adversarial verification and precondition-based severity calibration on clusters.

    Fail-open: if LLM config/callback is missing, raises an exception, or returns malformed JSON,
    affected clusters retain verification='statically_confirmed' and the campaign never crashes.
    Policy exceptions raised by `on_batch_done` and cancellation/interrupt signals propagate.
    """
    working: List[Dict[str, Any]] = []
    for idx, raw_cluster in enumerate(clusters or [], start=1):
        c = dict(raw_cluster)
        c.setdefault("verification", "statically_confirmed")
        sev = str(c.get("severity") or "MEDIUM").strip().upper()
        c["severity"] = sev
        c.setdefault("original_severity", sev)
        if not c.get("cluster_id"):
            c["cluster_id"] = f"CL-{idx:03d}"
        working.append(c)

    if (
        not working
        or llm_fn is None
        or not llm_cfg
        or (llm_cfg.get("provider") != "ollama" and not llm_cfg.get("api_key"))
    ):
        return {
            "clusters": working,
            "tokens_in": 0,
            "tokens_out": 0,
            "batches": 0,
        }

    active_slicer = slicer_fn
    if active_slicer is None:
        try:
            from harness.slicer import extract_code_slice as _default_extract_code_slice

            active_slicer = _default_extract_code_slice
        except ImportError:
            active_slicer = None

    target_path = Path(target_dir)
    step = max(1, int(batch_size or 6))

    tm_text = (threat_model_md or "").strip()
    clean_threat_model, _ = redact_secrets(tm_text) if tm_text else ("", 0)
    if len(clean_threat_model) > MAX_THREAT_MODEL_CHARS:
        clean_threat_model = clean_threat_model[:MAX_THREAT_MODEL_CHARS] + "\n... [TRUNCATED]"
    clean_env_context, _ = redact_secrets((env_context or "").strip()) if env_context else ("", 0)

    system_instruction = _build_system_instruction()

    total_tokens_in = 0
    total_tokens_out = 0
    total_batches = 0

    for offset in range(0, len(working), step):
        if should_stop is not None and should_stop():
            break

        batch = working[offset : offset + step]
        clean_prompt = _build_batch_prompt(
            batch=batch,
            target_dir=target_path,
            slicer_fn=active_slicer,
            clean_threat_model=clean_threat_model,
            clean_env_context=clean_env_context,
        )
        total_batches += 1

        try:
            resp = llm_fn(clean_prompt, system_instruction, llm_cfg, "triage", 90)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            raise
        except Exception:
            # Fail-open: keep batch clusters at statically_confirmed and proceed to next batch
            continue

        batch_in = 0
        batch_out = 0
        if isinstance(resp, dict):
            batch_in = int(resp.get("tokens_in", 0) or 0)
            batch_out = int(resp.get("tokens_out", 0) or 0)
            total_tokens_in += batch_in
            total_tokens_out += batch_out
            raw_text = resp.get("text", "")
        elif isinstance(resp, str):
            raw_text = resp
        else:
            raw_text = None

        if on_batch_done is not None:
            on_batch_done(batch_in, batch_out)

        if raw_text is None:
            continue

        parsed = _parse_llm_json(raw_text)
        if parsed is None:
            continue

        batch_by_id = {c["cluster_id"]: c for c in batch}
        for item in parsed["results"]:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("cluster_id") or "").strip()
            cluster = batch_by_id.get(cid)
            if cluster is None:
                continue

            verdict = str(item.get("verdict") or "").strip().lower()
            preconditions = item.get("preconditions")
            cal_sev_raw = str(item.get("calibrated_severity") or "").strip().upper()
            cal_sev = cal_sev_raw if cal_sev_raw in VALID_CALIBRATED_SEVERITIES else None
            root_cause_summary = str(item.get("root_cause_summary") or "").strip()
            dismissal_reason = str(item.get("dismissal_reason") or "").strip()

            cluster.setdefault("original_severity", cluster.get("severity", "MEDIUM"))

            if verdict == "confirmed":
                cluster["verification"] = "adversarially_confirmed"
                if cal_sev is not None:
                    cluster["severity"] = cal_sev
                if isinstance(preconditions, dict):
                    cluster["preconditions"] = preconditions
                if root_cause_summary:
                    cluster["rationale"] = root_cause_summary
            elif verdict == "dismissed_fp":
                cluster["verification"] = "dismissed_fp"
                cluster["dismissal_reason"] = dismissal_reason or "Dismissed as false positive by adversarial triage."
                cluster["severity"] = "INFO"
                if isinstance(preconditions, dict):
                    cluster["preconditions"] = preconditions
            elif verdict == "uncertain":
                cluster["verification"] = "statically_confirmed"
                if isinstance(preconditions, dict):
                    cluster["preconditions"] = preconditions
                if cal_sev is not None:
                    cluster["calibrated_severity"] = cal_sev

    return {
        "clusters": working,
        "tokens_in": total_tokens_in,
        "tokens_out": total_tokens_out,
        "batches": total_batches,
    }
