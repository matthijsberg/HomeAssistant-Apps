"""Async REST client for Open WebUI v0.14.x admin reconciliation."""

from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from typing import Any

import aiohttp

log = logging.getLogger(__name__)


def _write_secret_file(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_secret_file(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


class OpenWebUIClient:
    """Thin typed client for Open WebUI's official admin REST endpoints."""

    def __init__(
        self,
        base_url: str,
        *,
        data_dir: Path,
        timeout_seconds: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.data_dir = data_dir
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._token: str = ""
        self._sync_key_file = data_dir / ".sync_api_key"
        self._service_pw_file = data_dir / ".service_admin_password"
        self._bootstrap_pw_file = data_dir / ".bootstrap_admin_password"

    @property
    def token(self) -> str:
        return self._token

    def _headers(self, token: str | None = None) -> dict[str, str]:
        tok = token if token is not None else self._token
        headers = {"Content-Type": "application/json"}
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        return headers

    def _resolve_service_password(self) -> str:
        existing = _read_secret_file(self._service_pw_file)
        if existing:
            return existing
        generated = secrets.token_urlsafe(32)
        _write_secret_file(self._service_pw_file, generated)
        log.info("Generated private Open WebUI sync service password at %s (0600)", self._service_pw_file)
        return generated

    def resolve_primary_admin_password(self, configured_password: str) -> str:
        """Resolve initial password for the primary human HA admin (independent of service admin)."""
        if configured_password:
            return configured_password
        existing = _read_secret_file(self._bootstrap_pw_file)
        if existing:
            return existing
        generated = secrets.token_urlsafe(24)
        _write_secret_file(self._bootstrap_pw_file, generated)
        log.warning(
            "No admin_password configured; generated initial human admin password at %s (0600)",
            self._bootstrap_pw_file,
        )
        return generated

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | list[Any] | None = None,
        bearer: str | None = None,
        authenticated: bool = True,
        expected_statuses: tuple[int, ...] = (200,),
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._headers(bearer) if authenticated else {"Content-Type": "application/json"}
        async with aiohttp.ClientSession(timeout=self.timeout) as session:
            async with session.request(
                method,
                url,
                headers=headers,
                json=json_body,
            ) as resp:
                if resp.status not in expected_statuses:
                    body = await resp.text()
                    raise RuntimeError(
                        f"Open WebUI {method} {path} failed (HTTP {resp.status}): {body[:300]}"
                    )
                if resp.content_type == "application/json":
                    return await resp.json()
                return await resp.text()

    async def ensure_service_admin_auth(
        self,
        *,
        service_name: str,
        service_email: str,
    ) -> str:
        """Authenticate as the dedicated internal service admin (first Open WebUI user)."""
        # 1. Try persisted admin API key first (survives restarts and human password changes).
        # Open WebUI v0.14.x restricts GET /api/v1/auths/ to human sessions, so validate
        # against the admin-only GET /api/v1/users/all endpoint instead.
        saved_key = _read_secret_file(self._sync_key_file)
        if saved_key:
            try:
                res = await self._request("GET", "/api/v1/users/all", bearer=saved_key)
                if isinstance(res, list) or (isinstance(res, dict) and isinstance(res.get("users"), list)):
                    self._token = saved_key
                    return saved_key
            except Exception as exc:
                log.warning("Persisted Open WebUI sync API key rejected (%s); re-authenticating", exc)

        password = self._resolve_service_password()
        email_lower = service_email.lower()

        # 2. Try signin as dedicated service admin
        session_jwt = ""
        try:
            res = await self._request(
                "POST",
                "/api/v1/auths/signin",
                json_body={"email": email_lower, "password": password},
                authenticated=False,
            )
            if isinstance(res, dict) and res.get("token"):
                if res.get("role") != "admin":
                    raise RuntimeError(
                        f"Open WebUI service account {email_lower} is not an admin "
                        f"(role={res.get('role')!r})"
                    )
                session_jwt = str(res["token"])
                log.info("Authenticated with Open WebUI via service admin signin (%s)", email_lower)
        except RuntimeError as exc:
            if "is not an admin" in str(exc):
                raise
            session_jwt = ""
        except Exception:
            session_jwt = ""

        # 3. Fresh DB: bootstrap dedicated service admin as Open WebUI's protected first user
        if not session_jwt:
            try:
                res = await self._request(
                    "POST",
                    "/api/v1/auths/signup",
                    json_body={
                        "name": service_name,
                        "email": email_lower,
                        "password": password,
                        "profile_image_url": "/user.png",
                    },
                    authenticated=False,
                )
            except RuntimeError as exc:
                if "HTTP 403" in str(exc):
                    raise RuntimeError(
                        f"Open WebUI refused service signup for {email_lower} (HTTP 403): "
                        "the database already contains users not bootstrapped by this sync service. "
                        f"Restore {self._service_pw_file}, or have an admin create/promote "
                        f"{email_lower} with matching credentials."
                    ) from exc
                raise
            if not isinstance(res, dict) or not res.get("token"):
                raise RuntimeError("Open WebUI service admin signup did not return a token")
            if res.get("role") != "admin":
                raise RuntimeError(
                    f"Initial service signup for {email_lower} did not receive admin role "
                    f"(role={res.get('role')!r})"
                )
            session_jwt = str(res["token"])
            log.info("Bootstrapped dedicated Open WebUI service admin account (%s)", email_lower)

        # 4. Mint durable service admin API key
        try:
            key_res = await self._request("POST", "/api/v1/auths/api_key", bearer=session_jwt)
            api_key = str((key_res or {}).get("api_key") or "").strip()
            if api_key:
                _write_secret_file(self._sync_key_file, api_key)
                self._token = api_key
                log.info("Persisted durable Open WebUI sync API key (0600)")
                return api_key
        except Exception as exc:
            log.warning("Could not mint durable Open WebUI API key (%s); using session token", exc)

        self._token = session_jwt
        return session_jwt

    async def get_openai_config(self) -> dict[str, Any]:
        res = await self._request("GET", "/openai/config")
        if (
            not isinstance(res, dict)
            or not isinstance(res.get("ENABLE_OPENAI_API"), bool)
            or not isinstance(res.get("OPENAI_API_BASE_URLS"), list)
            or not isinstance(res.get("OPENAI_API_KEYS"), list)
            or not isinstance(res.get("OPENAI_API_CONFIGS"), dict)
        ):
            raise RuntimeError("Unexpected /openai/config response shape")
        return res

    async def update_openai_config(
        self,
        *,
        enable_openai_api: bool,
        api_base_urls: list[str],
        api_keys: list[str],
        api_configs: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/openai/config/update",
            json_body={
                "ENABLE_OPENAI_API": enable_openai_api,
                "OPENAI_API_BASE_URLS": api_base_urls,
                "OPENAI_API_KEYS": api_keys,
                "OPENAI_API_CONFIGS": api_configs,
            },
        )

    async def list_users(self) -> list[dict[str, Any]]:
        res = await self._request("GET", "/api/v1/users/all")
        if isinstance(res, dict) and isinstance(res.get("users"), list):
            return res["users"]
        if isinstance(res, list):
            return res
        raise RuntimeError(f"Unexpected /api/v1/users/all response shape: {type(res).__name__}")

    async def add_user(
        self,
        *,
        name: str,
        email: str,
        password: str,
        role: str,
    ) -> dict[str, Any]:
        res = await self._request(
            "POST",
            "/api/v1/auths/add",
            json_body={
                "name": name,
                "email": email.lower(),
                "password": password,
                "profile_image_url": "/user.png",
                "role": role,
            },
        )
        if not isinstance(res, dict) or not res.get("id"):
            raise RuntimeError("Unexpected /api/v1/auths/add response shape")
        return res

    async def update_user(
        self,
        user_id: str,
        *,
        name: str,
        email: str,
        role: str,
        profile_image_url: str = "/user.png",
    ) -> dict[str, Any]:
        res = await self._request(
            "POST",
            f"/api/v1/users/{user_id}/update",
            json_body={
                "role": role,
                "name": name,
                "email": email.lower(),
                "profile_image_url": profile_image_url,
            },
        )
        if not isinstance(res, dict):
            raise RuntimeError(f"Unexpected /api/v1/users/{user_id}/update response shape")
        return res

    async def list_groups(self) -> list[dict[str, Any]]:
        res = await self._request("GET", "/api/v1/groups/")
        if isinstance(res, list):
            return res
        if isinstance(res, dict) and isinstance(res.get("items"), list):
            return res["items"]
        raise RuntimeError(f"Unexpected /api/v1/groups/ response shape: {type(res).__name__}")

    async def create_group(
        self,
        *,
        name: str,
        description: str,
        default_models: list[str],
    ) -> dict[str, Any]:
        res = await self._request(
            "POST",
            "/api/v1/groups/create",
            json_body={
                "name": name,
                "description": description,
                "data": {"config": {"default_models": default_models}},
            },
        )
        if not isinstance(res, dict) or not res.get("id"):
            raise RuntimeError("Unexpected /api/v1/groups/create response shape")
        return res

    async def update_group(
        self,
        group_id: str,
        *,
        name: str,
        description: str,
        default_models: list[str],
    ) -> dict[str, Any]:
        res = await self._request(
            "POST",
            f"/api/v1/groups/id/{group_id}/update",
            json_body={
                "name": name,
                "description": description,
                "data": {"config": {"default_models": default_models}},
            },
        )
        if not isinstance(res, dict) or not res.get("id"):
            raise RuntimeError(f"Unexpected /api/v1/groups/id/{group_id}/update response shape")
        return res

    async def get_group_users(self, group_id: str) -> list[dict[str, Any]]:
        res = await self._request("POST", f"/api/v1/groups/id/{group_id}/users")
        if not isinstance(res, list):
            raise RuntimeError(f"Unexpected /api/v1/groups/id/{group_id}/users response shape")
        return res

    async def add_group_users(self, group_id: str, user_ids: list[str]) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/api/v1/groups/id/{group_id}/users/add",
            json_body={"user_ids": user_ids},
        )

    async def remove_group_users(self, group_id: str, user_ids: list[str]) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/api/v1/groups/id/{group_id}/users/remove",
            json_body={"user_ids": user_ids},
        )

    async def update_model_access(
        self,
        *,
        model_id: str,
        name: str,
        group_id: str,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/models/model/access/update",
            json_body={
                "id": model_id,
                "name": name,
                "access_grants": [
                    {
                        "principal_type": "group",
                        "principal_id": group_id,
                        "permission": "read",
                    }
                ],
            },
        )
