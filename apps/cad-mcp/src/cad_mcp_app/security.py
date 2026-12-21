"""Security guardrails: workspace path jailing, read-only policy, and pure ASGI Bearer auth."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

from .config import PathAlias


class PathSecurityError(ValueError):
    """Raised when a requested path escapes allowed workspace roots."""


class ReadOnlyPolicyError(PermissionError):
    """Raised when a file-writing operation is attempted while read_only=True."""


def _dedupe_realpath(paths: list[Path]) -> list[Path]:
    resolved: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        real = Path(os.path.realpath(str(p)))
        key = str(real)
        if key not in seen:
            seen.add(key)
            resolved.append(real)
    return resolved


class WorkspacePathGuard:
    """Resolves aliases and jails read/write file arguments within distinct allowed roots."""

    def __init__(
        self,
        workspace_root: Path,
        allowed_write_roots: list[Path],
        allowed_read_roots: list[Path] | None = None,
        path_aliases: list[PathAlias] | None = None,
        read_only: bool = False,
    ) -> None:
        self.workspace_root = Path(os.path.realpath(str(workspace_root)))
        self.allowed_write_roots = _dedupe_realpath([workspace_root, *allowed_write_roots])
        # Preserve EVERY explicitly configured read-only root (even if it matches or overlaps a write root)
        self.explicit_read_only_roots = _dedupe_realpath(list(allowed_read_roots or []))
        self.allowed_read_roots = _dedupe_realpath(
            [*self.allowed_write_roots, *self.explicit_read_only_roots]
        )
        # Longest-prefix-first matching prevents shorter aliases shadowing nested ones
        self.path_aliases = sorted(
            path_aliases or [],
            key=lambda a: len(a.from_prefix.rstrip("/")),
            reverse=True,
        )
        self.read_only = read_only

    def _apply_alias(self, raw_path: str) -> str:
        normalized = raw_path.strip()
        for alias in self.path_aliases:
            src = alias.from_prefix.rstrip("/")
            dst = alias.to_prefix.rstrip("/")
            if not src:
                continue
            if normalized == src:
                return dst
            if normalized.startswith(src + "/"):
                return dst + normalized[len(src) :]
        return normalized

    def _resolve_candidate(self, raw_path: str) -> Path:
        if not raw_path or not raw_path.strip():
            raise PathSecurityError("Empty path is not allowed.")
        if "\x00" in raw_path:
            raise PathSecurityError("Null byte in path is not allowed.")

        rewritten = self._apply_alias(raw_path)
        candidate = Path(rewritten)
        if not candidate.is_absolute():
            candidate = self.workspace_root / candidate
        return Path(os.path.realpath(str(candidate)))

    @staticmethod
    def _is_under_any(resolved: Path, roots: list[Path]) -> bool:
        for root in roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def is_readable_path(self, resolved: Path) -> bool:
        """Return True iff an already-resolved path sits inside allowed_read_roots."""
        return self._is_under_any(resolved, self.allowed_read_roots)

    def resolve_input(self, raw_path: str) -> Path:
        """Resolve an input path and verify it resides inside allowed_read_roots."""
        resolved = self._resolve_candidate(raw_path)
        if self._is_under_any(resolved, self.allowed_read_roots):
            return resolved
        allowed_str = ", ".join(str(r) for r in self.allowed_read_roots)
        raise PathSecurityError(
            f"Read access denied: '{raw_path}' resolves to '{resolved}', "
            f"which is outside allowed read roots ({allowed_str})."
        )

    @staticmethod
    def _deepest_matching_root(resolved: Path, roots: list[Path]) -> Path | None:
        best: Path | None = None
        for root in roots:
            try:
                resolved.relative_to(root)
            except ValueError:
                continue
            if best is None or len(root.parts) > len(best.parts):
                best = root
        return best

    def assert_resolved_writable(self, resolved: Path, raw_label: str = "") -> Path:
        """Verify read_only=False and an already-resolved OS path is writable under root specificity."""
        if self.read_only:
            raise ReadOnlyPolicyError(
                "File write blocked because CAD Headless MCP is running in read_only mode. "
                "Set 'read_only: false' in add-on options to enable file exports."
            )
        best_write = self._deepest_matching_root(resolved, self.allowed_write_roots)
        best_ro = self._deepest_matching_root(resolved, self.explicit_read_only_roots)
        label = raw_label or str(resolved)

        # Most specific root wins; on equal depth (identical canonical root), read-only wins (fail-closed)
        if best_ro is not None and (
            best_write is None or len(best_ro.parts) >= len(best_write.parts)
        ):
            ro_str = ", ".join(str(r) for r in self.explicit_read_only_roots)
            raise PathSecurityError(
                f"Write access denied: '{label}' resolves to '{resolved}', "
                f"which is inside read-only roots ({ro_str})."
            )
        if best_write is not None:
            return resolved
        allowed_str = ", ".join(str(r) for r in self.allowed_write_roots)
        raise PathSecurityError(
            f"Write access denied: '{label}' resolves to '{resolved}', "
            f"which is outside allowed write roots ({allowed_str})."
        )

    def resolve_output(self, raw_path: str) -> Path:
        """Resolve an output path and verify read_only=False and most-specific root allows writes."""
        if self.read_only:
            raise ReadOnlyPolicyError(
                "File write blocked because CAD Headless MCP is running in read_only mode. "
                "Set 'read_only: false' in add-on options to enable file exports."
            )
        resolved = self._resolve_candidate(raw_path)
        return self.assert_resolved_writable(resolved, raw_label=raw_path)

    def to_policy_dict(self) -> dict[str, Any]:
        """Serialize guard rules for cross-process worker inheritance."""
        return {
            "workspace_root": str(self.workspace_root),
            "allowed_write_roots": [str(p) for p in self.allowed_write_roots],
            "allowed_read_roots": [str(p) for p in self.explicit_read_only_roots],
            "path_aliases": [
                {"from": a.from_prefix, "to": a.to_prefix} for a in self.path_aliases
            ],
            "read_only": self.read_only,
        }

    @classmethod
    def from_policy_dict(cls, data: dict[str, Any]) -> WorkspacePathGuard:
        """Reconstruct a WorkspacePathGuard from a serialized policy dict."""
        aliases = [PathAlias.model_validate(item) for item in data.get("path_aliases", [])]
        return cls(
            workspace_root=Path(data["workspace_root"]),
            allowed_write_roots=[Path(p) for p in data.get("allowed_write_roots", [])],
            allowed_read_roots=[Path(p) for p in data.get("allowed_read_roots", [])],
            path_aliases=aliases,
            read_only=bool(data.get("read_only", False)),
        )


async def _send_json(
    send: Callable[[dict[str, Any]], Awaitable[None]],
    status: int,
    payload: dict[str, Any],
) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def _extract_authorization_bytes(scope: MutableMapping[str, Any]) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key.lower() == b"authorization":
            return bytes(value)
    return None


class CadMcpGatewayApp:
    """Pure ASGI gateway adding unauthenticated GET /health and constant-time Bearer auth.

    Deliberately implemented as raw ASGI (not Starlette BaseHTTPMiddleware) so
    Streamable HTTP responses are never buffered, lifespan events pass cleanly to
    the MCP session manager, and contextvars propagate intact into build123d-mcp's
    CadSessionMiddleware.
    """

    def __init__(
        self,
        mcp_app: Any,
        bearer_token: str,
        health_provider: Callable[[], Awaitable[dict[str, Any]]],
        allow_no_auth: bool = False,
    ) -> None:
        clean_token = bearer_token.strip()
        if not clean_token and not allow_no_auth:
            raise ValueError(
                "Bearer token must be non-empty unless allow_no_auth=True is explicitly enabled."
            )
        self._mcp_app = mcp_app
        self._token_bytes: bytes | None = clean_token.encode("utf-8") if clean_token else None
        self._health_provider = health_provider

    async def __call__(self, scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await self._mcp_app(scope, receive, send)
            return
        if scope_type == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope_type != "http":
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        if path == "/health" and method == "GET":
            payload = await self._health_provider()
            await _send_json(send, 200, payload)
            return

        if self._token_bytes is not None:
            auth_raw = _extract_authorization_bytes(scope)
            if not auth_raw:
                await _send_json(
                    send,
                    401,
                    {"error": "unauthorized", "detail": "Missing Authorization header"},
                )
                return

            parts = auth_raw.split(None, 1)
            if len(parts) != 2 or parts[0].lower() != b"bearer":
                await _send_json(
                    send,
                    401,
                    {"error": "unauthorized", "detail": "Invalid Authorization header format"},
                )
                return

            # Compare raw UTF-8 bytes so non-ASCII header bytes return 403 rather than TypeError/500
            if not secrets.compare_digest(parts[1].strip(), self._token_bytes):
                await _send_json(
                    send,
                    403,
                    {"error": "forbidden", "detail": "Invalid bearer token"},
                )
                return

        await self._mcp_app(scope, receive, send)
