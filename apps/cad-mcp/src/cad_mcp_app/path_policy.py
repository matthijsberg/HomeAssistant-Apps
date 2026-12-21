"""Cross-process workspace path policy bridge for build123d-mcp parent and worker processes."""

from __future__ import annotations

import contextvars
import importlib
import inspect
import json
import os
import site
import sys
import sysconfig
import tempfile
import threading
from pathlib import Path
from typing import Any

from .security import PathSecurityError, WorkspacePathGuard

POLICY_ENV_VAR = "CAD_MCP_PATH_POLICY_JSON"

_active_guard: WorkspacePathGuard | None = None
_in_user_execute: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "cad_mcp_in_user_execute", default=False
)
_execute_depth_lock = threading.Lock()
_execute_depth: int = 0
# Private registry of unwrapped upstream callables (never exposed as __wrapped__ on wrappers)
_ORIGINALS: dict[str, Any] = {}
_audit_hook_installed: bool = False
_runtime_lib_roots_cache: list[Path] | None = None

_REQUIRED_PATHS_ATTRS: tuple[str, ...] = ("safe_input_path", "safe_output_path", "_safe_path")

# (module_name, function_name, path_param_name, kind)
_BUILD123D_IO_WRAPS: tuple[tuple[str, str, str, str], ...] = (
    ("build123d.exporters3d", "export_step", "file_path", "write"),
    ("build123d.exporters3d", "export_stl", "file_path", "write"),
    ("build123d.exporters3d", "export_brep", "file_path", "write"),
    ("build123d.exporters3d", "export_gltf", "file_path", "write"),
    ("build123d.exporters3d", "export_obj", "file_path", "write"),
    ("build123d.importers", "import_step", "filename", "read"),
    ("build123d.importers", "import_stl", "file_name", "read"),
    ("build123d.importers", "import_brep", "file_name", "read"),
    ("build123d.import_dxf", "import_dxf", "dxf_file", "read"),
    ("build123d.importers", "import_svg", "svg_file", "read"),
    ("build123d.importers", "import_svg_as_buildline_code", "file_name", "read"),
    ("ocpsvg.svg", "import_svg_document", "svg_file", "read"),
)

# (module_name, class_name, method_name, path_param_name, kind)
_BUILD123D_METHOD_WRAPS: tuple[tuple[str, str, str, str, str], ...] = (
    ("build123d.mesher", "Mesher", "read", "file_name", "read"),
    ("build123d.mesher", "Mesher", "write", "file_name", "write"),
    ("build123d.exporters", "ExportDXF", "write", "file_name", "write"),
    ("build123d.exporters", "ExportSVG", "write", "path", "write"),
)


def _is_executing_user_code() -> bool:
    return _in_user_execute.get() or _execute_depth > 0


def _runtime_library_roots() -> list[Path]:
    """Return cached read-only Python runtime/site-packages/font roots (never arbitrary cwd/sys.path)."""
    global _runtime_lib_roots_cache
    if _runtime_lib_roots_cache is not None:
        return _runtime_lib_roots_cache

    candidates: list[str] = [
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        "/usr/lib",
        "/usr/local/lib",
        "/usr/share/fonts",
        "/etc/fonts",
    ]
    for key in ("purelib", "platlib", "stdlib"):
        if path := sysconfig.get_path(key):
            candidates.append(path)
    if hasattr(site, "getsitepackages"):
        candidates.extend(site.getsitepackages())
    # Also include the actual installed site-packages parent of core runtime modules (e.g. uv cache envs)
    for mod_name in ("build123d_mcp", "build123d", "cad_mcp_app"):
        mod = sys.modules.get(mod_name)
        mod_file = getattr(mod, "__file__", None)
        if mod_file:
            candidates.append(str(Path(os.path.realpath(mod_file)).parents[1]))

    roots: list[Path] = []
    seen: set[str] = set()
    for raw in candidates:
        real = os.path.realpath(raw)
        if real not in seen and os.path.isdir(real):
            seen.add(real)
            roots.append(Path(real))
    _runtime_lib_roots_cache = roots
    return roots


def _is_write_open(mode: Any, flags: Any) -> bool:
    if isinstance(mode, str) and any(ch in mode for ch in ("w", "a", "x", "+")):
        return True
    if isinstance(flags, int):
        write_mask = (
            getattr(os, "O_WRONLY", 1)
            | getattr(os, "O_RDWR", 2)
            | getattr(os, "O_CREAT", 0)
            | getattr(os, "O_TRUNC", 0)
            | getattr(os, "O_APPEND", 0)
        )
        if flags & write_mask:
            return True
    return False


def _resolve_literal_os_path(path_arg: Any) -> Path:
    """Resolve an OS-level path in exact POSIX kernel order (symlinks before '..')."""
    path_str = _coerce_path_str(path_arg)
    if not path_str or "\x00" in path_str:
        raise PathSecurityError("Invalid OS path inside execute().")
    return Path(os.path.realpath(path_str))


_BLOCKED_EXEC_EVENTS: frozenset[str] = frozenset(
    {
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.fork",
        "os.chdir",
        "socket.connect",
        "socket.bind",
        "socket.sendto",
    }
)
_SINGLE_WRITE_PATH_EVENTS: frozenset[str] = frozenset(
    {"os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod", "shutil.rmtree"}
)
_DUAL_WRITE_PATH_EVENTS: frozenset[str] = frozenset(
    {"os.rename", "os.replace", "os.symlink", "os.link"}
)


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    """PEP 578 audit hook jailing Python-level file/network/process I/O during execute()."""
    if not _is_executing_user_code():
        return
    guard = _active_guard
    if guard is None:
        return

    if event == "open":
        path_arg, mode, flags = args
        if isinstance(path_arg, int) or not _is_path_argument(path_arg):
            return
        path_str = _coerce_path_str(path_arg)
        resolved = _resolve_literal_os_path(path_arg)
        if _is_write_open(mode, flags):
            guard.assert_resolved_writable(resolved, raw_label=path_str)
            return
        # Read-only open: permit workspace read roots or cached Python runtime/package library files
        if guard.is_readable_path(resolved):
            return
        for lib_root in _runtime_library_roots():
            try:
                resolved.relative_to(lib_root)
                return
            except ValueError:
                continue
        raise PathSecurityError(
            f"Read access denied inside execute(): '{path_str}' resolves to '{resolved}', "
            "which is outside allowed read roots."
        )

    if event in _SINGLE_WRITE_PATH_EVENTS:
        if args and _is_path_argument(args[0]):
            resolved = _resolve_literal_os_path(args[0])
            guard.assert_resolved_writable(resolved, raw_label=_coerce_path_str(args[0]))
        return

    if event in _DUAL_WRITE_PATH_EVENTS:
        for idx in (0, 1):
            if len(args) > idx and _is_path_argument(args[idx]):
                resolved = _resolve_literal_os_path(args[idx])
                guard.assert_resolved_writable(resolved, raw_label=_coerce_path_str(args[idx]))
        return

    if event in _BLOCKED_EXEC_EVENTS:
        raise PathSecurityError(
            f"Operation '{event}' is blocked inside CAD Headless MCP execute() sandbox."
        )


def _ensure_audit_hook() -> None:
    global _audit_hook_installed
    sys.dont_write_bytecode = True
    _runtime_library_roots()
    if not _audit_hook_installed:
        sys.addaudithook(_audit_hook)
        _audit_hook_installed = True


def export_policy_env(guard: WorkspacePathGuard) -> str:
    """Serialize guard rules into the process environment so spawned workers inherit them."""
    encoded = json.dumps(guard.to_policy_dict(), separators=(",", ":"))
    os.environ[POLICY_ENV_VAR] = encoded
    return encoded


def get_active_guard() -> WorkspacePathGuard | None:
    """Return the currently installed WorkspacePathGuard, if any."""
    return _active_guard


def _is_path_argument(value: Any) -> bool:
    return isinstance(value, (str, bytes, os.PathLike))


def _coerce_path_str(value: Any) -> str:
    if isinstance(value, bytes):
        return os.fsdecode(value)
    return os.fspath(value)


def _is_under_tempdir(path_str: str) -> bool:
    """Return True iff path_str resolves inside the process's isolated tempfile.gettempdir()."""
    if not path_str or "\x00" in path_str:
        return False
    tmp_root = Path(os.path.realpath(tempfile.gettempdir()))
    resolved = Path(os.path.realpath(path_str))
    try:
        resolved.relative_to(tmp_root)
        return True
    except ValueError:
        return False


def _resolve_for_kind(guard: WorkspacePathGuard, value: Any, kind: str) -> Any:
    if not _is_path_argument(value):
        # Allow in-memory file-like objects (e.g. io.BytesIO / StringIO) untouched
        return value
    path_str = _coerce_path_str(value)
    # Allow internal build123d_mcp worker/helper subprocess scratch files inside TMPDIR
    # (_tessellate_subprocess, _gate_subprocess, _locate_subprocess, _shape_op_subprocess,
    # health_check, render.py, validate.py), while keeping user execute() strictly jailed.
    if not _is_executing_user_code() and _is_under_tempdir(path_str):
        return value
    resolved = guard.resolve_output(path_str) if kind == "write" else guard.resolve_input(path_str)
    if isinstance(value, bytes):
        return os.fsencode(str(resolved))
    return str(resolved)


def _wrap_callable_io(
    key: str,
    fn: Any,
    guard: WorkspacePathGuard,
    param_name: str,
    kind: str,
) -> Any:
    original = _ORIGINALS.setdefault(key, fn)
    sig = inspect.signature(original)
    if param_name not in sig.parameters:
        raise RuntimeError(
            f"Expected path parameter '{param_name}' missing from signature of '{key}': {sig}"
        )

    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        bound = sig.bind_partial(*args, **kwargs)
        if param_name in bound.arguments:
            bound.arguments[param_name] = _resolve_for_kind(
                guard, bound.arguments[param_name], kind
            )
        return original(*bound.args, **bound.kwargs)

    _wrapped.__name__ = getattr(original, "__name__", key)
    _wrapped.__doc__ = getattr(original, "__doc__", None)
    return _wrapped


def _install_build123d_io_guards(guard: WorkspacePathGuard) -> None:
    """Wrap build123d C++ file I/O and install Python audit hook for execute()."""
    b123d_top: Any = importlib.import_module("build123d")

    for mod_name, fn_name, param_name, kind in _BUILD123D_IO_WRAPS:
        mod = importlib.import_module(mod_name)
        if not hasattr(mod, fn_name):
            raise RuntimeError(f"Expected build123d I/O symbol '{mod_name}.{fn_name}' not found.")
        key = f"{mod_name}.{fn_name}"
        wrapped = _wrap_callable_io(key, getattr(mod, fn_name), guard, param_name, kind)
        setattr(mod, fn_name, wrapped)
        if hasattr(b123d_top, fn_name):
            setattr(b123d_top, fn_name, wrapped)

    # Block outbound network upload helper unconditionally
    def _blocked_export_to_pcbway(*_args: Any, **_kwargs: Any) -> Any:
        raise PathSecurityError(
            "export_to_pcbway is disabled inside CAD Headless MCP to prevent external uploads."
        )

    exporters3d: Any = importlib.import_module("build123d.exporters3d")
    if hasattr(exporters3d, "export_to_pcbway"):
        exporters3d.export_to_pcbway = _blocked_export_to_pcbway
    if hasattr(b123d_top, "export_to_pcbway"):
        b123d_top.export_to_pcbway = _blocked_export_to_pcbway

    for mod_name, cls_name, method_name, param_name, kind in _BUILD123D_METHOD_WRAPS:
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name, None)
        if cls is None or not hasattr(cls, method_name):
            raise RuntimeError(
                f"Expected build123d class method '{mod_name}.{cls_name}.{method_name}' not found."
            )
        key = f"{mod_name}.{cls_name}.{method_name}"
        wrapped_method = _wrap_callable_io(
            key, getattr(cls, method_name), guard, param_name, kind
        )
        setattr(cls, method_name, wrapped_method)

    # Mark user execute() / execute_file() runs so TMPDIR scratch bypass NEVER applies to user code
    sess_mod: Any = importlib.import_module("build123d_mcp.session")
    sess_cls = getattr(sess_mod, "Session", None)
    if sess_cls is None or not hasattr(sess_cls, "execute"):
        raise RuntimeError("Expected build123d_mcp.session.Session.execute not found.")
    orig_exec = _ORIGINALS.setdefault("build123d_mcp.session.Session.execute", sess_cls.execute)

    def _wrapped_session_execute(self_obj: Any, *args: Any, **kwargs: Any) -> Any:
        global _execute_depth
        token = _in_user_execute.set(True)
        with _execute_depth_lock:
            _execute_depth += 1
        try:
            return orig_exec(self_obj, *args, **kwargs)
        finally:
            with _execute_depth_lock:
                _execute_depth -= 1
            _in_user_execute.reset(token)

    _wrapped_session_execute.__name__ = "execute"
    _wrapped_session_execute.__doc__ = getattr(orig_exec, "__doc__", None)
    sess_cls.execute = _wrapped_session_execute

    _ensure_audit_hook()


def install_path_policy(
    guard: WorkspacePathGuard,
    paths_module: Any | None = None,
    guard_build123d_io: bool | None = None,
) -> bool:
    """Install fail-closed workspace path jailing onto build123d_mcp._paths and build123d I/O.

    Raises RuntimeError if upstream hooks are missing so a silent upgrade can never
    leave workers running unjailed. Publishes ``_active_guard`` only after all hooks succeed.
    """
    global _active_guard

    target: Any = paths_module
    if target is None:
        try:
            target = importlib.import_module("build123d_mcp.tools._paths")
        except ImportError as exc:
            raise RuntimeError(
                f"Failed to import build123d_mcp.tools._paths for path jailing: {exc}"
            ) from exc

    missing = [attr for attr in _REQUIRED_PATHS_ATTRS if not hasattr(target, attr)]
    if missing:
        raise RuntimeError(
            f"Upstream _paths module is missing expected attributes: {', '.join(missing)}"
        )

    def _guarded_input(filename: str) -> str:
        return str(guard.resolve_input(filename))

    def _guarded_output(filename: str) -> str:
        return str(guard.resolve_output(filename))

    def _guarded_safe_path(filename: str, kind: str) -> str:
        if kind == "write":
            return _guarded_output(filename)
        return _guarded_input(filename)

    target.safe_input_path = _guarded_input
    target.safe_output_path = _guarded_output
    target._safe_path = _guarded_safe_path

    # Rebind any already-loaded build123d_mcp tool modules so late patches remain consistent
    for mod_name, mod in list(sys.modules.items()):
        if not mod_name.startswith("build123d_mcp.") or mod is None or mod is target:
            continue
        mod_any: Any = mod
        if hasattr(mod_any, "safe_input_path"):
            mod_any.safe_input_path = _guarded_input
        if hasattr(mod_any, "safe_output_path"):
            mod_any.safe_output_path = _guarded_output
        if hasattr(mod_any, "_safe_path"):
            mod_any._safe_path = _guarded_safe_path

    should_guard_b123d = (paths_module is None) if guard_build123d_io is None else guard_build123d_io
    if should_guard_b123d:
        _install_build123d_io_guards(guard)

    _active_guard = guard
    return True


def install_path_policy_from_env() -> bool:
    """Read CAD_MCP_PATH_POLICY_JSON from env and apply it (fail-closed if set and invalid)."""
    raw = os.environ.get(POLICY_ENV_VAR, "").strip()
    if not raw:
        return False
    data = json.loads(raw)
    guard = WorkspacePathGuard.from_policy_dict(data)
    return install_path_policy(guard)
