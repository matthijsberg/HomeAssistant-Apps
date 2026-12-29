import os
import re
import sys
import json
import stat
import time
import uuid
import errno
import asyncio
import secrets
import datetime
import shutil
import ipaddress
from urllib.parse import urlparse
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

from fastapi import FastAPI, Request, HTTPException, Depends, BackgroundTasks, Header
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from harness.snapshot import validate_target_path, compute_snapshot_id, is_path_denied, SKIP_HASH_DIRS
from harness.jobs import init_db, create_job, get_job, update_job_status, transition_job_status, list_jobs
from harness.egress import MODEL_COSTS_EUR, redact_secrets, create_egress_manifest, format_warning_text
from harness.budget import check_and_update_budget, BudgetExceededError
from harness.stages import run_deterministic_prepass, call_llm, synthesize_patch_check
from harness.slicer import extract_code_slice, extract_diff_slices
from harness.threat_model import load_or_bootstrap_threat_model, apply_fp_rules
from harness.triage import deduplicate_leads, verify_and_calibrate_clusters
from harness.sarif import build_sarif_report
from harness.uploads import unpack_upload
from harness.okf import (
    record_okf_concept,
    query_okf_concepts,
    export_okf_bundle,
    import_okf_bundle,
    query_security_guidance,
    init_okf_table,
)

# Base paths
ROOT_DIR = Path(__file__).parent.resolve()
DATA_DIR = Path(os.environ.get("MANTIS_DATA_DIR", "/data"))
OPTIONS_FILE = DATA_DIR / "options.json"
CACHE_DIR = DATA_DIR / "cache"
WORKSPACES_DIR = DATA_DIR / "workspaces"
JOBS_DB = DATA_DIR / "jobs.db"
KNOWLEDGE_DB = CACHE_DIR / "knowledge.db"

CACHE_DIR.mkdir(parents=True, exist_ok=True)
WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)

# Initialize SQLite databases
init_db(JOBS_DB)
init_okf_table(KNOWLEDGE_DB)

# Load configuration options
def load_options() -> Dict[str, Any]:
    if OPTIONS_FILE.exists():
        try:
            return json.loads(OPTIONS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "providers": {
            "gemini": {"api_key": os.environ.get("GEMINI_API_KEY", "")},
            "openrouter": {"api_key": os.environ.get("OPENROUTER_API_KEY", ""), "base_url": "https://openrouter.ai/api/v1"},
            "ollama": {"base_url": os.environ.get("OLLAMA_BASE_URL", "http://172.30.32.1:11434")},
        },
        "defaults": {
            "triage": {"provider": "gemini", "model": "gemini-2.5-flash"},
            "deep": {"provider": "gemini", "model": "gemini-2.5-pro"},
        },
        "budgets": {
            "max_tokens_per_job": 2_000_000,
            "max_cost_eur_per_job": 5.0,
            "max_cost_eur_per_day": 15.0,
        },
        "ha_external_url": "https://hass.b3rg.nl:8123",
        "confirm_wait_seconds": 60,
        "allow_list": ["/addons", "/homeassistant", "/addon_configs", "/share/projects"],
        "scanners": {
            "trivy_enabled": True,
            "trivy_offline": False,
            "patch_cap": 10,
        },
    }

APP_OPTIONS = load_options()
BEARER_TOKEN = os.environ.get("MANTIS_BEARER_TOKEN") or APP_OPTIONS.get("bearer_token")

app = FastAPI(title="Mantis Security Agent", version="1.2.0")

# Authentication dependency for MCP
def verify_bearer_token(authorization: Optional[str] = Header(None)):
    if not BEARER_TOKEN:
        return True  # If no token configured, permit internal calls
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid Authorization header format")
    if not secrets.compare_digest(parts[1], BEARER_TOKEN):
        raise HTTPException(status_code=403, detail="Invalid Bearer Token")
    return True


# --- Ingress Web UI & Approval Endpoints ---

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    index_file = ROOT_DIR / "ui" / "index.html"
    if index_file.exists():
        return HTMLResponse(content=index_file.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>Mantis Security Agent</h1><p>UI loading error</p>")

@app.get("/api/jobs")
async def api_list_jobs():
    return JSONResponse(list_jobs(limit=50, db_path=JOBS_DB))

@app.get("/api/jobs/{job_id}")
async def api_get_job(job_id: str):
    job = get_job(job_id, db_path=JOBS_DB)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return JSONResponse(job)

@app.get("/api/jobs/{job_id}/sarif")
async def api_get_job_sarif(job_id: str, include_dismissed: bool = False):
    job = get_job(job_id, db_path=JOBS_DB)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    sarif_doc = build_sarif_report(job, include_dismissed=include_dismissed, tool_version="1.2.0")
    return JSONResponse(content=sarif_doc, media_type="application/sarif+json")

MAX_FROZEN_SCAN_BYTES = 10 * 1024 * 1024  # 10 MB for Trivy/Gitleaks lockfiles; slicer.py keeps 512 KB LLM cap


class SnapshotDriftError(Exception):
    """Raised when a target changes after approval or during snapshot freeze."""


def _is_ephemeral_upload_path(t_path: str) -> bool:
    """Return True if t_path points inside an ephemeral upload_* workspace directory."""
    if not t_path:
        return False
    ws_roots: List[Path] = []
    for base in (WORKSPACES_DIR, DATA_DIR / "workspaces", Path("/data/workspaces")):
        try:
            r = base.resolve()
            if r not in ws_roots:
                ws_roots.append(r)
        except Exception:
            continue
    try:
        tp = Path(t_path).resolve()
    except Exception:
        return False
    for ws_root in ws_roots:
        if ws_root in tp.parents:
            rel_parts = tp.relative_to(ws_root).parts
            if rel_parts and rel_parts[0].startswith("upload_"):
                return True
    return False


def cleanup_job_workspaces(job: Dict[str, Any]) -> None:
    """Remove ephemeral upload_* and snap_<job_id>_* directories for a job."""
    if not job:
        return
    ws_roots: List[Path] = []
    for base in (WORKSPACES_DIR, DATA_DIR / "workspaces", Path("/data/workspaces")):
        try:
            r = base.resolve()
            if r not in ws_roots:
                ws_roots.append(r)
        except Exception:
            continue

    for t in job.get("targets", []):
        t_path = str(t.get("target", "")) if isinstance(t, dict) else str(t)
        if not t_path:
            continue
        try:
            tp = Path(t_path).resolve()
        except Exception:
            continue
        for ws_root in ws_roots:
            if ws_root in tp.parents:
                rel_parts = tp.relative_to(ws_root).parts
                if rel_parts and rel_parts[0].startswith("upload_"):
                    shutil.rmtree(ws_root / rel_parts[0], ignore_errors=True)
                    break

    job_id = str(job.get("job_id") or "").strip()
    if job_id:
        for ws_root in ws_roots:
            if ws_root.exists():
                for snap_dir in ws_root.glob(f"snap_{job_id}_*"):
                    if snap_dir.is_dir() and not snap_dir.is_symlink():
                        shutil.rmtree(snap_dir, ignore_errors=True)


def _copy_regular_file_safe(src_file: Path, dst_file: Path, max_bytes: int = MAX_FROZEN_SCAN_BYTES) -> str:
    """
    Copy a regular non-symlink file <= max_bytes into dst_file without following symlinks.
    Returns one of: 'copied', 'skipped_symlink', 'skipped_non_regular', 'skipped_oversized'.
    Raises RuntimeError on unexpected read/write I/O failures for eligible files.
    """
    try:
        lst = os.lstat(src_file)
    except OSError as exc:
        raise RuntimeError(f"Failed to stat source file '{src_file}' during snapshot freeze: {exc}") from exc
    if stat.S_ISLNK(lst.st_mode):
        return "skipped_symlink"
    if not stat.S_ISREG(lst.st_mode):
        return "skipped_non_regular"
    if lst.st_size > max_bytes:
        return "skipped_oversized"

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(src_file), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return "skipped_symlink"
        if exc.errno in (getattr(errno, "ENXIO", -1), getattr(errno, "EOPNOTSUPP", -1)):
            return "skipped_non_regular"
        raise RuntimeError(f"Failed to open source file '{src_file}' during snapshot freeze: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "skipped_non_regular"
        if st.st_size > max_bytes:
            return "skipped_oversized"
        with os.fdopen(fd, "rb") as src_f:
            fd = -1
            data = src_f.read(max_bytes + 1)
            if len(data) > max_bytes:
                return "skipped_oversized"
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        dst_file.write_bytes(data)
        return "copied"
    except OSError as exc:
        raise RuntimeError(f"Failed to freeze file '{src_file}' -> '{dst_file}': {exc}") from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _freeze_target_snapshot(src_path: Path, dest_dir: Path, expected_snap: str) -> Tuple[Path, Dict[str, Any]]:
    """
    Create an immutable frozen snapshot copy of src_path inside dest_dir with bookend TOCTOU verification.
    Skips symlinks, SKIP_HASH_DIRS directories, denied paths, and files > MAX_FROZEN_SCAN_BYTES.
    Raises SnapshotDriftError if snapshot_id does not match expected_snap before or after copying,
    and raises RuntimeError on unexpected I/O failures or denied/unfrozen single-file targets.
    Returns (frozen_path, freeze_meta) where freeze_meta = {"copied": int, "skipped_oversized": list[str]}.
    """
    src = Path(src_path).resolve()
    if not src.exists():
        raise SnapshotDriftError(f"Target path missing: {src}")

    if expected_snap:
        snap_before, _ = compute_snapshot_id(src)
        if not secrets.compare_digest(str(snap_before), str(expected_snap)):
            raise SnapshotDriftError(
                f"Snapshot drifted for {src}: expected {expected_snap}, got {snap_before}"
            )

    if dest_dir.exists():
        shutil.rmtree(dest_dir, ignore_errors=True)
    dest_dir.mkdir(parents=True, exist_ok=True)

    freeze_meta: Dict[str, Any] = {"copied": 0, "skipped_oversized": []}

    def _on_walk_error(err: OSError) -> None:
        err_path = getattr(err, "filename", None)
        if err_path:
            ep = Path(err_path)
            if ep.name in SKIP_HASH_DIRS or ep.is_symlink():
                return
            try:
                rel = ep.relative_to(src).as_posix()
            except ValueError:
                rel = ep.name
            if is_path_denied(rel, str(ep)) or is_path_denied(f"{rel}/_", str(ep / "_")):
                return
        raise RuntimeError(f"Failed to traverse target directory '{src}' during snapshot freeze: {err}") from err

    try:
        if src.is_file():
            dst_file = dest_dir / src.name
            if src.is_symlink() or is_path_denied(src.name, str(src)):
                raise RuntimeError(f"Single-file target '{src}' is denied or a symlink and cannot be frozen")
            copy_status = _copy_regular_file_safe(src, dst_file, max_bytes=MAX_FROZEN_SCAN_BYTES)
            if copy_status != "copied" or not dst_file.exists():
                raise RuntimeError(
                    f"Failed to freeze single-file target '{src}' (status={copy_status})"
                )
            freeze_meta["copied"] = 1
            result_path = dst_file
        else:
            for root, dirs, files in os.walk(src, followlinks=False, onerror=_on_walk_error):
                root_path = Path(root)
                dirs[:] = sorted(
                    d
                    for d in dirs
                    if d not in SKIP_HASH_DIRS and not (root_path / d).is_symlink()
                )
                for fname in sorted(files):
                    fp = root_path / fname
                    if fp.is_symlink():
                        continue
                    try:
                        rel_path = fp.relative_to(src)
                    except ValueError:
                        continue
                    rel_posix = rel_path.as_posix()
                    if is_path_denied(rel_posix, str(fp)):
                        continue
                    copy_status = _copy_regular_file_safe(
                        fp, dest_dir / rel_path, max_bytes=MAX_FROZEN_SCAN_BYTES
                    )
                    if copy_status == "copied":
                        freeze_meta["copied"] += 1
                    elif copy_status == "skipped_oversized":
                        freeze_meta["skipped_oversized"].append(rel_posix)
            result_path = dest_dir

        if expected_snap:
            snap_after, _ = compute_snapshot_id(src)
            if not secrets.compare_digest(str(snap_after), str(expected_snap)):
                raise SnapshotDriftError(
                    f"Snapshot drifted during freeze for {src}: expected {expected_snap}, got {snap_after}"
                )

        return result_path, freeze_meta
    except Exception:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise


def _normalize_lead_rel_path(lead_file: Any, scan_dir: Path, logical_dir: Path) -> Optional[str]:
    """Normalize a finding file path to a repo-relative POSIX path relative to scan_dir or logical_dir."""
    if not lead_file:
        return None
    raw = str(lead_file).strip()
    if not raw:
        return None
    scan_base = scan_dir.parent if scan_dir.is_file() else scan_dir
    logical_base = logical_dir.parent if logical_dir.is_file() else logical_dir
    lp = Path(raw)
    if lp.is_absolute():
        resolved = lp.resolve()
        for base in (scan_base, logical_base):
            try:
                return resolved.relative_to(base.resolve()).as_posix()
            except ValueError:
                continue
        return raw.replace("\\", "/")
    try:
        resolved = (scan_base / lp).resolve()
        return resolved.relative_to(scan_base.resolve()).as_posix()
    except ValueError:
        cleaned = raw.replace("\\", "/")
        if cleaned.startswith("./"):
            cleaned = cleaned[2:]
        return cleaned


def verify_ingress_request(request: Request):
    """Ensure approval/rejection comes from HA Ingress proxy (172.30.32.2) or localhost test client."""
    client_host = request.client.host if request.client else ""
    allowed_hosts = {"172.30.32.2", "127.0.0.1", "::1", "testclient"}
    if client_host not in allowed_hosts and not request.headers.get("X-Ingress-Path"):
        raise HTTPException(
            status_code=403,
            detail="Approval endpoints may only be invoked via the Home Assistant Ingress UI",
        )


def _verify_job_snapshots(job: Dict[str, Any]) -> Tuple[bool, str]:
    """Recompute snapshot_id for each non-ephemeral local_path target and compare against recorded snapshot_ids."""
    if not job:
        return False, "Missing job payload"
    expected_map = job.get("snapshot_ids") or {}

    for t in job.get("targets") or []:
        if isinstance(t, dict):
            t_type = t.get("type", "local_path")
            if t_type != "local_path":
                continue
            t_path = str(t.get("target") or "")
        else:
            t_path = str(t)

        if not t_path or t_path == "diff_inline":
            continue
        if _is_ephemeral_upload_path(t_path):
            continue

        p = Path(t_path).resolve()
        resolved_str = str(p)
        if not p.exists():
            return False, f"Target path missing: {resolved_str}"

        expected_snap = expected_map.get(t_path)
        if expected_snap is None:
            expected_snap = expected_map.get(resolved_str)
        if expected_snap is None:
            if expected_map:
                return False, f"Missing recorded snapshot_id for {resolved_str}"
            continue

        current_snap, _ = compute_snapshot_id(p)
        if not secrets.compare_digest(str(current_snap), str(expected_snap)):
            return False, f"Snapshot drifted for {resolved_str}: expected {expected_snap}, got {current_snap}"

    return True, ""


def _estimate_token_cost_eur(provider: str, in_tok: int, out_tok: int) -> float:
    """Estimate EUR cost for input/output tokens using MODEL_COSTS_EUR."""
    rates = MODEL_COSTS_EUR.get(str(provider or "").lower(), MODEL_COSTS_EUR["default"])
    return (max(0, int(in_tok)) / 1_000_000 * rates["input"]) + (max(0, int(out_tok)) / 1_000_000 * rates["output"])


@app.post("/api/approve/{job_id}")
async def api_approve_job(job_id: str, request: Request, background_tasks: BackgroundTasks):
    verify_ingress_request(request)
    job = get_job(job_id, db_path=JOBS_DB)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "waiting_confirmation":
        raise HTTPException(
            status_code=409,
            detail="Job already transitioned or cancelled",
        )

    # SEC-02: Verify job approval window has not expired (30 minutes)
    created_dt = datetime.datetime.fromisoformat(job["created_at"])
    if (datetime.datetime.now(datetime.timezone.utc) - created_dt).total_seconds() > 1800:
        if transition_job_status(
            job_id,
            expected_status="waiting_confirmation",
            new_status="cancelled",
            stage="approval_expired",
            db_path=JOBS_DB,
        ):
            cleanup_job_workspaces(job)
        raise HTTPException(status_code=410, detail="Approval window expired")

    # Optional JSON body with manifest_hash binding (empty body remains valid)
    provided_hash: Optional[str] = None
    raw_body = await request.body()
    if raw_body and raw_body.strip():
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Invalid JSON body")
        provided_hash = payload.get("manifest_hash")
        if provided_hash is None:
            provided_hash = payload.get("expected_manifest_hash")

    if provided_hash is not None:
        expected_hash = str(job.get("manifest_hash") or "")
        if not expected_hash or not secrets.compare_digest(str(provided_hash), expected_hash):
            raise HTTPException(status_code=409, detail="Manifest hash mismatch")

    if not transition_job_status(
        job_id,
        expected_status="waiting_confirmation",
        new_status="running",
        approved=True,
        stage="approved",
        db_path=JOBS_DB,
    ):
        raise HTTPException(status_code=409, detail="Job already transitioned or cancelled")

    # Trigger execution in background
    background_tasks.add_task(execute_campaign_job, job_id)
    return JSONResponse({"status": "approved", "job_id": job_id})

@app.post("/api/reject/{job_id}")
async def api_reject_job(job_id: str, request: Request):
    verify_ingress_request(request)
    job = get_job(job_id, db_path=JOBS_DB)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not transition_job_status(
        job_id,
        expected_status="waiting_confirmation",
        new_status="cancelled",
        stage="rejected_by_operator",
        db_path=JOBS_DB,
    ):
        raise HTTPException(status_code=409, detail="Job already transitioned or completed")
    cleanup_job_workspaces(job)
    return JSONResponse({"status": "rejected", "job_id": job_id})


def _resolve_provider_config(role_cfg: Optional[Dict[str, Any]], role_name: str = "triage") -> Dict[str, Any]:
    """Merge role model config with configured provider credentials/base_url in APP_OPTIONS or env."""
    defaults = APP_OPTIONS.get("defaults", {})
    base_cfg = dict(defaults.get(role_name) or defaults.get("triage") or {})
    if isinstance(role_cfg, dict):
        base_cfg.update({k: v for k, v in role_cfg.items() if v is not None})

    provider = str(base_cfg.get("provider") or "gemini")
    prov_opts = (APP_OPTIONS.get("providers") or {}).get(provider) or {}

    api_key = base_cfg.get("api_key") or (prov_opts.get("api_key") if isinstance(prov_opts, dict) else "")
    if not api_key:
        env_map = {
            "gemini": "GEMINI_API_KEY",
            "openrouter": "OPENROUTER_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "openai": "OPENAI_API_KEY",
        }
        env_var = env_map.get(provider)
        if env_var:
            api_key = os.environ.get(env_var, "")

    base_url = base_cfg.get("base_url") or (prov_opts.get("base_url") if isinstance(prov_opts, dict) else "")
    if not base_url:
        if provider == "openrouter":
            base_url = "https://openrouter.ai/api/v1"
        elif provider == "ollama":
            base_url = os.environ.get("OLLAMA_BASE_URL", "http://172.30.32.1:11434")

    return {
        "provider": provider,
        "model": str(base_cfg.get("model") or "gemini-2.5-flash"),
        "api_key": api_key or "",
        "base_url": base_url or "",
    }


def _is_local_ollama_config(triage_cfg: Dict[str, Any]) -> bool:
    """
    Return True only if triage_cfg targets Ollama AND its resolved base_url matches
    the operator-configured APP_OPTIONS ollama base_url OR resolves to a loopback/private IP
    (preventing caller-supplied remote ollama base_url from bypassing cloud egress gating).
    """
    if not isinstance(triage_cfg, dict) or triage_cfg.get("provider") != "ollama":
        return False

    raw_url = str(triage_cfg.get("base_url") or "").strip()
    if not raw_url:
        return False

    op_ollama = (APP_OPTIONS.get("providers") or {}).get("ollama") or {}
    op_base_url = str(op_ollama.get("base_url") or "").strip() if isinstance(op_ollama, dict) else ""
    if op_base_url and raw_url.rstrip("/").lower() == op_base_url.rstrip("/").lower():
        return True

    parsed = urlparse(raw_url)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost" or (host.startswith("local-") and "." not in host) or host.endswith(".local.hass.io"):
        return True

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_loopback or (ip.is_private and not ip.is_link_local and not ip.is_unspecified))


def _targets_match_auto_approve(validated_targets: List[str]) -> bool:
    """Return True only when every target resides inside an operator-configured auto_approve_scheduled_paths entry."""
    allowed_roots = APP_OPTIONS.get("auto_approve_scheduled_paths") or []
    if not allowed_roots or not validated_targets:
        return False
    resolved_roots = []
    for root in allowed_roots:
        try:
            resolved_roots.append(Path(root).resolve())
        except Exception:
            continue
    if not resolved_roots:
        return False
    for tgt in validated_targets:
        tp = Path(tgt).resolve()
        if not any(tp == r or r in tp.parents for r in resolved_roots):
            return False
    return True


def is_job_cancelled(job_id: str) -> bool:
    job = get_job(job_id, db_path=JOBS_DB)
    return bool(job and job.get("status") in ("cancelled", "interrupted"))


def _normalize_prepass_leads(
    prepass: Dict[str, Any],
    scan_dir: Path,
    logical_dir: Path,
) -> List[Dict[str, Any]]:
    """Normalize prepass cross-artifact risks and scanner leads with relative POSIX paths and target_root."""
    target_leads: List[Dict[str, Any]] = []
    for risk in prepass.get("manifest", {}).get("cross_artifact_risks", []):
        clean_title, _ = redact_secrets(str(risk.get("type", "Configuration Risk")))
        clean_msg, _ = redact_secrets(str(risk.get("message", "")))
        risk_file = _normalize_lead_rel_path(risk.get("file"), scan_dir, logical_dir)
        target_leads.append({
            "cwe": risk.get("cwe", "CWE-Unknown"),
            "check_id": risk.get("type", "Configuration Risk"),
            "title": clean_title,
            "file": risk_file,
            "target_root": str(logical_dir),
            "start_line": risk.get("start_line"),
            "end_line": risk.get("end_line"),
            "severity": str(risk.get("severity", "MEDIUM")).upper(),
            "rationale": clean_msg,
            "verification": "statically_confirmed",
            "source": "deployment_surface_extractor",
        })

    logical_base = logical_dir.parent if logical_dir.is_file() else logical_dir
    for lead in prepass.get("leads", []):
        lead_file = lead.get("file")
        rel_lead = _normalize_lead_rel_path(lead_file, scan_dir, logical_dir)
        if rel_lead:
            abs_check = (
                Path(rel_lead).resolve()
                if Path(rel_lead).is_absolute()
                else (logical_base / rel_lead).resolve()
            )
            if is_path_denied(rel_lead, str(abs_check)):
                continue

        meta = lead.get("metadata") if isinstance(lead.get("metadata"), dict) else {}
        raw_cwe = meta.get("cwe") or lead.get("cwe") or "CWE-Unknown"
        severity = str(lead.get("severity") or "WARNING").upper()
        raw_title = lead.get("title") or lead.get("message") or lead.get("description") or "Scanner Lead"
        raw_rationale = lead.get("rationale") or lead.get("message") or lead.get("description") or raw_title

        clean_title, _ = redact_secrets(str(raw_title))
        clean_rationale, _ = redact_secrets(str(raw_rationale))

        normalized_lead: Dict[str, Any] = {
            "cwe": raw_cwe,
            "title": clean_title,
            "file": rel_lead,
            "target_root": str(logical_dir),
            "start_line": lead.get("start_line"),
            "end_line": lead.get("end_line"),
            "severity": severity,
            "rationale": clean_rationale,
            "verification": "statically_confirmed",
            "source": lead.get("source"),
        }
        if lead.get("check_id"):
            normalized_lead["check_id"] = lead.get("check_id")
        target_leads.append(normalized_lead)

    return target_leads


def _build_campaign_summary_and_report(
    job_id: str,
    all_findings: List[Dict[str, Any]],
    active_findings: List[Dict[str, Any]],
    dismissed_findings: List[Dict[str, Any]],
    deep_cfg: Dict[str, Any],
    env_context: str,
    threat_model_sources: Dict[str, str],
    ai_assessment_md: str,
    skipped_oversized_files: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], str]:
    """Synthesize calibrated campaign summary dictionary and Markdown report."""
    oversized_list = list(skipped_oversized_files or [])
    summary = {
        "total_findings": len(all_findings),
        "adversarially_confirmed": len([f for f in all_findings if f.get("verification") == "adversarially_confirmed"]),
        "statically_confirmed": len([f for f in all_findings if f.get("verification") == "statically_confirmed"]),
        "dismissed_fp": len(dismissed_findings),
        "critical": len([f for f in active_findings if str(f.get("severity") or "").upper() in ("CRITICAL", "ERROR")]),
        "high": len([f for f in active_findings if str(f.get("severity") or "").upper() == "HIGH"]),
        "medium": len([f for f in active_findings if str(f.get("severity") or "").upper() in ("MEDIUM", "WARNING")]),
        "low": len([f for f in active_findings if str(f.get("severity") or "").upper() == "LOW"]),
        "info": len([f for f in active_findings if str(f.get("severity") or "").upper() == "INFO"]),
        "model": f"{deep_cfg.get('provider')}/{deep_cfg.get('model')}",
        "threat_model_sources": threat_model_sources,
        "coverage": {
            "skipped_oversized_count": len(oversized_list),
            "skipped_oversized_files": oversized_list,
        },
    }

    context_hdr = f"\n**Environment Context:** {env_context}\n" if env_context else ""
    report_md = (
        f"# Mantis Security Audit Report\n\n"
        f"**Job ID:** `{job_id}`  \n"
        f"**Status:** Completed  \n"
        f"**Model:** `{deep_cfg.get('provider')}/{deep_cfg.get('model')}`{context_hdr}\n"
        f"**Total Findings:** {len(all_findings)} "
        f"(Adversarially Confirmed: {summary['adversarially_confirmed']}, "
        f"Statically Confirmed: {summary['statically_confirmed']}, "
        f"Dismissed FP: {summary['dismissed_fp']})\n\n"
    )
    if threat_model_sources:
        tm_summary = ", ".join(f"`{k}`: {v}" for k, v in threat_model_sources.items())
        report_md += f"**Threat Model Sources:** {tm_summary}\n\n"
    if oversized_list:
        shown = oversized_list[:20]
        files_fmt = ", ".join(f"`{f}`" for f in shown)
        extra = f" (+{len(oversized_list) - len(shown)} more)" if len(oversized_list) > len(shown) else ""
        report_md += (
            f"**Coverage Notice (Skipped Oversized Files > {MAX_FROZEN_SCAN_BYTES // (1024 * 1024)} MB):** "
            f"{len(oversized_list)} file(s) skipped during snapshot freeze: {files_fmt}{extra}\n\n"
        )
    if ai_assessment_md:
        report_md += f"## AI Security Assessment ({deep_cfg.get('model')})\n\n{ai_assessment_md}\n\n"
    for f in active_findings:
        report_md += (
            f"### [{f.get('severity')}] {f.get('title')}\n"
            f"- **Verification:** `{f.get('verification', 'statically_confirmed')}`\n"
            f"- **CWE:** {f.get('cwe')}\n"
            f"- **Location:** `{f.get('file', 'system')}:{f.get('start_line', 0)}`\n"
            f"- **Details:** {f.get('rationale', '')}\n\n"
        )
    if dismissed_findings:
        report_md += f"## Dismissed False Positives ({len(dismissed_findings)})\n\n"
        for f in dismissed_findings:
            reason = f.get("dismissal_reason") or "Dismissed as false positive"
            report_md += (
                f"- **{f.get('title')}** (`{f.get('cwe')}` at `{f.get('file', 'system')}:{f.get('start_line', 0)}`): "
                f"{reason}\n"
            )
        report_md += "\n"

    return summary, report_md


# --- Background Worker for Audits ---

async def execute_campaign_job(job_id: str):
    """Execute Mantis campaign stages sequentially after operator approval."""
    job = get_job(job_id, db_path=JOBS_DB)
    if not job or job["status"] != "running":
        return

    if is_job_cancelled(job_id):
        return

    total_tokens_in = 0
    total_tokens_out = 0
    total_cost_eur = 0.0

    try:
        # TOCTOU Snapshot Drift Lock (covers both manual approval and auto_approve)
        snap_ok, drift_msg = await asyncio.to_thread(_verify_job_snapshots, job)
        if is_job_cancelled(job_id):
            return
        if not snap_ok:
            raise SnapshotDriftError(drift_msg)

        if not update_job_status(
            job_id,
            status="running",
            progress=10,
            stage="indexing",
            expected_status="running",
            db_path=JOBS_DB,
        ):
            return

        targets = job["targets"]
        env_context = job.get("egress_manifest", {}).get("context", "")
        snapshot_ids = job.get("snapshot_ids") or {}

        scanners_cfg = APP_OPTIONS.get("scanners") or {}
        trivy_enabled = bool(scanners_cfg.get("trivy_enabled", True))
        trivy_offline = bool(scanners_cfg.get("trivy_offline", False))
        patch_cap = max(0, int(scanners_cfg.get("patch_cap", 10)))

        models = job.get("egress_manifest", {}).get("models", {})
        triage_cfg = _resolve_provider_config(models.get("triage") or models.get("deep"), "triage")
        deep_cfg = _resolve_provider_config(models.get("deep") or models.get("triage"), "deep")

        def _can_invoke(cfg: Dict[str, Any]) -> bool:
            return cfg.get("provider") == "ollama" or bool(cfg.get("api_key"))

        # Freeze immutable snapshot copies for all non-upload targets before scanning/LLM stages
        prepared_targets: List[Tuple[Path, Path, str]] = []
        skipped_oversized_files: List[str] = []
        for tgt_idx, tgt in enumerate(targets):
            if is_job_cancelled(job_id):
                return
            target_path = str(tgt.get("target") or "") if isinstance(tgt, dict) else str(tgt)
            p = Path(target_path).resolve()
            snap_id = snapshot_ids.get(str(p)) or snapshot_ids.get(str(target_path)) or ""
            if _is_ephemeral_upload_path(str(p)):
                scan_dir = p
            else:
                snap_dest = WORKSPACES_DIR / f"snap_{job_id}_{tgt_idx}_{secrets.token_hex(4)}"
                scan_dir, freeze_meta = await asyncio.to_thread(_freeze_target_snapshot, p, snap_dest, snap_id)
                if is_job_cancelled(job_id):
                    return
                for rel_skipped in freeze_meta.get("skipped_oversized") or []:
                    entry = rel_skipped if len(targets) == 1 else f"{p.name}/{rel_skipped}"
                    skipped_oversized_files.append(entry)
            prepared_targets.append((p, scan_dir, snap_id))

        all_findings: List[Dict[str, Any]] = []
        finding_target_dirs: Dict[str, Path] = {}
        threat_model_sources: Dict[str, str] = {}
        ai_assessment_md = ""

        for p, scan_dir, snap_id in prepared_targets:
            if is_job_cancelled(job_id):
                return

            prepass = await asyncio.to_thread(
                run_deterministic_prepass,
                scan_dir,
                trivy_enabled=trivy_enabled,
                trivy_offline=trivy_offline,
            )
            if is_job_cancelled(job_id):
                return

            tm_res = await asyncio.to_thread(
                load_or_bootstrap_threat_model,
                scan_dir,
                KNOWLEDGE_DB,
                CACHE_DIR,
                env_context=env_context,
                llm_cfg=triage_cfg if _can_invoke(triage_cfg) else None,
                llm_fn=call_llm,
                snapshot_id=snap_id,
                logical_target_dir=p,
            )
            if is_job_cancelled(job_id):
                return
            threat_model_sources[str(p)] = tm_res.get("source", "deterministic_surface")

            tm_in = int(tm_res.get("tokens_in", 0) or 0)
            tm_out = int(tm_res.get("tokens_out", 0) or 0)
            if tm_in > 0 or tm_out > 0:
                total_tokens_in += tm_in
                total_tokens_out += tm_out
                total_cost_eur += _estimate_token_cost_eur(triage_cfg.get("provider", "default"), tm_in, tm_out)
                check_and_update_budget(
                    JOBS_DB,
                    job_id,
                    total_tokens_in,
                    total_tokens_out,
                    total_cost_eur,
                    APP_OPTIONS.get("budgets", {}),
                )

            target_leads = _normalize_prepass_leads(prepass, scan_dir, p)

            # Deterministic FP rules & root-cause deduplication
            active_leads, rule_suppressed = apply_fp_rules(
                target_leads,
                tm_res.get("fp_rules") or [],
                env_context=env_context,
                target_dir=scan_dir,
            )
            clusters = deduplicate_leads(active_leads)

            if is_job_cancelled(job_id):
                return

            if not update_job_status(
                job_id,
                status="running",
                progress=50,
                stage="adversarial_triage",
                expected_status="running",
                db_path=JOBS_DB,
            ):
                return

            triage_provider = triage_cfg.get("provider", "default")

            def _on_triage_batch_done(batch_in: int, batch_out: int) -> None:
                nonlocal total_tokens_in, total_tokens_out, total_cost_eur
                b_in = int(batch_in or 0)
                b_out = int(batch_out or 0)
                if b_in > 0 or b_out > 0:
                    total_tokens_in += b_in
                    total_tokens_out += b_out
                    total_cost_eur += _estimate_token_cost_eur(triage_provider, b_in, b_out)
                    check_and_update_budget(
                        JOBS_DB,
                        job_id,
                        total_tokens_in,
                        total_tokens_out,
                        total_cost_eur,
                        APP_OPTIONS.get("budgets", {}),
                    )

            triage_res = await asyncio.to_thread(
                verify_and_calibrate_clusters,
                clusters,
                scan_dir,
                threat_model_md=tm_res.get("markdown", ""),
                env_context=env_context,
                llm_cfg=triage_cfg if _can_invoke(triage_cfg) else None,
                llm_fn=call_llm,
                slicer_fn=extract_code_slice,
                on_batch_done=_on_triage_batch_done,
                should_stop=lambda: is_job_cancelled(job_id),
            )
            if is_job_cancelled(job_id):
                return

            verified_clusters = triage_res.get("clusters", clusters)
            for item in list(verified_clusters) + list(rule_suppressed):
                finding = dict(item)
                finding.setdefault("target_root", str(p))
                fid = f"A-{job_id[:6]}-{len(all_findings)+1:03d}"
                finding["id"] = fid
                all_findings.append(finding)
                finding_target_dirs[fid] = scan_dir

        # Stage: critic_and_patch (patch verified/non-dismissed CRITICAL/HIGH/ERROR up to patch_cap)
        if not update_job_status(
            job_id,
            status="running",
            progress=75,
            stage="critic_and_patch",
            expected_status="running",
            db_path=JOBS_DB,
        ):
            return
        if _can_invoke(triage_cfg) and patch_cap > 0:
            default_patch_base_dir = prepared_targets[0][1] if prepared_targets else Path(".")
            patched_count = 0
            for f in all_findings:
                if is_job_cancelled(job_id):
                    return
                if f.get("verification") == "dismissed_fp":
                    continue
                if str(f.get("severity") or "").upper() not in ("CRITICAL", "HIGH", "ERROR"):
                    continue
                if patched_count >= patch_cap:
                    break
                patched_count += 1

                target_p = finding_target_dirs.get(f["id"], default_patch_base_dir)
                slice_section = ""
                f_file = f.get("file")
                f_start = f.get("start_line")
                if f_file and f_start is not None:
                    try:
                        slice_res = await asyncio.to_thread(
                            extract_code_slice,
                            target_p,
                            str(f_file),
                            int(f_start),
                            int(f["end_line"]) if f.get("end_line") is not None else None,
                            6000,
                        )
                        if is_job_cancelled(job_id):
                            return
                        slice_text = (slice_res or {}).get("slice_text", "")
                        if slice_text:
                            slice_section = f"\nCode Context (1-hop AST slice):\n```\n{slice_text}\n```\n"
                    except Exception:
                        if is_job_cancelled(job_id):
                            return
                        slice_section = ""

                prompt = (
                    f"Context: {env_context}\n"
                    f"Vulnerability: {f.get('title')} ({f.get('cwe')}) at file {f.get('file')}:{f.get('start_line')}\n"
                    f"Severity: {f.get('severity')} (verification={f.get('verification')})\n"
                    f"Details: {f.get('rationale')}\n"
                    f"{slice_section}"
                    "Analyze this finding and suggest a minimal, safe unified diff patch if applicable."
                )
                clean_prompt, _ = redact_secrets(prompt)
                try:
                    llm_resp = await asyncio.to_thread(
                        call_llm,
                        clean_prompt,
                        "You are Mantis Security Agent. Suggest minimal, safe security fixes in unified diff format.",
                        triage_cfg,
                        "triage",
                    )
                    if is_job_cancelled(job_id):
                        return
                    in_tok = int(llm_resp.get("tokens_in", 0) or 0)
                    out_tok = int(llm_resp.get("tokens_out", 0) or 0)
                    total_tokens_in += in_tok
                    total_tokens_out += out_tok
                    total_cost_eur += _estimate_token_cost_eur(
                        triage_cfg.get("provider", "default"), in_tok, out_tok
                    )
                    check_and_update_budget(
                        JOBS_DB,
                        job_id,
                        total_tokens_in,
                        total_tokens_out,
                        total_cost_eur,
                        APP_OPTIONS.get("budgets", {}),
                    )
                    patch_content = llm_resp.get("text", "")
                    if "```diff" in patch_content:
                        raw_diff_body = patch_content.split("```diff")[1].split("```")[0].strip("\r\n")
                        if raw_diff_body:
                            diff_body = raw_diff_body + "\n"
                            f["suggested_patch"] = diff_body
                            patch_ok = await asyncio.to_thread(
                                synthesize_patch_check, target_p, str(f.get("file") or ""), diff_body
                            )
                            if is_job_cancelled(job_id):
                                return
                            f["patch_status"] = patch_ok
                except BudgetExceededError:
                    raise
                except Exception:
                    if is_job_cancelled(job_id):
                        return
                    pass

        # Stage: executive_assessment over non-dismissed findings
        if not update_job_status(
            job_id,
            status="running",
            progress=88,
            stage="executive_assessment",
            expected_status="running",
            db_path=JOBS_DB,
        ):
            return
        active_findings = [f for f in all_findings if f.get("verification") != "dismissed_fp"]
        dismissed_findings = [f for f in all_findings if f.get("verification") == "dismissed_fp"]

        if _can_invoke(deep_cfg) and not is_job_cancelled(job_id):
            top_items = "\n".join(
                f"- [{f.get('severity')} | {f.get('verification')}] {f.get('cwe')}: {f.get('title')} "
                f"({f.get('file', 'config')}:{f.get('start_line', 0)})"
                for f in active_findings[:40]
            ) or "- No active (non-dismissed) findings detected."
            assess_prompt, _ = redact_secrets(
                f"Environment context: {env_context or 'Home Assistant OS add-ons'}\n"
                f"Targets: {targets}\n"
                f"Threat model sources: {json.dumps(threat_model_sources)}\n"
                f"Active findings: {len(active_findings)} (Dismissed false positives: {len(dismissed_findings)})\n"
                f"Findings sample:\n{top_items}\n\n"
                "Provide a concise, actionable security assessment (max 15 bullet points): "
                "1) Real critical/high risks vs HAOS false positives, "
                "2) Top 3 concrete hardening actions ordered by impact."
            )
            try:
                deep_resp = await asyncio.to_thread(
                    call_llm,
                    assess_prompt,
                    "You are Mantis Security Agent performing an executive architecture & code security review.",
                    deep_cfg,
                    "deep",
                    240 if deep_cfg.get("provider") == "ollama" else 120,
                )
                if is_job_cancelled(job_id):
                    return
                in_tok = int(deep_resp.get("tokens_in", 0) or 0)
                out_tok = int(deep_resp.get("tokens_out", 0) or 0)
                total_tokens_in += in_tok
                total_tokens_out += out_tok
                total_cost_eur += _estimate_token_cost_eur(
                    deep_cfg.get("provider", "default"), in_tok, out_tok
                )
                check_and_update_budget(
                    JOBS_DB,
                    job_id,
                    total_tokens_in,
                    total_tokens_out,
                    total_cost_eur,
                    APP_OPTIONS.get("budgets", {}),
                )
                ai_assessment_md = (deep_resp.get("text") or "").strip()
            except BudgetExceededError:
                raise
            except Exception as e:
                if is_job_cancelled(job_id):
                    return
                ai_assessment_md = f"(AI assessment unavailable: {e})"

        # Synthesize Calibrated Summary & Markdown Report
        summary, report_md = _build_campaign_summary_and_report(
            job_id=job_id,
            all_findings=all_findings,
            active_findings=active_findings,
            dismissed_findings=dismissed_findings,
            deep_cfg=deep_cfg,
            env_context=env_context,
            threat_model_sources=threat_model_sources,
            ai_assessment_md=ai_assessment_md,
            skipped_oversized_files=skipped_oversized_files,
        )

        # Index non-dismissed findings into Open Knowledge Format (OKF v0.2)
        for idx, f in enumerate(active_findings):
            cwe_tag = f.get("cwe")
            if isinstance(cwe_tag, list):
                cwe_tag = cwe_tag[0] if cwe_tag else "CWE-Unknown"
            trust_tier = (
                "adversarially_confirmed"
                if f.get("verification") == "adversarially_confirmed"
                else "machine_confirmed"
            )
            record_okf_concept(
                KNOWLEDGE_DB,
                {
                    "concept_id": f"finding_{job_id}_{idx+1:03d}",
                    "type": "Vulnerability Pattern",
                    "title": f.get("title", "Finding"),
                    "resource": f.get("file", "") or "",
                    "trust_tier": trust_tier,
                    "tags": [str(cwe_tag)],
                    "frontmatter": {
                        "cwe": cwe_tag,
                        "severity": f.get("severity"),
                        "verification": f.get("verification", "statically_confirmed"),
                    },
                    "body_markdown": f.get("rationale") or f.get("title", ""),
                },
            )

        if is_job_cancelled(job_id):
            return

        update_job_status(
            job_id,
            status="completed",
            progress=100,
            stage="report",
            findings=all_findings,
            summary=summary,
            usage={"tokens_in": total_tokens_in, "tokens_out": total_tokens_out, "estimated_cost_eur": round(total_cost_eur, 4)},
            markdown_report=report_md,
            expected_status="running",
            db_path=JOBS_DB,
        )

    except SnapshotDriftError:
        update_job_status(
            job_id,
            status="failed",
            stage="snapshot_drift",
            error_message="Target snapshot drifted since approval; re-submit audit",
            expected_status="running",
            db_path=JOBS_DB,
        )
    except BudgetExceededError as be:
        update_job_status(
            job_id,
            status="interrupted",
            stage="budget_exceeded",
            error_message=str(be),
            usage={
                "tokens_in": total_tokens_in,
                "tokens_out": total_tokens_out,
                "estimated_cost_eur": round(total_cost_eur, 4),
            },
            expected_status="running",
            db_path=JOBS_DB,
        )
    except Exception as e:
        update_job_status(
            job_id,
            status="failed",
            error_message=str(e),
            expected_status="running",
            db_path=JOBS_DB,
        )
    finally:
        # LOGIC-03: Cleanup ephemeral upload and frozen snapshot workspaces
        cleanup_job_workspaces(job)


# --- Model Context Protocol (MCP) Endpoints ---

MCP_TOOLS = [
    {
        "name": "mantis_review_diff",
        "description": "Fast synchronous static code & configuration review of a git diff or patch. Detects CWE vulnerabilities and suggests unified diff fixes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "diff": {"type": "string", "description": "The unified git diff text (max 200 KB)"},
                "repo_path": {"type": "string", "description": "Optional local repo path to resolve surrounding context"},
                "context_paths": {"type": "array", "items": {"type": "string"}, "description": "Extra related file paths"},
                "context": {"type": "string", "description": "Environment, runtime architecture, and trust boundary context (e.g. 'Home Assistant add-on on HAOS, behind Ingress, internal network only')"},
                "deep": {"type": "boolean", "description": "Optional flag to request LLM triage review note even on clean diffs when an LLM provider is configured"},
                "llm": {"type": "object", "description": "Optional provider/model specification"}
            },
            "required": ["diff"]
        }
    },
    {
        "name": "mantis_start_audit",
        "description": "Start an asynchronous deep security audit campaign across local repos, add-ons, or HA configuration targets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "targets": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Array of target objects with type ('local_path' | 'upload'), target, and role"
                },
                "focus": {"type": "string", "description": "Optional plain-language audit objective"},
                "context": {"type": "string", "description": "Environment, runtime architecture, and trust boundary context (e.g. 'Home Assistant add-on on HAOS, behind Ingress, internal network only')"},
                "passes": {"type": "integer", "description": "Number of research passes (default 1)"},
                "include_git_history": {"type": "boolean", "description": "Whether to audit past git commit history"},
                "llm": {"type": "object", "description": "Optional provider/model override for triage and deep stages"},
                "auto_approve": {"type": "boolean", "description": "Auto-start only when all targets match operator-configured auto_approve_scheduled_paths"}
            },
            "required": ["targets"]
        }
    },
    {
        "name": "mantis_get_report",
        "description": "Retrieve audit progress, findings, and Markdown report for a given job ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "The job ID returned by mantis_start_audit or mantis_review_diff"}
            },
            "required": ["job_id"]
        }
    },
    {
        "name": "mantis_get_sarif",
        "description": "Retrieve a SARIF 2.1.0 security report for a given job ID, optionally including dismissed false positives as SARIF suppressions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "The job ID returned by mantis_start_audit or mantis_review_diff"},
                "include_dismissed": {"type": "boolean", "description": "Whether to include dismissed false positives with SARIF suppressions (default false)"}
            },
            "required": ["job_id"]
        }
    },
    {
        "name": "mantis_cancel_audit",
        "description": "Cancel an in-flight or waiting security audit job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "The job ID to cancel"}
            },
            "required": ["job_id"]
        }
    },
    {
        "name": "mantis_list_jobs",
        "description": "List recent Mantis security audit jobs with status and summary metrics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Filter by job status"},
                "limit": {"type": "integer", "description": "Max jobs to return (default 20)"}
            }
        }
    },
    {
        "name": "mantis_advise",
        "description": "Query Open Knowledge Format (OKF v0.2) security guidance, trust boundaries, and invariants for a target file before writing or refactoring code.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_file": {"type": "string", "description": "Target file or component path (e.g. 'Dockerfile' or 'api/context.py')"},
                "full": {"type": "boolean", "description": "Whether to emit unabridged OKF markdown bodies (default false)"}
            },
            "required": ["target_file"]
        }
    },
    {
        "name": "mantis_export_okf",
        "description": "Export all recorded security concepts to an Open Knowledge Format (OKF v0.2) directory bundle on disk.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_dir": {"type": "string", "description": "Destination directory path for OKF bundle"}
            }
        }
    },
    {
        "name": "mantis_import_okf",
        "description": "Import an Open Knowledge Format (OKF v0.2) directory bundle from disk into the security knowledge database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_dir": {"type": "string", "description": "Source directory path containing the OKF bundle"}
            },
            "required": ["bundle_dir"]
        }
    }
]


async def handle_tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """Execute tool calls conforming to the PRD specifications."""

    if name == "mantis_review_diff":
        t0 = time.monotonic()
        diff_text = args.get("diff", "")
        # LOGIC-04: Enforce max 200 KB diff size
        if len(diff_text.encode("utf-8")) > 200 * 1024:
            raise ValueError("Diff exceeds 200 KB limit")

        clean_diff, redactions = redact_secrets(diff_text)
        repo_path_str = args.get("repo_path")
        validated_repo: Optional[Path] = None
        diff_slices = ""
        if repo_path_str:
            validated_repo = validate_target_path(repo_path_str, APP_OPTIONS.get("allow_list"))
            diff_slices = await asyncio.to_thread(extract_diff_slices, validated_repo, clean_diff)

        # Parse added lines (+) to avoid false positives on context/deleted lines
        added_lines = [l.strip()[1:] for l in clean_diff.splitlines() if l.strip().startswith("+") and not l.strip().startswith("+++")]
        added_diff = "\n".join(added_lines)
        
        findings = []
        if ("subprocess" in added_diff and "shell=True" in added_diff) or "os.system(" in added_diff or "os.popen(" in added_diff:
            findings.append({
                "id": f"R-{secrets.token_hex(4)}-001",
                "cwe": "CWE-78",
                "severity": "CRITICAL",
                "title": "Command injection via shell execution in diff",
                "rationale": "Direct subprocess execution with shell=True, os.system, or os.popen allows arbitrary shell command execution if arguments are untrusted.",
                "verification": "statically_confirmed",
                "confidence": "high",
            })
        if "eval(" in added_diff or "exec(" in added_diff:
            findings.append({
                "id": f"R-{secrets.token_hex(4)}-002",
                "cwe": "CWE-95",
                "severity": "HIGH",
                "title": "Arbitrary code execution construct in diff",
                "rationale": "Use of eval() or exec() construct allows execution of arbitrary strings as Python bytecode.",
                "verification": "statically_confirmed",
                "confidence": "high",
            })
        if "yaml.load(" in added_diff and not any(k in added_diff for k in ("SafeLoader", "_NoAnchorLoader", "CSafeLoader")):
            findings.append({
                "id": f"R-{secrets.token_hex(4)}-003",
                "cwe": "CWE-502",
                "severity": "HIGH",
                "title": "Insecure YAML deserialization without SafeLoader",
                "rationale": "yaml.load() without an explicit SafeLoader allows arbitrary Python object instantiation and code execution.",
                "verification": "statically_confirmed",
                "confidence": "high",
            })
        if "verify=False" in added_diff or "verify = False" in added_diff or "CERT_NONE" in added_diff:
            findings.append({
                "id": f"R-{secrets.token_hex(4)}-004",
                "cwe": "CWE-295",
                "severity": "MEDIUM",
                "title": "TLS certificate verification disabled",
                "rationale": "Disabling TLS certificate verification allows man-in-the-middle attacks against network traffic.",
                "verification": "statically_confirmed",
                "confidence": "high",
            })
        if re.search(r'\.execute\s*\(\s*f["\']', added_diff):
            findings.append({
                "id": f"R-{secrets.token_hex(4)}-005",
                "cwe": "CWE-89",
                "severity": "HIGH",
                "title": "SQL string interpolation in query execution",
                "rationale": "Constructing SQL queries using f-strings allows SQL injection vulnerabilities.",
                "verification": "statically_confirmed",
                "confidence": "high",
            })
        added_lower = added_diff.lower()
        if "host_network: true" in added_lower or "full_access: true" in added_lower or "apparmor: false" in added_lower:
            findings.append({
                "id": f"R-{secrets.token_hex(4)}-006",
                "cwe": "CWE-250",
                "severity": "HIGH",
                "title": "Dangerous Home Assistant container privilege grant",
                "rationale": "Granting host_network, full_access, or disabling apparmor breaks container isolation in Home Assistant.",
                "verification": "statically_confirmed",
                "confidence": "high",
            })

        # Optional concise LLM review note when findings exist or deep=True AND triage provider is egress-authorized
        ai_review: Optional[str] = None
        egress_required = False
        llm_arg = args.get("llm")
        triage_role_cfg = llm_arg.get("triage") if isinstance(llm_arg, dict) and "triage" in llm_arg else llm_arg
        triage_cfg = _resolve_provider_config(
            triage_role_cfg if isinstance(triage_role_cfg, dict) else None, "triage"
        )
        can_invoke_triage = triage_cfg.get("provider") == "ollama" or bool(triage_cfg.get("api_key"))
        egress_authorized = (
            _is_local_ollama_config(triage_cfg)
            or (
                bool(repo_path_str)
                and validated_repo is not None
                and _targets_match_auto_approve([str(validated_repo)])
            )
        )
        if (findings or bool(args.get("deep"))) and can_invoke_triage:
            if not egress_authorized:
                egress_required = True
            else:
                env_context = args.get("context", "")
                prompt_parts = [
                    f"Environment context: {env_context or 'Unspecified'}",
                    f"Static findings ({len(findings)}): {json.dumps(findings)}",
                    f"Diff:\n```diff\n{clean_diff[:8000]}\n```",
                ]
                if diff_slices:
                    prompt_parts.append(f"Surrounding 1-hop context slices:\n```\n{diff_slices}\n```")
                prompt_parts.append(
                    "Provide a concise security review note (max 5 bullet points): confirm real risks vs false positives and suggest minimal fixes."
                )
                review_prompt, _ = redact_secrets("\n\n".join(prompt_parts))
                try:
                    llm_resp = await asyncio.to_thread(
                        call_llm,
                        review_prompt,
                        "You are Mantis Security Agent performing a fast diff security review.",
                        triage_cfg,
                        "triage",
                        120 if triage_cfg.get("provider") == "ollama" else 30,
                    )
                    raw_review = (llm_resp.get("text") or "").strip() if isinstance(llm_resp, dict) else ""
                    if raw_review:
                        ai_review, _ = redact_secrets(raw_review)
                except Exception:
                    ai_review = None

        verdict = "FLAGGED" if findings else "CLEAN"
        job_id = f"rev_{secrets.token_hex(5)}"
        create_job(
            job_id=job_id,
            job_type="diff_review",
            targets=[{"type": "local_path", "target": repo_path_str or "diff_inline"}],
            status="completed",
            db_path=JOBS_DB,
        )
        update_job_status(job_id, status="completed", progress=100, stage="report", findings=findings, db_path=JOBS_DB)

        elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
        response_payload: Dict[str, Any] = {
            "job_id": job_id,
            "status": "completed",
            "verdict": verdict,
            "snapshot_id": f"diff:{secrets.token_hex(6)}",
            "egress": {
                "approved_at": None,
                "redactions": redactions,
                "bytes_scanned": len(diff_text),
            },
            "findings": findings,
            "execution_time_ms": elapsed_ms,
        }
        if repo_path_str:
            response_payload["context_slices_bytes"] = len(diff_slices.encode("utf-8"))
        if ai_review:
            response_payload["ai_review"] = ai_review
        if egress_required:
            response_payload["egress_required"] = True
        return response_payload

    elif name == "mantis_start_audit":
        raw_targets = args.get("targets", [])
        validated_targets = []
        snapshot_ids = {}

        for t in raw_targets:
            t_path = t.get("target") if isinstance(t, dict) else t
            t_type = t.get("type", "local_path") if isinstance(t, dict) else "local_path"
            
            if t_type == "local_path":
                p = validate_target_path(t_path, APP_OPTIONS.get("allow_list"))
                snap_id, _ = await asyncio.to_thread(compute_snapshot_id, p)
                validated_targets.append(str(p))
                snapshot_ids[str(p)] = snap_id
            elif t_type == "upload":
                # Ephemeral workspace unpack with upload_type parameter
                up_id = secrets.token_hex(6)
                up_dir = WORKSPACES_DIR / f"upload_{up_id}"
                up_type = t.get("upload_type", "tar") if isinstance(t, dict) else "tar"
                raw_target = str(t.get("target") or "") if isinstance(t, dict) else str(t)
                unpack_dir, _ = unpack_upload(raw_target, up_dir, upload_type=up_type)
                snap_id, _ = compute_snapshot_id(unpack_dir)
                validated_targets.append(str(unpack_dir))
                snapshot_ids[str(unpack_dir)] = snap_id

        # LOGIC-02: Compute real file count, byte size, and secret redactions across targets
        actual_files = 0
        actual_bytes = 0
        total_redactions = 0
        for vt in validated_targets:
            vt_p = Path(vt)
            if vt_p.is_file():
                actual_files += 1
                try:
                    f_content = vt_p.read_text(encoding="utf-8", errors="ignore")
                    actual_bytes += len(f_content.encode("utf-8"))
                    _, red_cnt = redact_secrets(f_content)
                    total_redactions += red_cnt
                except Exception:
                    pass
            elif vt_p.is_dir():
                for root, dirs, files in os.walk(vt_p):
                    dirs[:] = [d for d in dirs if d not in SKIP_HASH_DIRS]
                    for f in files:
                        fp = Path(root) / f
                        if fp.is_symlink() or is_path_denied(str(fp), str(fp)):
                            continue
                        try:
                            if fp.stat().st_size > 512_000:
                                continue
                            f_content = fp.read_text(encoding="utf-8", errors="ignore")
                            actual_files += 1
                            actual_bytes += len(f_content.encode("utf-8"))
                            _, red_cnt = redact_secrets(f_content)
                            total_redactions += red_cnt
                        except Exception:
                            pass

        job_id = f"job_{secrets.token_hex(5)}"
        models = args.get("llm") or APP_OPTIONS.get("defaults", {})
        env_context = args.get("context", "")
        egress_manifest = create_egress_manifest(
            targets=validated_targets,
            files_count=max(1, actual_files),
            bytes_count=max(1024, actual_bytes),
            redactions=total_redactions,
            models=models,
        )
        egress_manifest["context"] = env_context

        approval_url = f"{APP_OPTIONS.get('ha_external_url', 'https://hass.b3rg.nl:8123')}/api/hassio_ingress/{job_id}"
        warning_text = format_warning_text(egress_manifest, approval_url)

        auto_start = bool(args.get("auto_approve")) and _targets_match_auto_approve(validated_targets)
        initial_status = "running" if auto_start else "waiting_confirmation"

        # LOGIC-03: Persist validated_targets (not raw base64 upload targets)
        create_job(
            job_id=job_id,
            job_type="campaign",
            targets=[{"type": "local_path", "target": vt} for vt in validated_targets],
            status=initial_status,
            snapshot_ids=snapshot_ids,
            egress_manifest=egress_manifest,
            manifest_hash=egress_manifest["manifest_hash"],
            db_path=JOBS_DB,
        )

        if auto_start:
            update_job_status(job_id, status="running", approved=True, stage="auto_approved_scheduled", db_path=JOBS_DB)
            asyncio.create_task(execute_campaign_job(job_id))
            return {
                "job_id": job_id,
                "status": "running",
                "targets": validated_targets,
                "snapshot_ids": snapshot_ids,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }

        return {
            "job_id": job_id,
            "status": "waiting_confirmation",
            "targets": validated_targets,
            "snapshot_ids": snapshot_ids,
            "approval": {
                "approval_url": approval_url,
                "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 1800)),
                "warning_text": warning_text,
            },
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    elif name == "mantis_get_report":
        job_id = str(args.get("job_id") or "")
        job = get_job(job_id, db_path=JOBS_DB)
        if not job:
            raise ValueError(f"Job {job_id} not found")
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "progress_percent": job["progress_percent"],
            "current_stage": job["current_stage"],
            "summary": job["summary"],
            "usage": job["usage"],
            "findings": job["findings"],
            "advisory_markdown": job.get("markdown_report") or "",
            "error_message": job.get("error_message"),
        }

    elif name == "mantis_get_sarif":
        job_id = str(args.get("job_id") or "")
        job = get_job(job_id, db_path=JOBS_DB)
        if not job:
            raise ValueError(f"Job {job_id} not found")
        include_dismissed = bool(args.get("include_dismissed", False))
        return build_sarif_report(job, include_dismissed=include_dismissed, tool_version="1.2.0")

    elif name == "mantis_cancel_audit":
        job_id = str(args.get("job_id") or "")
        job = get_job(job_id, db_path=JOBS_DB)
        if not job:
            raise ValueError(f"Job not found: {job_id}")
        transitioned = transition_job_status(
            job_id,
            expected_statuses=("waiting_confirmation", "queued", "running"),
            new_status="cancelled",
            stage="cancelled_by_request",
            db_path=JOBS_DB,
        )
        if not transitioned:
            latest = get_job(job_id, db_path=JOBS_DB) or job
            return {"job_id": job_id, "status": latest["status"], "cancelled": False}
        cleanup_job_workspaces(job)
        return {"job_id": job_id, "status": "cancelled", "cancelled": True}

    elif name == "mantis_list_jobs":
        status_filter = args.get("status")
        limit = args.get("limit", 20)
        jobs = list_jobs(status=status_filter, limit=limit, db_path=JOBS_DB)
        return {"jobs": jobs}

    elif name == "mantis_advise":
        target_file = args.get("target_file", "")
        full = args.get("full", False)
        guidance = query_security_guidance(KNOWLEDGE_DB, target_file=target_file, full=full)
        return guidance

    elif name == "mantis_export_okf":
        allowed_export_root = (DATA_DIR / "okf_bundle").resolve()
        allowed_export_root.mkdir(parents=True, exist_ok=True)
        raw_out = args.get("output_dir") or str(allowed_export_root)
        out_dir = Path(raw_out).resolve()
        if out_dir != allowed_export_root and not str(out_dir).startswith(str(allowed_export_root) + "/"):
            raise ValueError(f"Export output_dir '{out_dir}' must reside inside '{allowed_export_root}'")
        count = export_okf_bundle(KNOWLEDGE_DB, out_dir)
        return {"status": "exported", "concepts_exported": count, "output_dir": str(out_dir)}

    elif name == "mantis_import_okf":
        raw_bundle = args.get("bundle_dir", "")
        if not raw_bundle:
            raise ValueError("bundle_dir is required")
        allowed_export_root = (DATA_DIR / "okf_bundle").resolve()
        b_path = Path(raw_bundle).resolve()
        if b_path == allowed_export_root or str(b_path).startswith(str(allowed_export_root) + "/"):
            b_dir = b_path
        else:
            b_dir = validate_target_path(raw_bundle, APP_OPTIONS.get("allow_list"))
        count = import_okf_bundle(KNOWLEDGE_DB, b_dir)
        return {"status": "imported", "concepts_imported": count, "bundle_dir": str(b_dir)}

    else:
        raise ValueError(f"Unknown MCP tool: {name}")


# --- JSON-RPC 2.0 Protocol Handler for Streamable HTTP ---

@app.post("/mcp")
async def mcp_endpoint(request: Request, _auth: bool = Depends(verify_bearer_token)):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    method = body.get("method")
    msg_id = body.get("id")

    if method == "initialize":
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mantis-security-agent", "version": "1.2.0"}
            }
        })

    elif method == "tools/list":
        return JSONResponse({
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": MCP_TOOLS}
        })

    elif method == "tools/call":
        params = body.get("params", {})
        tool_name = params.get("name")
        arguments = params.get("arguments", {})
        try:
            result = await handle_tool_call(tool_name, arguments)
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2)}]
                }
            })
        except Exception as e:
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": str(e)}
            })

    return JSONResponse({
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method {method} not found"}
    })


if __name__ == "__main__":
    import uvicorn
    print("[Mantis Server] Starting on 0.0.0.0:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
