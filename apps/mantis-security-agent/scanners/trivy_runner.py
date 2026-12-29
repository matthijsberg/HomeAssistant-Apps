import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FALLBACK_TRIVY_BIN = Path("/usr/local/bin/trivy")
DEFAULT_SKIP_DIRS = ".git,.venv,venv,node_modules,__pycache__"
DEFAULT_CACHE_DIR = "/data/cache/trivy"
OFFLINE_MISCONFIG_FLAGS = (
    "--offline-scan",
    "--skip-check-update",
    "--skip-version-check",
)
OFFLINE_VULN_MISCONFIG_FLAGS = (
    "--offline-scan",
    "--skip-db-update",
    "--skip-check-update",
    "--skip-java-db-update",
    "--skip-version-check",
)
FRESH_DB_FLAGS = (
    "--skip-db-update",
    "--skip-version-check",
)


def _safe_line(value: Any, default: int = 1) -> int:
    try:
        line = int(value)
        return line if line > 0 else default
    except (TypeError, ValueError):
        return default


def _resolve_target_file(raw_target: str, target_dir: Path | None) -> str:
    if not raw_target:
        return ""
    if target_dir is not None and not Path(raw_target).is_absolute():
        return str(Path(target_dir) / raw_target)
    return raw_target


def parse_trivy_results(data: dict, target_dir: Path | None = None) -> list[dict]:
    """
    Parse Trivy JSON output (Results -> Vulnerabilities & Misconfigurations)
    into Mantis's normalized lead format.
    """
    if not isinstance(data, dict):
        return []

    leads: list[dict] = []
    results = data.get("Results")
    if not isinstance(results, list):
        return []

    for result in results:
        if not isinstance(result, dict):
            continue

        file_path = _resolve_target_file(str(result.get("Target") or ""), target_dir)

        for vuln in result.get("Vulnerabilities") or []:
            if not isinstance(vuln, dict):
                continue

            vuln_id = str(vuln.get("VulnerabilityID") or "TRIVY-VULN")
            pkg = str(vuln.get("PkgName") or "unknown")
            installed = str(vuln.get("InstalledVersion") or "unknown")
            fixed = str(vuln.get("FixedVersion") or "")
            title = str(vuln.get("Title") or "").strip()
            if not title:
                desc = str(vuln.get("Description") or "").strip()
                title = desc[:200] + ("..." if len(desc) > 200 else "")

            fix_info = f"fixed in {fixed}" if fixed else "no fix available"
            if title:
                message = f"{vuln_id}: {pkg} {installed} - {title} ({fix_info})"
            else:
                message = f"{vuln_id}: {pkg} {installed} ({fix_info})"

            raw_cwes = vuln.get("CweIDs")
            if isinstance(raw_cwes, list) and any(raw_cwes):
                cwes = [str(c) for c in raw_cwes if c]
            elif isinstance(raw_cwes, str) and raw_cwes.strip():
                cwes = [raw_cwes.strip()]
            else:
                cwes = ["CWE-1395"]

            severity = str(vuln.get("Severity") or "UNKNOWN").upper()

            leads.append({
                "source": "trivy_vuln",
                "check_id": vuln_id,
                "file": file_path,
                "start_line": 1,
                "end_line": 1,
                "message": message,
                "severity": severity,
                "metadata": {
                    "cwe": cwes,
                    "pkg": pkg,
                    "installed": installed,
                    "fixed": fixed,
                },
            })

        for misconf in result.get("Misconfigurations") or []:
            if not isinstance(misconf, dict):
                continue

            status = misconf.get("Status")
            if status is not None and str(status).upper() != "FAIL":
                continue

            check_id = str(misconf.get("ID") or misconf.get("AVDID") or "TRIVY-MISCONFIG")
            cause = misconf.get("CauseMetadata")
            if not isinstance(cause, dict):
                cause = {}
            start_line = _safe_line(cause.get("StartLine"), default=1)
            end_line = _safe_line(cause.get("EndLine"), default=start_line)
            if end_line < start_line:
                end_line = start_line

            title = str(misconf.get("Title") or "").strip()
            msg = str(misconf.get("Message") or "").strip()
            if title and msg and title != msg:
                message = f"{title}: {msg}"
            else:
                message = msg or title or str(misconf.get("Description") or "").strip() or check_id

            severity = str(misconf.get("Severity") or "WARNING").upper()
            resolution = str(misconf.get("Resolution") or "")

            leads.append({
                "source": "trivy_misconfig",
                "check_id": check_id,
                "file": file_path,
                "start_line": start_line,
                "end_line": end_line,
                "message": message,
                "severity": severity,
                "metadata": {
                    "cwe": ["CWE-16"],
                    "resolution": resolution,
                },
            })

    return leads


def should_skip_db_update(
    cache_dir: Path,
    max_age_hours: int = 24,
    offline: bool = False,
) -> tuple[bool, bool]:
    """
    Determine whether to pass --skip-db-update and whether a local Trivy DB exists.
    Returns (skip_db_update, has_local_db).
    """
    db_path = Path(cache_dir) / "db" / "trivy.db"
    try:
        if not db_path.is_file():
            return (bool(offline), False)
        if offline:
            return (True, True)
        mtime = db_path.stat().st_mtime
        is_fresh = (time.time() - mtime) < (max_age_hours * 3600)
        return (is_fresh, True)
    except OSError:
        return (bool(offline), False)


def _locate_trivy() -> str | None:
    trivy_bin = shutil.which("trivy")
    if trivy_bin:
        return trivy_bin
    if FALLBACK_TRIVY_BIN.is_file():
        return str(FALLBACK_TRIVY_BIN)
    return None


def _try_parse_json(stdout: str | None) -> dict | None:
    if not stdout or not stdout.strip():
        return None
    try:
        data = json.loads(stdout)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed to parse Trivy JSON output: %s", exc)
        return None


def run_trivy(
    target_dir: Path,
    cache_dir: Path | None = None,
    offline: bool = False,
    timeout: int = 120,
) -> list[dict]:
    """
    Run Trivy filesystem scan (vuln & misconfig) on target_dir.
    Fail-open: returns [] if binary is absent, DB cannot be updated, or execution fails.
    """
    trivy_bin = _locate_trivy()
    if not trivy_bin:
        return []

    resolved_cache_dir = (
        Path(cache_dir)
        if cache_dir is not None
        else Path(os.environ.get("TRIVY_CACHE_DIR", DEFAULT_CACHE_DIR))
    )

    skip_db_update, has_local_db = should_skip_db_update(
        resolved_cache_dir,
        offline=offline,
    )

    def _build_cmd(scanners: str, extra_flags: list[str] | tuple[str, ...] | None = None) -> list[str]:
        cmd = [
            trivy_bin,
            "fs",
            "--format", "json",
            "--quiet",
            "--cache-dir", str(resolved_cache_dir),
            "--skip-dirs", DEFAULT_SKIP_DIRS,
            "--scanners", scanners,
        ]
        if extra_flags:
            cmd.extend(extra_flags)
        cmd.append(str(target_dir))
        return cmd

    should_retry_misconfig = False
    if offline and not has_local_db:
        cmd = _build_cmd("misconfig", extra_flags=OFFLINE_MISCONFIG_FLAGS)
    elif offline:
        cmd = _build_cmd("vuln,misconfig", extra_flags=OFFLINE_VULN_MISCONFIG_FLAGS)
    elif skip_db_update:
        cmd = _build_cmd("vuln,misconfig", extra_flags=FRESH_DB_FLAGS)
        should_retry_misconfig = True
    else:
        cmd = _build_cmd("vuln,misconfig")
        should_retry_misconfig = True

    timed_out = False
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        logger.warning("Trivy execution timed out: %s", exc)
        if not should_retry_misconfig:
            return []
        timed_out = True
        res = None
    except Exception as exc:
        logger.warning("Trivy execution failed: %s", exc)
        return []

    if res is not None:
        data = _try_parse_json(res.stdout)
        if data is not None:
            return parse_trivy_results(data, target_dir=target_dir)

    if timed_out or (res is not None and res.returncode != 0):
        if res is not None:
            logger.warning(
                "Trivy exited with code %s: %s",
                res.returncode,
                (res.stderr or "").strip(),
            )
        if should_retry_misconfig:
            retry_cmd = _build_cmd("misconfig", extra_flags=OFFLINE_MISCONFIG_FLAGS)
            try:
                retry_res = subprocess.run(
                    retry_cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
            except Exception as exc:
                logger.warning("Trivy misconfig fallback failed: %s", exc)
                return []

            retry_data = _try_parse_json(retry_res.stdout)
            if retry_data is not None:
                return parse_trivy_results(retry_data, target_dir=target_dir)
            if retry_res.returncode != 0:
                logger.warning(
                    "Trivy misconfig fallback exited with code %s: %s",
                    retry_res.returncode,
                    (retry_res.stderr or "").strip(),
                )

    return []
