"""Fail-open, non-blocking Langfuse batch ingestion tracer for Mantis Security Agent.

Sends redacted LLM prompts/outputs, model names, token counts and latencies to
Langfuse's public ``POST /api/public/ingestion`` endpoint on a daemon thread using
``httpx`` (already a core Mantis dependency). All payloads pass through Mantis's
secret redactor before egress. Completely inert when credentials are unset.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import logging
import os
import threading
from typing import Any, Dict, Optional
import uuid

import httpx

from .egress import redact_secrets

logger = logging.getLogger(__name__)

_MAX_FIELD_CHARS = 50_000


def _clip(text: str) -> str:
    if len(text) <= _MAX_FIELD_CHARS:
        return text
    return f"{text[:_MAX_FIELD_CHARS]}...[truncated {len(text) - _MAX_FIELD_CHARS} chars]"


def _resolve_config(provider_config: Optional[Dict[str, Any]] = None) -> Optional[tuple[str, str, str, str]]:
    cfg = (provider_config or {}).get("langfuse") if isinstance(provider_config, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    base_url = str(cfg.get("base_url") or os.environ.get("LANGFUSE_BASE_URL") or "").strip().rstrip("/")
    public_key = str(cfg.get("public_key") or os.environ.get("LANGFUSE_PUBLIC_KEY") or "").strip()
    secret_key = str(cfg.get("secret_key") or os.environ.get("LANGFUSE_SECRET_KEY") or "").strip()
    environment = str(cfg.get("environment") or os.environ.get("LANGFUSE_ENVIRONMENT") or "mantis").strip()
    if not (base_url and public_key and secret_key):
        return None
    return base_url, public_key, secret_key, environment


def build_ingestion_payload(
    *,
    provider: str,
    model: str,
    model_role: str,
    system_instruction: str,
    prompt: str,
    output_text: Optional[str],
    tokens_in: int,
    tokens_out: int,
    duration_ms: int,
    started_at: datetime,
    ended_at: datetime,
    environment: str = "mantis",
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a secret-redacted Langfuse batch ingestion payload."""
    redacted_system, _ = redact_secrets(system_instruction or "")
    redacted_prompt, _ = redact_secrets(prompt or "")
    redacted_output: Optional[str] = None
    if output_text is not None:
        redacted_output, _ = redact_secrets(output_text)
        redacted_output = _clip(redacted_output)

    messages = []
    if redacted_system:
        messages.append({"role": "system", "content": _clip(redacted_system)})
    messages.append({"role": "user", "content": _clip(redacted_prompt)})

    trace_id = str(uuid.uuid4())
    gen_id = str(uuid.uuid4())
    start_iso = started_at.astimezone(timezone.utc).isoformat()
    end_iso = ended_at.astimezone(timezone.utc).isoformat()
    name = f"mantis.{model_role or 'llm'}"

    metadata: Dict[str, Any] = {
        "source": "mantis-security-agent",
        "provider": provider,
        "model_role": model_role,
        "duration_ms": duration_ms,
    }
    if error:
        metadata["error"] = error

    gen_body: Dict[str, Any] = {
        "id": gen_id,
        "traceId": trace_id,
        "name": name,
        "environment": environment,
        "startTime": start_iso,
        "endTime": end_iso,
        "model": model,
        "input": messages,
        "output": redacted_output,
        "metadata": metadata,
        "usageDetails": {
            "input": max(int(tokens_in), 0),
            "output": max(int(tokens_out), 0),
        },
    }
    if error:
        gen_body["level"] = "ERROR"
        gen_body["statusMessage"] = error[:200]

    return {
        "batch": [
            {
                "id": str(uuid.uuid4()),
                "timestamp": start_iso,
                "type": "trace-create",
                "body": {
                    "id": trace_id,
                    "timestamp": start_iso,
                    "name": name,
                    "environment": environment,
                    "tags": ["mantis", f"role:{model_role or 'llm'}", f"provider:{provider or 'unknown'}"],
                    "input": messages,
                    "output": redacted_output,
                    "metadata": metadata,
                },
            },
            {
                "id": str(uuid.uuid4()),
                "timestamp": end_iso,
                "type": "generation-create",
                "body": gen_body,
            },
        ]
    }


def _send_batch(url: str, auth_header: str, payload: Dict[str, Any]) -> None:
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(
                url,
                headers={"Authorization": auth_header, "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code >= 400:
                logger.debug("Mantis Langfuse ingestion returned HTTP %d", resp.status_code)
    except Exception as exc:  # fail-open: never block security audits
        logger.debug("Mantis Langfuse ingestion failed: %s", exc)


def record_llm_generation(
    *,
    provider_config: Optional[Dict[str, Any]],
    provider: str,
    model: str,
    model_role: str,
    system_instruction: str,
    prompt: str,
    output_text: Optional[str],
    tokens_in: int,
    tokens_out: int,
    duration_ms: int,
    started_at: datetime,
    ended_at: datetime,
    error: Optional[str] = None,
    async_send: bool = True,
) -> bool:
    """Emit a Mantis LLM call to Langfuse if configured. Returns True when scheduled/sent."""
    resolved = _resolve_config(provider_config)
    if resolved is None:
        return False
    base_url, public_key, secret_key, environment = resolved
    payload = build_ingestion_payload(
        provider=provider,
        model=model,
        model_role=model_role,
        system_instruction=system_instruction,
        prompt=prompt,
        output_text=output_text,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        duration_ms=duration_ms,
        started_at=started_at,
        ended_at=ended_at,
        environment=environment,
        error=error,
    )
    token = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
    url = f"{base_url}/api/public/ingestion"
    auth_header = f"Basic {token}"
    if async_send:
        threading.Thread(target=_send_batch, args=(url, auth_header, payload), daemon=True).start()
    else:
        _send_batch(url, auth_header, payload)
    return True
