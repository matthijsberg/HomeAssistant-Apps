from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml

from harness.egress import redact_secrets
from harness.okf import _NoAnchorLoader, query_okf_concepts, record_okf_concept
from surface.extractor import build_deployment_manifest

_MAX_YAML_BYTES = 128 * 1024
_MAX_TXT_BYTES = 64 * 1024
_MAX_THREAT_MODEL_BYTES = 128 * 1024
_MAX_SURFACE_SUMMARY_CHARS = 12 * 1024
_SLUG_SANITIZE_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_CACHE_HEADER_RE = re.compile(
    r"^<!--\s*mantis-tm:\s*snapshot=(?P<snapshot>.*?)\s+ctx=(?P<ctx>[0-9a-fA-F]{12})\s*-->$"
)

DEFAULT_HAOS_FP_RULES: List[Dict[str, Any]] = [
    {
        "id": "ha-ingress-cwe939",
        "cwe": ["CWE-939"],
        "when_context_contains": ["home assistant", "haos", "ingress"],
        "disposition": "info",
        "reason": (
            "Internal Home Assistant Core / Supervisor API calls operate within an isolated "
            "HAOS container behind Home Assistant Ingress; custom URL scheme/file handler risks are restricted."
        ),
    }
]

_BOOTSTRAP_SYSTEM_PROMPT = (
    "You are Mantis Security Agent. Generate a concise, structured THREAT_MODEL.md in Markdown "
    "for the given target repository based strictly on the provided deployment surface and documentation. "
    "Include sections: ## Assets, ## Entry Points & Trust Boundaries, ## Auth & Ingress Assumptions, "
    "## Trusted Inputs, and ## Explicit Non-Issues. Be factual and concise; do not invent components."
)


def _as_str_list(value: Any) -> List[str]:
    """Normalize a string or list of values into a list of non-empty stripped strings."""
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if isinstance(value, (list, tuple, set)):
        out: List[str] = []
        for item in value:
            if item is None:
                continue
            s = str(item).strip()
            if s:
                out.append(s)
        return out
    s = str(value).strip()
    return [s] if s else []


def _is_safe_regular_file(path: Path, max_bytes: int) -> bool:
    """Return True if path exists, is not a symlink, is a regular file, and fits within max_bytes."""
    try:
        if path.is_symlink() or not path.exists() or not path.is_file():
            return False
        return path.stat().st_size <= max_bytes
    except OSError:
        return False


def _target_slug(target_dir: Path) -> str:
    """Build a deterministic, filesystem-safe slug combining target name and short SHA-256."""
    resolved = str(target_dir.resolve())
    raw_name = target_dir.name or "target"
    safe_name = _SLUG_SANITIZE_RE.sub("_", raw_name).strip("_.")[:40] or "target"
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    return f"{safe_name}_{digest}"


def _env_context_hash(env_context: str = "") -> str:
    """Compute a 12-char SHA-256 digest binding cached/bootstrapped threat models to env_context."""
    return hashlib.sha256((env_context or "").strip().encode("utf-8")).hexdigest()[:12]


def _sanitize_header_snapshot(snapshot_id: str) -> str:
    return (snapshot_id or "").strip().replace("\r", " ").replace("\n", " ").replace("-->", "")


def _format_cache_header(snapshot_id: str, env_ctx_hash: str) -> str:
    snap = _sanitize_header_snapshot(snapshot_id)
    return f"<!-- mantis-tm: snapshot={snap} ctx={env_ctx_hash} -->"


def _parse_cached_threat_model(
    raw_content: str,
    expected_snapshot_id: str,
    expected_ctx_hash: str,
) -> Optional[str]:
    """
    Validate the provenance header on a cached threat model file.
    Returns the markdown body (with header stripped) if fresh, or None if stale/untagged.
    """
    if not raw_content:
        return None
    lines = raw_content.splitlines()
    if not lines:
        return None
    match = _CACHE_HEADER_RE.match(lines[0].strip())
    if not match:
        return None

    header_snap = match.group("snapshot").strip()
    header_ctx = match.group("ctx").strip().lower()
    exp_snap = _sanitize_header_snapshot(expected_snapshot_id)

    if exp_snap and header_snap != exp_snap:
        return None
    if header_ctx != expected_ctx_hash.lower():
        return None

    body = "\n".join(lines[1:]).strip()
    return body or None


def _normalize_resource_path(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().replace("\\", "/")
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def _normalize_yaml_rule(entry: Dict[str, Any], index: int) -> Optional[Dict[str, Any]]:
    """Validate and normalize a single YAML FP rule dictionary."""
    rule_id = str(entry.get("id") or f"repo-rule-{index}").strip()
    disposition = str(entry.get("disposition") or "suppress").strip().lower()
    if disposition not in ("suppress", "info"):
        disposition = "suppress"
    reason = str(entry.get("reason") or f"Matched FP rule {rule_id}.").strip()

    rule: Dict[str, Any] = {
        "id": rule_id,
        "disposition": disposition,
        "reason": reason,
    }

    has_criterion = False
    for key in ("cwe", "check_id", "path_glob", "when_context_contains"):
        val = entry.get(key)
        if val is not None and _as_str_list(val):
            rule[key] = val
            has_criterion = True

    if not has_criterion:
        return None
    return rule


def load_fp_rules(target_dir: Path) -> List[Dict[str, Any]]:
    """
    Load built-in HAOS default FP rules plus optional repository-local
    `.mantis-fp-rules.yaml`/`.yml` and `.mantis-fp-rules.txt` rules.
    Fails safely on malformed YAML or unreadable files.
    """
    target_path = Path(target_dir)
    rules: List[Dict[str, Any]] = [dict(r) for r in DEFAULT_HAOS_FP_RULES]

    for filename in (".mantis-fp-rules.yaml", ".mantis-fp-rules.yml"):
        yaml_path = target_path / filename
        if not _is_safe_regular_file(yaml_path, _MAX_YAML_BYTES):
            continue
        try:
            raw = yaml_path.read_text(encoding="utf-8", errors="replace")
            parsed = yaml.load(raw, Loader=_NoAnchorLoader)
            if isinstance(parsed, dict) and isinstance(parsed.get("rules"), list):
                for idx, entry in enumerate(parsed["rules"], start=1):
                    if not isinstance(entry, dict):
                        continue
                    normalized = _normalize_yaml_rule(entry, idx)
                    if normalized is not None:
                        rules.append(normalized)
        except Exception:
            # Fail safely on malformed YAML or prohibited aliases/anchors
            pass
        break

    txt_path = target_path / ".mantis-fp-rules.txt"
    if _is_safe_regular_file(txt_path, _MAX_TXT_BYTES):
        try:
            lines = txt_path.read_text(encoding="utf-8", errors="replace").splitlines()
            txt_idx = 0
            for raw_line in lines:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                txt_idx += 1
                rules.append(
                    {
                        "id": f"txt-rule-{txt_idx}",
                        "check_id": line,
                        "text_match": True,
                        "disposition": "suppress",
                        "reason": f"Suppressed by .mantis-fp-rules.txt: {line}",
                    }
                )
        except Exception:
            pass

    return rules


def _lead_cwes(lead: Dict[str, Any]) -> List[str]:
    """Extract normalized CWE strings from lead top-level and metadata fields."""
    cwes: List[str] = []
    cwes.extend(_as_str_list(lead.get("cwe")))
    metadata = lead.get("metadata")
    if isinstance(metadata, dict):
        cwes.extend(_as_str_list(metadata.get("cwe")))
    return [c.lower() for c in cwes]


def _cwe_matches(rule_cwes: List[str], lead_cwes: List[str]) -> bool:
    if not lead_cwes:
        return False
    for rc in rule_cwes:
        rc_low = rc.lower()
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(rc_low)}(?![0-9])")
        for lc in lead_cwes:
            if lc == rc_low or pattern.search(lc):
                return True
    return False


def _check_id_matches(rule_patterns: List[str], lead: Dict[str, Any], text_match: bool = False) -> bool:
    candidates: List[str] = []
    for field in ("check_id", "title"):
        val = lead.get(field)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip().lower())
    if text_match:
        for field in ("message", "description", "rationale"):
            val = lead.get(field)
            if isinstance(val, str) and val.strip():
                candidates.append(val.strip().lower())

    if not candidates:
        return False

    for pat in rule_patterns:
        pat_low = pat.lower()
        for cand in candidates:
            if fnmatch.fnmatchcase(cand, pat_low):
                return True
            if text_match and pat_low in cand:
                return True
    return False


def _candidate_lead_paths(lead: Dict[str, Any], target_dir: Optional[Path]) -> List[str]:
    raw_file = lead.get("file") or lead.get("path")
    if not raw_file or not isinstance(raw_file, str):
        return []

    raw_str = raw_file.strip()
    if not raw_str:
        return []

    candidates: List[str] = []
    normalized_raw = raw_str.replace("\\", "/")
    if normalized_raw.startswith("./"):
        normalized_raw = normalized_raw[2:]

    if target_dir is not None:
        try:
            target_resolved = Path(target_dir).resolve()
            file_path = Path(raw_str)
            if file_path.is_absolute():
                rel = file_path.resolve().relative_to(target_resolved).as_posix()
                candidates.append(rel)
            else:
                rel = (target_resolved / file_path).resolve().relative_to(target_resolved).as_posix()
                candidates.append(rel)
        except Exception:
            pass

    if normalized_raw not in candidates:
        candidates.append(normalized_raw)
    return candidates


def _glob_matches_path(candidate: str, pattern: str) -> bool:
    pat = pattern.replace("\\", "/")
    if pat.startswith("./"):
        pat = pat[2:]
    if fnmatch.fnmatchcase(candidate, pat):
        return True
    if pat.startswith("**/") and fnmatch.fnmatchcase(candidate, pat[3:]):
        return True
    if "/**/" in pat and fnmatch.fnmatchcase(candidate, pat.replace("/**/", "/")):
        return True
    return False


def _path_glob_matches(rule_globs: List[str], lead: Dict[str, Any], target_dir: Optional[Path]) -> bool:
    candidates = _candidate_lead_paths(lead, target_dir)
    if not candidates:
        return False
    for pat in rule_globs:
        for cand in candidates:
            if _glob_matches_path(cand, pat):
                return True
    return False


def _rule_matches_lead(
    rule: Dict[str, Any],
    lead: Dict[str, Any],
    env_context_lower: str,
    target_dir: Optional[Path],
) -> bool:
    rule_cwes = _as_str_list(rule.get("cwe"))
    rule_check_ids = _as_str_list(rule.get("check_id"))
    rule_globs = _as_str_list(rule.get("path_glob"))
    rule_ctx = _as_str_list(rule.get("when_context_contains"))

    if not (rule_cwes or rule_check_ids or rule_globs or rule_ctx):
        return False

    if rule_cwes and not _cwe_matches(rule_cwes, _lead_cwes(lead)):
        return False

    if rule_check_ids and not _check_id_matches(
        rule_check_ids,
        lead,
        text_match=bool(rule.get("text_match", False)),
    ):
        return False

    if rule_globs and not _path_glob_matches(rule_globs, lead, target_dir):
        return False

    if rule_ctx:
        if not env_context_lower:
            return False
        if not any(term.lower() in env_context_lower for term in rule_ctx):
            return False

    return True


def apply_fp_rules(
    leads: List[Dict[str, Any]],
    fp_rules: List[Dict[str, Any]],
    env_context: str = "",
    target_dir: Optional[Path] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Apply deterministic false-positive rules to scanner leads.

    Returns (active_leads, suppressed_leads).
    - disposition == "suppress": moves lead to suppressed_leads with verification="dismissed_fp",
      dismissal_reason, suppressed_by_rule, and severity="INFO".
    - disposition == "info": keeps lead in active_leads with severity="INFO", preserves
      original_severity, and appends `[FP Rule - rule_id]: reason` to rationale.
    """
    env_context_lower = (env_context or "").lower()
    active_leads: List[Dict[str, Any]] = []
    suppressed_leads: List[Dict[str, Any]] = []

    for lead in leads:
        updated = dict(lead)
        matched_rules = [
            rule
            for rule in fp_rules
            if isinstance(rule, dict) and _rule_matches_lead(rule, updated, env_context_lower, target_dir)
        ]

        if not matched_rules:
            active_leads.append(updated)
            continue

        suppress_rule = next(
            (r for r in matched_rules if str(r.get("disposition", "")).lower() == "suppress"),
            None,
        )
        if suppress_rule is not None:
            rule_id = str(suppress_rule.get("id") or "fp-rule")
            reason = str(suppress_rule.get("reason") or "Suppressed by FP rule.")
            updated.setdefault("original_severity", updated.get("severity", "WARNING"))
            updated["verification"] = "dismissed_fp"
            updated["dismissal_reason"] = reason
            updated["suppressed_by_rule"] = rule_id
            updated["severity"] = "INFO"
            suppressed_leads.append(updated)
            continue

        for info_rule in matched_rules:
            if str(info_rule.get("disposition", "")).lower() != "info":
                continue
            rule_id = str(info_rule.get("id") or "fp-rule")
            reason = str(info_rule.get("reason") or "Downgraded by FP rule.")
            updated.setdefault("original_severity", updated.get("severity", "WARNING"))
            updated["severity"] = "INFO"
            annotation = f"[FP Rule - {rule_id}]: {reason}"
            existing_rationale = (
                updated.get("rationale")
                or updated.get("message")
                or updated.get("description")
                or ""
            )
            if existing_rationale:
                if annotation not in existing_rationale:
                    updated["rationale"] = f"{existing_rationale}\n{annotation}"
            else:
                updated["rationale"] = annotation

        active_leads.append(updated)

    return active_leads, suppressed_leads


def _is_llm_runnable(llm_cfg: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(llm_cfg, dict):
        return False
    return llm_cfg.get("provider") == "ollama" or bool(llm_cfg.get("api_key"))


def _query_target_okf_threat_model(
    knowledge_db: Path,
    target_dir: Path,
    snapshot_id: str = "",
    env_context_hash: str = "",
    logical_resource: Optional[str] = None,
    target_slug: Optional[str] = None,
) -> Optional[str]:
    if not knowledge_db.exists():
        return None

    resolved_str = str(target_dir.resolve())
    allowed_resources: set[str] = {_normalize_resource_path(resolved_str)}
    if logical_resource:
        norm_logical = _normalize_resource_path(logical_resource)
        if norm_logical:
            allowed_resources.add(norm_logical)
        try:
            logical_path = Path(logical_resource)
            if logical_path.is_absolute():
                allowed_resources.add(_normalize_resource_path(str(logical_path.resolve())))
        except OSError:
            pass

    if target_slug:
        slug = target_slug
    elif logical_resource:
        slug = _target_slug(Path(logical_resource))
    else:
        slug = _target_slug(target_dir)

    exp_snap = (snapshot_id or "").strip()
    exp_ctx = (env_context_hash or _env_context_hash("")).strip().lower()

    matched: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    for concept_type in ("Threat Boundary", "Architecture Summary"):
        try:
            rows = query_okf_concepts(knowledge_db, concept_type=concept_type)
        except Exception:
            rows = []

        for row in rows:
            row_res = _normalize_resource_path(row.get("resource"))
            frontmatter = row.get("frontmatter")
            if not isinstance(frontmatter, dict):
                frontmatter = {}
            row_slug = str(frontmatter.get("target_slug") or "").strip()

            resource_matches = bool(row_res and row_res in allowed_resources)
            slug_matches = bool(slug and row_slug and row_slug == slug)
            if not (resource_matches or slug_matches):
                continue

            tier = str(row.get("trust_tier") or "unverified").strip().lower()
            if tier == "unverified":
                row_snap = str(frontmatter.get("snapshot_id") or "").strip()
                row_ctx = str(frontmatter.get("env_context_hash") or "").strip().lower()
                if exp_snap and row_snap != exp_snap:
                    continue
                if row_ctx != exp_ctx:
                    continue

            cid = str(row.get("concept_id") or "")
            if cid and cid in seen_ids:
                continue
            if cid:
                seen_ids.add(cid)
            matched.append(row)

    if not matched:
        return None

    if logical_resource:
        label = Path(logical_resource).name or logical_resource
    else:
        label = target_dir.name or resolved_str
    sections = [f"# Threat Model (OKF): {label}"]
    for concept in matched:
        title = concept.get("title") or concept.get("concept_id") or "Concept"
        ctype = concept.get("type") or "Threat Boundary"
        tier = concept.get("trust_tier") or "unverified"
        body = str(concept.get("body_markdown") or "").strip()
        sections.append(f"## {title} ({ctype}, trust_tier={tier})\n\n{body}")

    return "\n\n".join(sections).strip()


def _assemble_surface_context(
    target_dir: Path,
    manifest: Dict[str, Any],
    env_context: str = "",
    target_label: Optional[str] = None,
) -> str:
    label = target_label or target_dir.name or str(target_dir)
    parts: List[str] = [
        f"Target: {label}",
    ]
    if env_context:
        parts.append(f"Environment Context: {env_context}")

    parts.append("## Deployment Manifest\n```json\n" + json.dumps(manifest, indent=2, default=str) + "\n```")

    for doc_name in ("README.md", "ARCHITECTURE.md"):
        doc_path = target_dir / doc_name
        if _is_safe_regular_file(doc_path, _MAX_THREAT_MODEL_BYTES):
            try:
                doc_text = doc_path.read_text(encoding="utf-8", errors="replace").strip()
                if doc_text:
                    parts.append(f"## {doc_name}\n{doc_text}")
            except OSError:
                continue

    combined = "\n\n".join(parts)
    clean_text, _ = redact_secrets(combined)
    if len(clean_text) > _MAX_SURFACE_SUMMARY_CHARS:
        clean_text = clean_text[: _MAX_SURFACE_SUMMARY_CHARS - 24] + "\n...[truncated at 12KB]"
    return clean_text


def _synthesize_deterministic_markdown(
    target_dir: Path,
    manifest: Dict[str, Any],
    env_context: str = "",
    target_label: Optional[str] = None,
) -> str:
    resolved_label = target_label or target_dir.name or str(target_dir)
    lines: List[str] = [
        f"# Threat Model (Deterministic Surface): {resolved_label}",
        "",
        "Generated deterministically from deployment surface extraction (no repo `THREAT_MODEL.md` or LLM bootstrap).",
    ]
    if env_context:
        lines.extend(["", f"**Environment Context:** {env_context}"])

    addon_cfg = manifest.get("addon_config")
    lines.extend(["", "## Entry Points & Runtime Boundaries"])
    if isinstance(addon_cfg, dict):
        lines.append(f"- **Ingress Enabled:** `{addon_cfg.get('ingress', False)}` (port: `{addon_cfg.get('ingress_port')}`)")
        lines.append(f"- **Host Network:** `{addon_cfg.get('host_network', False)}`")
        lines.append(f"- **Ports:** `{addon_cfg.get('ports', {})}`")
        lines.append(f"- **Privileged / Full Access:** privileged=`{addon_cfg.get('privileged', [])}`, full_access=`{addon_cfg.get('full_access', False)}`")
        lines.append(f"- **HA APIs:** hassio_api=`{addon_cfg.get('hassio_api', False)}` (role=`{addon_cfg.get('hassio_role', 'default')}`), homeassistant_api=`{addon_cfg.get('homeassistant_api', False)}`")
        lines.append(f"- **AppArmor:** `{addon_cfg.get('apparmor', True)}`")
        lines.append(f"- **Volume Maps:** `{addon_cfg.get('map', [])}`")
    else:
        lines.append("- No Home Assistant add-on `config.yaml` detected.")

    dockerfile = manifest.get("dockerfile")
    if isinstance(dockerfile, dict):
        lines.extend(
            [
                "",
                "## Container Surface (Dockerfile)",
                f"- **Base Image:** `{dockerfile.get('base_image')}`",
                f"- **User:** `{dockerfile.get('user', 'root')}`",
                f"- **Exposed Ports:** `{dockerfile.get('exposed_ports', [])}`",
            ]
        )

    code_surface = manifest.get("code_surface") or {}
    routes = code_surface.get("routes") or []
    subprocs = code_surface.get("subprocess_calls") or []
    raw_sql = code_surface.get("raw_sql_calls") or []
    lines.extend(
        [
            "",
            "## Code Surface Summary",
            f"- **HTTP Routes Detected:** {len(routes)}",
            f"- **Subprocess / Eval Calls Detected:** {len(subprocs)}",
            f"- **Raw SQL Interpolation Calls Detected:** {len(raw_sql)}",
        ]
    )
    for route in routes[:15]:
        lines.append(f"  - `{route.get('method', 'GET')} {route.get('path', '/')}` ({route.get('file', '')})")

    risks = manifest.get("cross_artifact_risks") or []
    lines.extend(["", "## Cross-Artifact Surface Risks"])
    if risks:
        for risk in risks:
            lines.append(
                f"- **[{risk.get('severity', 'MEDIUM')}] {risk.get('type', 'risk')} ({risk.get('cwe', 'CWE-Unknown')}):** "
                f"{risk.get('message', '')}"
            )
    else:
        lines.append("- None detected deterministically.")

    return "\n".join(lines).strip() + "\n"


def load_or_bootstrap_threat_model(
    target_dir: Path,
    knowledge_db: Path,
    cache_dir: Path,
    env_context: str = "",
    llm_cfg: Optional[Dict[str, Any]] = None,
    llm_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    snapshot_id: str = "",
    logical_target_dir: Path | None = None,
) -> Dict[str, Any]:
    """
    Resolve a target's threat model and FP rules using the precedence:
      1. Repo-local `THREAT_MODEL.md` (non-symlink, <= 128 KB) -> source="repo_local"
      2. Cached file `cache_dir / "threat_models" / (slug + ".md")` bound to
         `(target_slug, snapshot_id, env_context_hash)` -> source="cache"
      3. OKF `Threat Boundary` / `Architecture Summary` concepts in `knowledge_db` -> source="okf"
      4. LLM bootstrap from deployment surface + README/ARCHITECTURE -> source="bootstrapped"
      5. Deterministic minimal markdown from `build_deployment_manifest` -> source="deterministic_surface"

    When `logical_target_dir` is provided, repo files are read from `target_dir` (e.g. an immutable
    frozen snapshot workspace) while cache/OKF identity is keyed on `logical_target_dir`.
    """
    target_path = Path(target_dir)
    identity_path = Path(logical_target_dir) if logical_target_dir is not None else target_path
    db_path = Path(knowledge_db)
    cache_root = Path(cache_dir)

    fp_rules = load_fp_rules(target_path)
    slug = _target_slug(identity_path)
    env_ctx_hash = _env_context_hash(env_context)
    logical_resource = str(identity_path.resolve()) if logical_target_dir is not None else None
    target_label = identity_path.name or str(identity_path)

    # 1. Repo-local THREAT_MODEL.md
    repo_tm_path = target_path / "THREAT_MODEL.md"
    if _is_safe_regular_file(repo_tm_path, _MAX_THREAT_MODEL_BYTES):
        try:
            raw_md = repo_tm_path.read_text(encoding="utf-8", errors="replace").strip()
            if raw_md:
                clean_md, _ = redact_secrets(raw_md)
                return {
                    "source": "repo_local",
                    "markdown": clean_md,
                    "fp_rules": fp_rules,
                    "tokens_in": 0,
                    "tokens_out": 0,
                }
        except OSError:
            pass

    # 2. Cached threat model file (validated against snapshot_id and env_context_hash)
    cache_file = cache_root / "threat_models" / f"{slug}.md"
    if _is_safe_regular_file(cache_file, _MAX_THREAT_MODEL_BYTES):
        try:
            raw_cache = cache_file.read_text(encoding="utf-8", errors="replace")
            cached_body = _parse_cached_threat_model(raw_cache, snapshot_id, env_ctx_hash)
            if cached_body:
                clean_md, _ = redact_secrets(cached_body)
                return {
                    "source": "cache",
                    "markdown": clean_md,
                    "fp_rules": fp_rules,
                    "tokens_in": 0,
                    "tokens_out": 0,
                }
        except OSError:
            pass

    # 3. OKF concepts in knowledge_db
    okf_md = _query_target_okf_threat_model(
        db_path,
        target_path,
        snapshot_id=snapshot_id,
        env_context_hash=env_ctx_hash,
        logical_resource=logical_resource,
        target_slug=slug,
    )
    if okf_md:
        clean_md, _ = redact_secrets(okf_md)
        return {
            "source": "okf",
            "markdown": clean_md,
            "fp_rules": fp_rules,
            "tokens_in": 0,
            "tokens_out": 0,
        }

    manifest = build_deployment_manifest(target_path)
    accrued_tokens_in = 0
    accrued_tokens_out = 0

    # 4. Optional LLM bootstrap
    if llm_fn is not None and _is_llm_runnable(llm_cfg):
        surface_prompt = _assemble_surface_context(
            target_path,
            manifest,
            env_context=env_context,
            target_label=target_label,
        )
        try:
            llm_resp = llm_fn(surface_prompt, _BOOTSTRAP_SYSTEM_PROMPT, llm_cfg)
            if isinstance(llm_resp, dict):
                raw_text = str(llm_resp.get("text") or "").strip()
                accrued_tokens_in = int(llm_resp.get("tokens_in", 0) or 0)
                accrued_tokens_out = int(llm_resp.get("tokens_out", 0) or 0)
            else:
                raw_text = str(llm_resp or "").strip()

            if raw_text:
                clean_md, _ = redact_secrets(raw_text)
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                header = _format_cache_header(snapshot_id, env_ctx_hash)
                cache_file.write_text(f"{header}\n{clean_md.rstrip()}\n", encoding="utf-8")

                db_path.parent.mkdir(parents=True, exist_ok=True)
                record_okf_concept(
                    db_path,
                    {
                        "concept_id": f"threat_model_{slug}",
                        "type": "Threat Boundary",
                        "title": f"Threat Model: {identity_path.name or slug}",
                        "resource": str(identity_path.resolve()),
                        "trust_tier": "unverified",
                        "tags": ["threat-model", "bootstrapped"],
                        "frontmatter": {
                            "snapshot_id": snapshot_id,
                            "env_context_hash": env_ctx_hash,
                            "source": "bootstrapped",
                            "target_slug": slug,
                        },
                        "body_markdown": clean_md,
                    },
                )
                return {
                    "source": "bootstrapped",
                    "markdown": clean_md,
                    "fp_rules": fp_rules,
                    "tokens_in": accrued_tokens_in,
                    "tokens_out": accrued_tokens_out,
                }
        except Exception:
            # Fail open to deterministic surface fallback while preserving billed tokens
            pass

    # 5. Deterministic surface fallback
    det_md = _synthesize_deterministic_markdown(
        target_path,
        manifest,
        env_context=env_context,
        target_label=target_label,
    )
    clean_md, _ = redact_secrets(det_md)
    return {
        "source": "deterministic_surface",
        "markdown": clean_md,
        "fp_rules": fp_rules,
        "tokens_in": accrued_tokens_in,
        "tokens_out": accrued_tokens_out,
    }
