from __future__ import annotations

import ast
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from harness.egress import redact_secrets
from harness.snapshot import SKIP_HASH_DIRS, is_path_denied

MAX_FILE_BYTES = 512_000
PYTHON_FALLBACK_CONTEXT_LINES = 20
NON_PYTHON_CONTEXT_LINES = 25
HEADER_LOOKBACK_LINES = 60
MAX_CALLEES = 3
MAX_CALLERS = 3
MAX_SYMBOL_SNIPPET_LINES = 45
MAX_DIFF_HUNKS = 5
TRUNCATION_MARKER = "\n...[TRUNCATED]"

_HUNK_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,(\d+))?\s+@@")

# Non-Python enclosing block / route / function header patterns
_NON_PY_HEADER_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    # Express / Fastify / Hono / Koa route registrations
    (
        re.compile(
            r"""^\s*(?:[\w$.]+\.)?(?:app|router|server)\.(get|post|put|patch|delete|use|all)\s*\(\s*(['"`][^'"`]+['"`])""",
            re.IGNORECASE,
        ),
        "route",
    ),
    # JS/TS function declarations
    (
        re.compile(
            r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\("
        ),
        "func",
    ),
    # JS/TS arrow / function expressions assigned to const/let/var
    (
        re.compile(
            r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
        ),
        "func",
    ),
    (
        re.compile(
            r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function\b"
        ),
        "func",
    ),
    # JS/TS class declarations
    (
        re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"),
        "class",
    ),
    # Bash / POSIX shell function definitions
    (
        re.compile(r"^\s*function\s+([A-Za-z_][\w-]*)(?:\s*\(\s*\))?\s*\{?"),
        "shell_func",
    ),
    (
        re.compile(r"^\s*([A-Za-z_][\w-]*)\s*\(\s*\)\s*\{?"),
        "shell_func",
    ),
    # Dockerfile stage headers
    (
        re.compile(r"^\s*(FROM\s+\S+(?:\s+AS\s+\S+)?)", re.IGNORECASE),
        "dockerfile",
    ),
    # Generic def / func / fn headers (Ruby, Go, Rust, etc.)
    (
        re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?(?:def|func|fn)\s+([A-Za-z_][\w]*)"),
        "func",
    ),
)

_YAML_KEY_RE = re.compile(r"^(\s{0,2})([A-Za-z0-9_.-]+):\s*(?:#.*)?$")


@dataclass(frozen=True)
class CallRef:
    name: str
    qualifier: Optional[str] = None
    resolved_module: Optional[str] = None
    resolved_name: Optional[str] = None


@dataclass(frozen=True)
class SymbolDef:
    name: str
    qualname: str
    parent_class: Optional[str]
    kind: str  # "function" | "async_function" | "class"
    rel_path: str
    lineno: int
    effective_start: int
    end_lineno: int
    depth: int
    decorators: Tuple[str, ...]
    lines: Tuple[str, ...]
    calls: Tuple[CallRef, ...] = field(default_factory=tuple)


@dataclass
class ModuleIndex:
    rel_path: str
    module_name: str
    lines: List[str]
    symbols: List[SymbolDef]
    imported_modules: Set[str]
    imported_names: Dict[str, Tuple[Optional[str], str]]


def _empty_slice(file_label: str) -> Dict[str, Any]:
    return {
        "file": file_label,
        "symbol": None,
        "slice_text": "",
        "callers": [],
        "callees": [],
        "decorators": [],
        "truncated": False,
        "redactions": 0,
    }


def _has_symlink_component(bases: Tuple[Path, ...], target: Path) -> bool:
    """Return True if target or any path component between target and any base is a symlink."""
    cur = target
    while True:
        if cur in bases:
            break
        if cur.is_symlink():
            return True
        if cur == cur.parent:
            break
        cur = cur.parent
    return False


def _validate_and_resolve_file(repo_dir: Path, file_path: str) -> Optional[Tuple[Path, str]]:
    """
    Validate that file_path resolves inside repo_dir, has no symlink components,
    is not denied by is_path_denied, exists as a regular file, and is <= MAX_FILE_BYTES.
    Returns (resolved_path, rel_posix) or None on any rejection.
    """
    if not file_path or not isinstance(file_path, str):
        return None

    try:
        repo_base = Path(repo_dir)
        repo_root = repo_base.resolve(strict=True)
        if not repo_root.is_dir():
            return None
    except OSError:
        return None

    raw = Path(file_path)
    if raw.is_absolute():
        candidate = raw
    else:
        candidate = repo_base / raw

    # Reject direct symlink or symlinked parent components before resolving
    if candidate.is_symlink():
        return None
    if _has_symlink_component((repo_base, repo_root), candidate):
        return None

    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None

    # Enforce strict containment inside repo_root
    try:
        rel_path = resolved.relative_to(repo_root)
    except ValueError:
        return None

    # Also verify no symlink along repo_root / rel_path
    cur = repo_root
    for part in rel_path.parts:
        cur = cur / part
        if cur.is_symlink():
            return None

    rel_posix = rel_path.as_posix()

    if is_path_denied(rel_posix, str(resolved)):
        return None

    try:
        st = os.lstat(resolved)
    except OSError:
        return None

    if not stat.S_ISREG(st.st_mode):
        return None

    if st.st_size > MAX_FILE_BYTES:
        return None

    return resolved, rel_posix


def _safe_read_text(path: Path) -> Optional[str]:
    """Read a validated regular file <= MAX_FILE_BYTES without following symlinks."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
            return None
        with open(path, "r", encoding="utf-8", errors="replace") as fp:
            return fp.read()
    except OSError:
        return None


def _rel_path_to_module(rel_posix: str) -> str:
    stem = rel_posix[:-3] if rel_posix.endswith(".py") else rel_posix
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    elif stem == "__init__":
        stem = ""
    return stem.replace("/", ".")


def _extract_dotted_name(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _extract_dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return None


def _extract_imports(
    tree: ast.AST,
) -> Tuple[Set[str], Dict[str, str], Dict[str, Tuple[Optional[str], str]]]:
    """
    Return:
      - imported_modules: set of module strings imported
      - module_aliases: local alias -> full module name (from `import a.b as c` / `from a import b as c`)
      - symbol_aliases: local name -> (module_name_or_none, original_symbol_name)
    """
    imported_modules: Set[str] = set()
    module_aliases: Dict[str, str] = {}
    symbol_aliases: Dict[str, Tuple[Optional[str], str]] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_name = alias.name
                imported_modules.add(mod_name)
                local = alias.asname or mod_name.split(".")[0]
                module_aliases[local] = mod_name
        elif isinstance(node, ast.ImportFrom):
            mod_name = node.module or ""
            if mod_name:
                imported_modules.add(mod_name)
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                symbol_aliases[local] = (mod_name or None, alias.name)
                if mod_name:
                    module_aliases[local] = f"{mod_name}.{alias.name}"
                else:
                    module_aliases[local] = alias.name

    return imported_modules, module_aliases, symbol_aliases


def _collect_call_ref(
    call_node: ast.Call,
    module_aliases: Dict[str, str],
    symbol_aliases: Dict[str, Tuple[Optional[str], str]],
) -> Optional[CallRef]:
    func = call_node.func
    if isinstance(func, ast.Name):
        local_name = func.id
        if local_name in symbol_aliases:
            mod, orig = symbol_aliases[local_name]
            return CallRef(
                name=local_name,
                qualifier=None,
                resolved_module=mod,
                resolved_name=orig,
            )
        return CallRef(name=local_name, resolved_name=local_name)

    if isinstance(func, ast.Attribute):
        attr = func.attr
        qualifier = _extract_dotted_name(func.value)
        resolved_mod: Optional[str] = None
        if qualifier:
            root = qualifier.split(".")[0]
            if root in module_aliases:
                rest = qualifier[len(root) :]
                resolved_mod = module_aliases[root] + rest
        return CallRef(
            name=attr,
            qualifier=qualifier,
            resolved_module=resolved_mod,
            resolved_name=attr,
        )

    return None


def _extract_decorators(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    lines: Sequence[str],
) -> Tuple[str, ...]:
    decorators: List[str] = []
    total = len(lines)
    for dec in node.decorator_list:
        d_start = getattr(dec, "lineno", None)
        d_end = getattr(dec, "end_lineno", d_start)
        if d_start is None or d_start < 1 or d_start > total:
            continue
        d_end = min(total, max(d_start, d_end or d_start))
        snippet = "\n".join(lines[d_start - 1 : d_end]).strip()
        if snippet:
            decorators.append(snippet)
    return tuple(decorators)


def _index_python_source(rel_posix: str, source: str) -> Optional[ModuleIndex]:
    try:
        tree = ast.parse(source, filename=rel_posix)
    except (SyntaxError, ValueError):
        return None

    lines = source.splitlines()
    total_lines = len(lines)
    imported_modules, module_aliases, symbol_aliases = _extract_imports(tree)

    symbols: List[SymbolDef] = []
    # Map symbol key (lineno, qualname) -> list of CallRef collected directly in that scope
    calls_by_scope: Dict[int, List[CallRef]] = {}
    scope_stack: List[Tuple[int, str, Optional[str]]] = []

    def _record_call(ref: CallRef) -> None:
        if not scope_stack:
            return
        scope_id = scope_stack[-1][0]
        calls_by_scope.setdefault(scope_id, []).append(ref)

    class _Indexer(ast.NodeVisitor):
        def _visit_symbol(
            self,
            node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
            kind: str,
        ) -> None:
            depth = len(scope_stack) + 1
            parent_qual = scope_stack[-1][1] if scope_stack else None
            parent_class = scope_stack[-1][2] if scope_stack else None
            qualname = f"{parent_qual}.{node.name}" if parent_qual else node.name

            dec_starts = [
                d.lineno
                for d in node.decorator_list
                if getattr(d, "lineno", None) is not None
            ]
            effective_start = min([node.lineno] + dec_starts)
            end_lineno = getattr(node, "end_lineno", None) or node.lineno
            effective_start = max(1, min(effective_start, total_lines or 1))
            end_lineno = max(effective_start, min(end_lineno, total_lines or 1))

            decorators = _extract_decorators(node, lines)
            sym_lines = tuple(lines[effective_start - 1 : end_lineno])

            scope_id = len(symbols)
            calls_by_scope[scope_id] = []
            next_parent_class = node.name if kind == "class" else parent_class

            # Reserve slot to preserve source order
            placeholder_idx = len(symbols)
            symbols.append(
                SymbolDef(
                    name=node.name,
                    qualname=qualname,
                    parent_class=parent_class if kind != "class" else None,
                    kind=kind,
                    rel_path=rel_posix,
                    lineno=node.lineno,
                    effective_start=effective_start,
                    end_lineno=end_lineno,
                    depth=depth,
                    decorators=decorators,
                    lines=sym_lines,
                    calls=(),
                )
            )

            scope_stack.append((scope_id, qualname, next_parent_class))
            for child in node.body:
                self.visit(child)
            scope_stack.pop()

            collected = calls_by_scope.get(scope_id, [])
            # Preserve insertion order while deduplicating identical CallRefs
            deduped_calls: List[CallRef] = []
            seen_calls: Set[CallRef] = set()
            for cref in collected:
                if cref not in seen_calls:
                    seen_calls.add(cref)
                    deduped_calls.append(cref)

            base_sym = symbols[placeholder_idx]
            symbols[placeholder_idx] = SymbolDef(
                name=base_sym.name,
                qualname=base_sym.qualname,
                parent_class=base_sym.parent_class,
                kind=base_sym.kind,
                rel_path=base_sym.rel_path,
                lineno=base_sym.lineno,
                effective_start=base_sym.effective_start,
                end_lineno=base_sym.end_lineno,
                depth=base_sym.depth,
                decorators=base_sym.decorators,
                lines=base_sym.lines,
                calls=tuple(deduped_calls),
            )

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._visit_symbol(node, "function")

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._visit_symbol(node, "async_function")

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self._visit_symbol(node, "class")

        def visit_Call(self, node: ast.Call) -> None:
            ref = _collect_call_ref(node, module_aliases, symbol_aliases)
            if ref is not None:
                _record_call(ref)
            self.generic_visit(node)

    _Indexer().visit(tree)

    return ModuleIndex(
        rel_path=rel_posix,
        module_name=_rel_path_to_module(rel_posix),
        lines=lines,
        symbols=symbols,
        imported_modules=imported_modules,
        imported_names=symbol_aliases,
    )


def _index_repo_python_files(
    repo_root: Path,
    target_rel_posix: str,
    target_source: str,
) -> Dict[str, ModuleIndex]:
    """Parse all eligible repo .py files using stdlib ast."""
    modules: Dict[str, ModuleIndex] = {}

    target_mod = _index_python_source(target_rel_posix, target_source)
    if target_mod is not None:
        modules[target_rel_posix] = target_mod

    for root, dirs, files in os.walk(repo_root, followlinks=False):
        root_path = Path(root)
        # Deterministically prune skipped or symlinked directories
        pruned_dirs: List[str] = []
        for d in sorted(dirs):
            if d in SKIP_HASH_DIRS:
                continue
            d_path = root_path / d
            if d_path.is_symlink():
                continue
            pruned_dirs.append(d)
        dirs[:] = pruned_dirs

        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue
            abs_p = root_path / fname
            if abs_p.is_symlink():
                continue
            try:
                rel_posix = abs_p.relative_to(repo_root).as_posix()
            except ValueError:
                continue
            if rel_posix in modules:
                continue
            if is_path_denied(rel_posix, str(abs_p)):
                continue
            src = _safe_read_text(abs_p)
            if src is None:
                continue
            mod_idx = _index_python_source(rel_posix, src)
            if mod_idx is not None:
                modules[rel_posix] = mod_idx

    return modules


def _module_matches(candidate_module: str, query_module: Optional[str]) -> bool:
    if not query_module or not candidate_module:
        return False
    return (
        candidate_module == query_module
        or candidate_module.endswith(f".{query_module}")
        or query_module.endswith(f".{candidate_module}")
    )


def _find_target_symbol(mod_idx: ModuleIndex, start_line: int) -> Optional[SymbolDef]:
    containing = [
        sym
        for sym in mod_idx.symbols
        if sym.effective_start <= start_line <= sym.end_lineno
    ]
    if not containing:
        return None
    # Innermost: highest AST depth, tie-break by smallest line span
    containing.sort(key=lambda s: (-s.depth, s.end_lineno - s.effective_start, s.lineno))
    return containing[0]


def _resolve_callees(
    target: SymbolDef,
    target_mod: ModuleIndex,
    modules: Dict[str, ModuleIndex],
) -> List[SymbolDef]:
    # Collect calls from target (and for ClassDef targets, also its child methods)
    call_refs: List[CallRef] = list(target.calls)
    if target.kind == "class":
        for sym in target_mod.symbols:
            if sym.parent_class == target.name and sym.lineno > target.lineno:
                call_refs.extend(sym.calls)

    defs_by_name: Dict[str, List[SymbolDef]] = {}
    for rel_p in sorted(modules.keys()):
        for sym in modules[rel_p].symbols:
            defs_by_name.setdefault(sym.name, []).append(sym)

    callees: List[SymbolDef] = []
    seen_keys: Set[Tuple[str, int]] = {(target.rel_path, target.lineno)}

    for cref in call_refs:
        if len(callees) >= MAX_CALLEES:
            break
        lookup_names = []
        if cref.resolved_name:
            lookup_names.append(cref.resolved_name)
        if cref.name not in lookup_names:
            lookup_names.append(cref.name)

        candidates: List[SymbolDef] = []
        for lname in lookup_names:
            for sym in defs_by_name.get(lname, []):
                if (sym.rel_path, sym.lineno) not in seen_keys:
                    candidates.append(sym)

        if not candidates:
            continue

        def _score(sym: SymbolDef) -> Tuple[int, str, int]:
            cand_mod = modules[sym.rel_path].module_name
            # 0 = best match
            if cref.qualifier in ("self", "cls") and sym.rel_path == target.rel_path:
                if sym.parent_class == target.parent_class:
                    return (0, sym.rel_path, sym.lineno)
                return (1, sym.rel_path, sym.lineno)
            if cref.resolved_module and _module_matches(cand_mod, cref.resolved_module):
                return (0, sym.rel_path, sym.lineno)
            if cref.qualifier and _module_matches(cand_mod, cref.qualifier):
                return (1, sym.rel_path, sym.lineno)
            if sym.rel_path == target.rel_path and cref.qualifier is None:
                return (2, sym.rel_path, sym.lineno)
            if cand_mod and any(_module_matches(cand_mod, imp) for imp in target_mod.imported_modules):
                return (3, sym.rel_path, sym.lineno)
            if sym.rel_path == target.rel_path:
                return (4, sym.rel_path, sym.lineno)
            return (5, sym.rel_path, sym.lineno)

        candidates.sort(key=_score)
        best = candidates[0]
        seen_keys.add((best.rel_path, best.lineno))
        callees.append(best)

    return callees


def _resolve_callers(
    target: SymbolDef,
    target_mod: ModuleIndex,
    modules: Dict[str, ModuleIndex],
) -> List[SymbolDef]:
    scored_callers: List[Tuple[int, str, int, SymbolDef]] = []
    target_key = (target.rel_path, target.lineno)

    for rel_p in sorted(modules.keys()):
        mod = modules[rel_p]
        imports_target_mod = any(
            _module_matches(target_mod.module_name, imp) for imp in mod.imported_modules
        )
        imports_target_name = any(
            orig == target.name and (m is None or _module_matches(target_mod.module_name, m))
            for m, orig in mod.imported_names.values()
        )

        for sym in mod.symbols:
            if (sym.rel_path, sym.lineno) == target_key:
                continue
            matched = False
            direct_import_match = False
            for cref in sym.calls:
                if cref.resolved_name == target.name or cref.name == target.name:
                    matched = True
                    if cref.resolved_module and _module_matches(
                        target_mod.module_name, cref.resolved_module
                    ):
                        direct_import_match = True
                    break
            if not matched:
                continue

            if direct_import_match or imports_target_name:
                rank = 0
            elif sym.rel_path == target.rel_path:
                rank = 1
            elif imports_target_mod:
                rank = 2
            else:
                rank = 3
            scored_callers.append((rank, sym.rel_path, sym.lineno, sym))

    scored_callers.sort(key=lambda item: (item[0], item[1], item[2]))

    callers: List[SymbolDef] = []
    seen_keys: Set[Tuple[str, int]] = set()
    for _, _, _, sym in scored_callers:
        key = (sym.rel_path, sym.lineno)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        callers.append(sym)
        if len(callers) >= MAX_CALLERS:
            break

    return callers


def _format_numbered_lines(
    lines: Sequence[str],
    start_lineno: int,
    max_lines: Optional[int] = None,
) -> str:
    if max_lines is not None and len(lines) > max_lines:
        shown = lines[:max_lines]
        formatted = [f"{start_lineno + idx:4d} | {line}" for idx, line in enumerate(shown)]
        formatted.append(f"     | ... ({len(lines) - max_lines} more lines omitted)")
        return "\n".join(formatted)
    return "\n".join(f"{start_lineno + idx:4d} | {line}" for idx, line in enumerate(lines))


def _finalize_text(raw_text: str, max_chars: int) -> Tuple[str, bool, int]:
    """
    Redact secrets before truncating so partial tokens cannot survive a boundary cut,
    then deterministically cap at max_chars with TRUNCATION_MARKER.
    Returns (final_text, truncated, redaction_count).
    """
    redacted_text, redaction_count = redact_secrets(raw_text)
    cap = max(0, int(max_chars))
    if len(redacted_text) <= cap:
        return redacted_text, False, redaction_count

    if cap >= len(TRUNCATION_MARKER):
        cut = cap - len(TRUNCATION_MARKER)
        return redacted_text[:cut] + TRUNCATION_MARKER, True, redaction_count
    return TRUNCATION_MARKER[:cap], True, redaction_count


def _extract_non_python_header(
    lines: Sequence[str],
    rel_posix: str,
    target_line: int,
) -> Tuple[Optional[str], Optional[int]]:
    """Scan upwards from target_line to locate a nearby route/function/stage/YAML header."""
    lower = rel_posix.lower()
    is_yaml = lower.endswith((".yaml", ".yml"))
    lookback_start = max(1, target_line - HEADER_LOOKBACK_LINES)

    for lineno in range(target_line, lookback_start - 1, -1):
        line = lines[lineno - 1]
        if not line.strip() or line.lstrip().startswith(("#", "//", "/*")):
            continue

        if is_yaml:
            m_yaml = _YAML_KEY_RE.match(line)
            if m_yaml:
                return m_yaml.group(2), lineno
            continue

        for pattern, kind in _NON_PY_HEADER_PATTERNS:
            m = pattern.match(line)
            if not m:
                continue
            if kind == "route":
                method = m.group(1).upper()
                route_path = m.group(2).strip("'\"`")
                return f"{method} {route_path}", lineno
            if kind == "dockerfile":
                return m.group(1).strip(), lineno
            return m.group(1), lineno

    return None, None


def _build_python_slice(
    repo_root: Path,
    rel_posix: str,
    source: str,
    start_line: int,
    end_line: Optional[int],
    max_chars: int,
) -> Dict[str, Any]:
    lines = source.splitlines()
    total_lines = len(lines)
    if total_lines == 0:
        return _empty_slice(rel_posix)

    eff_start = max(1, min(start_line, total_lines))
    eff_end = max(eff_start, min(end_line if end_line is not None else eff_start, total_lines))

    modules = _index_repo_python_files(repo_root, rel_posix, source)
    target_mod = modules.get(rel_posix)
    target_sym = _find_target_symbol(target_mod, eff_start) if target_mod is not None else None

    if target_sym is None or target_mod is None:
        win_start = max(1, eff_start - PYTHON_FALLBACK_CONTEXT_LINES)
        win_end = min(total_lines, eff_end + PYTHON_FALLBACK_CONTEXT_LINES)
        body = _format_numbered_lines(lines[win_start - 1 : win_end], win_start)
        raw_text = f"--- TARGET {rel_posix} (L{win_start}-L{win_end}) ---\n{body}"
        final_text, truncated, redactions = _finalize_text(raw_text, max_chars)
        return {
            "file": rel_posix,
            "symbol": None,
            "slice_text": final_text,
            "callers": [],
            "callees": [],
            "decorators": [],
            "truncated": truncated,
            "redactions": redactions,
        }

    callees = _resolve_callees(target_sym, target_mod, modules)
    callers = _resolve_callers(target_sym, target_mod, modules)

    sections: List[str] = []
    target_body = _format_numbered_lines(target_sym.lines, target_sym.effective_start)
    sections.append(
        f"--- TARGET {rel_posix}:{target_sym.qualname} "
        f"(L{target_sym.effective_start}-L{target_sym.end_lineno}) ---\n{target_body}"
    )

    if target_sym.decorators:
        sections.append("--- DECORATORS ---\n" + "\n".join(target_sym.decorators))

    if callees:
        callee_blocks: List[str] = []
        for sym in callees:
            snippet = _format_numbered_lines(
                sym.lines,
                sym.effective_start,
                max_lines=MAX_SYMBOL_SNIPPET_LINES,
            )
            callee_blocks.append(
                f"# {sym.rel_path}:{sym.qualname} (L{sym.effective_start}-L{sym.end_lineno})\n{snippet}"
            )
        sections.append("--- CALLEES ---\n" + "\n\n".join(callee_blocks))

    if callers:
        caller_blocks: List[str] = []
        for sym in callers:
            snippet = _format_numbered_lines(
                sym.lines,
                sym.effective_start,
                max_lines=MAX_SYMBOL_SNIPPET_LINES,
            )
            caller_blocks.append(
                f"# {sym.rel_path}:{sym.qualname} (L{sym.effective_start}-L{sym.end_lineno})\n{snippet}"
            )
        sections.append("--- CALLERS ---\n" + "\n\n".join(caller_blocks))

    raw_text = "\n\n".join(sections)
    final_text, truncated, redactions = _finalize_text(raw_text, max_chars)
    clean_decorators = [redact_secrets(dec)[0] for dec in target_sym.decorators]

    return {
        "file": rel_posix,
        "symbol": target_sym.qualname,
        "slice_text": final_text,
        "callers": [f"{s.rel_path}:{s.qualname}" for s in callers],
        "callees": [f"{s.rel_path}:{s.qualname}" for s in callees],
        "decorators": clean_decorators,
        "truncated": truncated,
        "redactions": redactions,
    }


def _build_non_python_slice(
    rel_posix: str,
    source: str,
    start_line: int,
    end_line: Optional[int],
    max_chars: int,
) -> Dict[str, Any]:
    lines = source.splitlines()
    total_lines = len(lines)
    if total_lines == 0:
        return _empty_slice(rel_posix)

    eff_start = max(1, min(start_line, total_lines))
    eff_end = max(eff_start, min(end_line if end_line is not None else eff_start, total_lines))

    win_start = max(1, eff_start - NON_PYTHON_CONTEXT_LINES)
    win_end = min(total_lines, eff_end + NON_PYTHON_CONTEXT_LINES)

    header_symbol, header_lineno = _extract_non_python_header(lines, rel_posix, eff_start)

    target_label = (
        f"{rel_posix}:{header_symbol}" if header_symbol else rel_posix
    )
    body_parts: List[str] = []
    if header_lineno is not None and header_lineno < win_start:
        body_parts.append(f"{header_lineno:4d} | {lines[header_lineno - 1]}")
        body_parts.append("     | ...")
    body_parts.append(_format_numbered_lines(lines[win_start - 1 : win_end], win_start))

    raw_text = (
        f"--- TARGET {target_label} (L{win_start}-L{win_end}) ---\n"
        + "\n".join(body_parts)
    )
    final_text, truncated, redactions = _finalize_text(raw_text, max_chars)

    return {
        "file": rel_posix,
        "symbol": header_symbol,
        "slice_text": final_text,
        "callers": [],
        "callees": [],
        "decorators": [],
        "truncated": truncated,
        "redactions": redactions,
    }


def extract_code_slice(
    repo_dir: Path,
    file_path: str,
    start_line: int,
    end_line: int | None = None,
    max_chars: int = 6000,
) -> Dict[str, Any]:
    """
    Extract a bounded, secret-redacted code context slice for a target line range.

    - Rejects path traversal outside repo_dir, symlinks, denied paths, missing files,
      and files larger than 512,000 bytes.
    - For Python (.py) files, resolves the innermost containing FunctionDef /
      AsyncFunctionDef / ClassDef (falling back to +-20 lines at module level),
      its decorators, up to 3 1-hop callees, and up to 3 1-hop callers across repo .py files.
    - For non-Python files, extracts +-25 context lines plus any nearby enclosing
      route/function/stage header.
    """
    validated = _validate_and_resolve_file(repo_dir, file_path)
    if validated is None:
        return _empty_slice(str(file_path))

    resolved_path, rel_posix = validated
    source = _safe_read_text(resolved_path)
    if source is None:
        return _empty_slice(rel_posix)

    repo_root = Path(repo_dir).resolve(strict=True)
    if rel_posix.lower().endswith(".py"):
        return _build_python_slice(
            repo_root=repo_root,
            rel_posix=rel_posix,
            source=source,
            start_line=start_line,
            end_line=end_line,
            max_chars=max_chars,
        )

    return _build_non_python_slice(
        rel_posix=rel_posix,
        source=source,
        start_line=start_line,
        end_line=end_line,
        max_chars=max_chars,
    )


def _parse_unified_diff_hunks(diff_text: str, max_hunks: int = MAX_DIFF_HUNKS) -> List[Tuple[str, int, int]]:
    """Parse `+++ b/...` and `@@ -a,b +c,d @@` headers into (rel_path, start_line, end_line)."""
    hunks: List[Tuple[str, int, int]] = []
    current_file: Optional[str] = None

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            raw_target = line[4:].split("\t", 1)[0].strip()
            if len(raw_target) >= 2 and raw_target[0] == '"' and raw_target[-1] == '"':
                raw_target = raw_target[1:-1]
            if raw_target == "/dev/null":
                current_file = None
                continue
            if raw_target.startswith("b/"):
                raw_target = raw_target[2:]
            current_file = raw_target or None
            continue

        if current_file is None:
            continue

        match = _HUNK_RE.match(line)
        if not match:
            continue

        start = max(1, int(match.group(1)))
        count = int(match.group(2)) if match.group(2) is not None else 1
        end = start if count <= 1 else start + count - 1
        hunks.append((current_file, start, end))
        if len(hunks) >= max_hunks:
            break

    return hunks


def extract_diff_slices(
    repo_dir: Path,
    diff_text: str,
    max_chars: int = 8000,
) -> str:
    """
    Parse unified diff headers (`+++ b/` and `@@ -a,b +c,d @@`), extract code slices
    for up to 5 hunks, combine with file/line headers, cap at max_chars, and redact secrets.
    """
    if not diff_text or not diff_text.strip():
        return ""

    hunks = _parse_unified_diff_hunks(diff_text, max_hunks=MAX_DIFF_HUNKS)
    if not hunks:
        return ""

    per_hunk_cap = max(500, min(6000, max_chars))
    blocks: List[str] = []

    for rel_file, start_line, end_line in hunks:
        result = extract_code_slice(
            repo_dir=repo_dir,
            file_path=rel_file,
            start_line=start_line,
            end_line=end_line,
            max_chars=per_hunk_cap,
        )
        slice_body = result.get("slice_text", "")
        if not slice_body:
            continue
        header = f"=== DIFF SLICE: {result['file']} (L{start_line}-L{end_line}) ==="
        blocks.append(f"{header}\n{slice_body}")

    if not blocks:
        return ""

    combined = "\n\n".join(blocks)
    final_text, _, _ = _finalize_text(combined, max_chars)
    return final_text
