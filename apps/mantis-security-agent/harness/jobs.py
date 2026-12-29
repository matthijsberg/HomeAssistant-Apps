import os
import json
import sqlite3
import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List

DB_PATH = Path(os.environ.get("MANTIS_DB_PATH", "/data/jobs.db"))


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                job_type TEXT NOT NULL,
                status TEXT NOT NULL,
                targets TEXT NOT NULL,
                snapshot_ids TEXT,
                egress_manifest TEXT,
                manifest_hash TEXT,
                approved_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                progress_percent INTEGER DEFAULT 0,
                current_stage TEXT DEFAULT 'pending',
                findings TEXT DEFAULT '[]',
                summary TEXT DEFAULT '{}',
                usage TEXT DEFAULT '{"tokens_in": 0, "tokens_out": 0, "estimated_cost_eur": 0.0}',
                markdown_report TEXT,
                error_message TEXT
            )
        """)
        # Crash recovery: mark stale 'running' jobs from earlier process runs as 'interrupted'
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        conn.execute("""
            UPDATE jobs 
            SET status = 'interrupted', error_message = 'Add-on restarted while job was in flight'
            WHERE status IN ('running', 'queued')
        """)
    return conn


def create_job(
    job_id: str,
    job_type: str,
    targets: List[Any],
    status: str = "queued",
    snapshot_ids: Optional[Dict[str, str]] = None,
    egress_manifest: Optional[Dict[str, Any]] = None,
    manifest_hash: Optional[str] = None,
    db_path: Path = DB_PATH,
) -> Dict[str, Any]:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    with conn:
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, job_type, status, targets, snapshot_ids,
                egress_manifest, manifest_hash, created_at, updated_at,
                progress_percent, current_stage
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'created')
            """,
            (
                job_id,
                job_type,
                status,
                json.dumps(targets),
                json.dumps(snapshot_ids or {}),
                json.dumps(egress_manifest) if egress_manifest else None,
                manifest_hash,
                now,
                now,
            ),
        )
    return get_job(job_id, db_path=db_path)


def get_job(job_id: str, db_path: Path = DB_PATH) -> Optional[Dict[str, Any]]:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,))
    row = cur.fetchone()
    if not row:
        return None
    d = dict(row)
    d["targets"] = json.loads(d["targets"])
    d["snapshot_ids"] = json.loads(d["snapshot_ids"] or "{}")
    d["egress_manifest"] = json.loads(d["egress_manifest"] or "{}")
    d["findings"] = json.loads(d["findings"] or "[]")
    d["summary"] = json.loads(d["summary"] or "{}")
    d["usage"] = json.loads(d["usage"] or "{}")
    return d


def update_job_status(
    job_id: str,
    status: str,
    progress: Optional[int] = None,
    stage: Optional[str] = None,
    findings: Optional[List[Dict[str, Any]]] = None,
    summary: Optional[Dict[str, Any]] = None,
    usage: Optional[Dict[str, Any]] = None,
    markdown_report: Optional[str] = None,
    error_message: Optional[str] = None,
    approved: bool = False,
    expected_status: Optional[str] = None,
    expected_statuses: Optional[tuple] = None,
    db_path: Path = DB_PATH,
) -> bool:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    allowed_list: List[str] = []
    if expected_statuses:
        allowed_list = [str(s) for s in expected_statuses if s][:3]
    elif expected_status is not None:
        allowed_list = [str(expected_status)]
    has_status_filter = 1 if allowed_list else 0
    s1 = allowed_list[0] if len(allowed_list) > 0 else None
    s2 = allowed_list[1] if len(allowed_list) > 1 else s1
    s3 = allowed_list[2] if len(allowed_list) > 2 else s1

    with conn:
        is_terminal = status in ("completed", "failed", "cancelled", "interrupted")
        cur = conn.execute(
            """
            UPDATE jobs
            SET status = ?,
                updated_at = ?,
                approved_at = CASE WHEN ? THEN ? ELSE approved_at END,
                progress_percent = CASE WHEN ? THEN ? ELSE progress_percent END,
                current_stage = CASE WHEN ? THEN ? ELSE current_stage END,
                findings = CASE WHEN ? THEN ? ELSE findings END,
                summary = CASE WHEN ? THEN ? ELSE summary END,
                usage = CASE WHEN ? THEN ? ELSE usage END,
                markdown_report = CASE WHEN ? THEN ? ELSE markdown_report END,
                error_message = CASE WHEN ? THEN ? ELSE error_message END,
                completed_at = CASE WHEN ? THEN ? ELSE completed_at END
            WHERE job_id = ?
              AND (? = 0 OR status IN (?, ?, ?))
            """,
            (
                status,
                now,
                1 if approved else 0,
                now if approved else None,
                1 if progress is not None else 0,
                progress,
                1 if stage is not None else 0,
                stage,
                1 if findings is not None else 0,
                json.dumps(findings) if findings is not None else None,
                1 if summary is not None else 0,
                json.dumps(summary) if summary is not None else None,
                1 if usage is not None else 0,
                json.dumps(usage) if usage is not None else None,
                1 if markdown_report is not None else 0,
                markdown_report,
                1 if error_message is not None else 0,
                error_message,
                1 if is_terminal else 0,
                now if is_terminal else None,
                job_id,
                has_status_filter,
                s1,
                s2,
                s3,
            ),
        )
        return cur.rowcount > 0


def transition_job_status(
    job_id: str,
    expected_status: Optional[str] = None,
    new_status: str = "",
    progress: Optional[int] = None,
    stage: Optional[str] = None,
    approved: bool = False,
    error_message: Optional[str] = None,
    expected_statuses: Optional[tuple] = None,
    db_path: Path = DB_PATH,
) -> bool:
    """Atomically transition job status only if current status matches expected_status or expected_statuses."""
    return update_job_status(
        job_id=job_id,
        status=new_status,
        progress=progress,
        stage=stage,
        approved=approved,
        error_message=error_message,
        expected_status=expected_status,
        expected_statuses=expected_statuses,
        db_path=db_path,
    )


def list_jobs(status: Optional[str] = None, limit: int = 20, db_path: Path = DB_PATH) -> List[Dict[str, Any]]:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    if status:
        cur.execute(
            "SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
            (status, limit),
        )
    else:
        cur.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
    rows = cur.fetchall()
    results = []
    for r in rows:
        d = dict(r)
        d["targets"] = json.loads(d["targets"])
        d["snapshot_ids"] = json.loads(d["snapshot_ids"] or "{}")
        d["summary"] = json.loads(d["summary"] or "{}")
        d["usage"] = json.loads(d["usage"] or "{}")
        results.append(d)
    return results
