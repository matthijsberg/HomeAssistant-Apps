import os
import stat
import hashlib
import fnmatch
import subprocess
from pathlib import Path
from typing import List, Tuple, Optional

DENIED_GLOBS = [
    "**/data/**",
    "**/ssl/**",
    "**/backup/**",
    "**/.storage/**",
    "**/secrets.yaml",
    "**/.env*",
    "**/.hermes/.env*",
    "**/*.db",
    "**/*.sqlite*",
    "**/*.pem",
    "**/*.key",
    "**/id_*",
    "**/known_hosts",
    "**/home-assistant_v2.db*",
    "**/*.log",
]

DEFAULT_ALLOW_LIST = [
    "/addons",
    "/homeassistant",
    "/addon_configs",
    "/share/projects",
]


def is_path_denied(rel_path: str, abs_path: str) -> bool:
    """Check if file matches any denied glob pattern."""
    p_norm = str(Path(abs_path).resolve()).replace("\\", "/")
    r_norm = str(rel_path).replace("\\", "/")
    filename = Path(p_norm).name

    # Strip Mantis-owned workspace root prefix (/workspaces/<ws_id>/) so host/container
    # paths like /data/workspaces/snap_123/server.py do not false-match '**/data/**'.
    p_check = p_norm
    data_ws_marker = "/workspaces/"
    if data_ws_marker in p_norm:
        idx = p_norm.find(data_ws_marker)
        tail = p_norm[idx + len(data_ws_marker):]
        parts = tail.split("/", 1)
        if parts and (parts[0].startswith("snap_") or parts[0].startswith("upload_")):
            p_check = f"/{parts[1]}" if len(parts) > 1 and parts[1] else ""

    for pattern in DENIED_GLOBS:
        if (p_check and fnmatch.fnmatch(p_check, pattern)) or fnmatch.fnmatch(r_norm, pattern) or fnmatch.fnmatch(filename, pattern):
            return True
    return False


def validate_target_path(target_path: str, allow_list: Optional[List[str]] = None) -> Path:
    """
    Validate that target path exists and resolves inside the allow-list.
    Raises ValueError if denied or outside allow-list.
    """
    resolved = Path(target_path).resolve()
    if not resolved.exists():
        raise ValueError(f"Target path does not exist: {target_path}")

    active_allow = allow_list or DEFAULT_ALLOW_LIST
    is_allowed = False
    for allowed_prefix in active_allow:
        try:
            allowed_res = Path(allowed_prefix).resolve()
            if resolved == allowed_res or allowed_res in resolved.parents:
                is_allowed = True
                break
        except Exception:
            continue

    if not is_allowed:
        raise ValueError(
            f"Access denied: path '{target_path}' (resolved: '{resolved}') is outside allowed roots: {active_allow}"
        )

    # Check against top-level denied paths
    for pattern in ["/data", "/ssl", "/backup", "/root"]:
        try:
            p_res = Path(pattern).resolve()
            if resolved == p_res or p_res in resolved.parents:
                raise ValueError(f"Path is explicitly forbidden: {target_path}")
        except Exception:
            pass

    return resolved


SKIP_HASH_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "cache",
    "spillover",
    "state-snapshots",
    "pydeps",
}


def compute_tree_content_hash(root_dir: Path) -> str:
    """
    Compute deterministic SHA-256 hash of all non-denied files in directory tree.
    Sorted by path for reproducibility.
    """
    hasher = hashlib.sha256()
    file_entries = []

    for root, dirs, files in os.walk(root_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_HASH_DIRS)
        for f in sorted(files):
            abs_p = Path(root) / f
            try:
                lst = os.lstat(abs_p)
            except OSError:
                continue
            if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
                continue
            try:
                rel_p = abs_p.relative_to(root_dir)
            except ValueError:
                rel_p = abs_p
            if is_path_denied(str(rel_p), str(abs_p)):
                continue
            file_entries.append((str(rel_p), abs_p))

    file_entries.sort(key=lambda x: x[0])
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for rel_p, abs_p in file_entries:
        fd = None
        try:
            fd = os.open(str(abs_p), open_flags)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                continue
            hasher.update(rel_p.encode("utf-8"))
            with os.fdopen(fd, "rb") as fp:
                fd = None
                while chunk := fp.read(65536):
                    hasher.update(chunk)
        except (OSError, PermissionError):
            continue
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    return hasher.hexdigest()[:16]


def compute_snapshot_id(target_path: Path) -> Tuple[str, str]:
    """
    Returns (snapshot_id, ladder_mode)
    Ladder:
    1. clean git -> git commit hash (e.g. '47099edfe')
    2. dirty git -> 'commit:content_hash' (e.g. '47099ed:9f8e21a')
    3. no vcs    -> 'content:content_hash' (e.g. 'content:3c7f1a0')
    """
    try:
        lst = os.lstat(target_path)
    except OSError:
        lst = None
    if lst is not None and stat.S_ISREG(lst.st_mode):
        hasher = hashlib.sha256()
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(target_path), open_flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Target is not a regular file: {target_path}")
            with os.fdopen(fd, "rb") as fp:
                fd = None
                while chunk := fp.read(65536):
                    hasher.update(chunk)
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        return f"content:{hasher.hexdigest()[:16]}", "single_file"

    is_git_repo = (target_path / ".git").is_dir()
    if is_git_repo:
        try:
            git_safe_args = [
                "git",
                "-c", "core.fsmonitor=false",
                "-c", "core.hooksPath=/dev/null",
                "--no-optional-locks",
                "-C", str(target_path),
            ]
            # Check commit
            rev_res = subprocess.run(
                git_safe_args + ["rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if rev_res.returncode == 0:
                commit_hash = rev_res.stdout.strip()[:10]
                # Check status
                status_res = subprocess.run(
                    git_safe_args + ["status", "--porcelain"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                is_dirty = bool(status_res.stdout.strip())
                if not is_dirty:
                    return commit_hash, "clean_git"
                else:
                    tree_hash = compute_tree_content_hash(target_path)
                    return f"{commit_hash}:{tree_hash}", "dirty_git"
        except Exception:
            pass

    # Fallback to pure content hash
    tree_hash = compute_tree_content_hash(target_path)
    return f"content:{tree_hash}", "no_vcs"
