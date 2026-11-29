"""Unit tests for Mantis Security Agent's fail-open Langfuse tracer."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from harness.langfuse_tracer import build_ingestion_payload, record_llm_generation


def test_build_ingestion_payload_redacts_secrets_and_formats_batch():
    started = datetime(2026, 11, 29, 15, 0, 0, tzinfo=timezone.utc)
    ended = datetime(2026, 11, 29, 15, 0, 1, tzinfo=timezone.utc)
    secret_val = "ghp_" + ("A" * 40)
    payload = build_ingestion_payload(
        provider="gemini",
        model="gemini-4-argon",
        model_role="diff_review",
        system_instruction="You are Mantis.",
        prompt=f"Check token {secret_val}",
        output_text='{"verdict":"CLEAN"}',
        tokens_in=300,
        tokens_out=45,
        duration_ms=1000,
        started_at=started,
        ended_at=ended,
    )
    assert [ev["type"] for ev in payload["batch"]] == ["trace-create", "generation-create"]
    trace_body = payload["batch"][0]["body"]
    gen_body = payload["batch"][1]["body"]
    assert trace_body["environment"] == "mantis"
    assert trace_body["name"] == "mantis.diff_review"
    assert trace_body["tags"] == ["mantis", "role:diff_review", "provider:gemini"]
    assert secret_val not in str(payload)
    assert gen_body["model"] == "gemini-4-argon"
    assert gen_body["usageDetails"] == {"input": 300, "output": 45}


def test_record_llm_generation_noop_without_credentials(monkeypatch):
    for key in ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(key, raising=False)
    now = datetime(2026, 11, 29, 15, 0, 0, tzinfo=timezone.utc)
    sent = record_llm_generation(
        provider_config={},
        provider="gemini",
        model="gemini-4-argon",
        model_role="triage",
        system_instruction="sys",
        prompt="hello",
        output_text="ok",
        tokens_in=10,
        tokens_out=5,
        duration_ms=50,
        started_at=now,
        ended_at=now,
        async_send=False,
    )
    assert sent is False


def test_record_llm_generation_posts_when_configured(monkeypatch):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://local-langfuse:8099")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-mantis")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-mantis")
    now = datetime(2026, 11, 29, 15, 0, 0, tzinfo=timezone.utc)
    captured = {}

    def fake_send(url, auth_header, payload):
        captured["url"] = url
        captured["auth_header"] = auth_header
        captured["payload"] = payload

    with patch("harness.langfuse_tracer._send_batch", side_effect=fake_send):
        sent = record_llm_generation(
            provider_config={},
            provider="gemini",
            model="gemini-4-argon",
            model_role="diff_review",
            system_instruction="sys",
            prompt="diff",
            output_text="ok",
            tokens_in=20,
            tokens_out=10,
            duration_ms=100,
            started_at=now,
            ended_at=now,
            async_send=False,
        )
    assert sent is True
    assert captured["url"] == "http://local-langfuse:8099/api/public/ingestion"
    assert captured["auth_header"].startswith("Basic ")
