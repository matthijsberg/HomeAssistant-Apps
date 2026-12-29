import os
import json
from datetime import datetime, timezone
import httpx
from pathlib import Path
from typing import Dict, Any, List, Optional

from .egress import redact_secrets
from .langfuse_tracer import record_llm_generation
from scanners.semgrep_runner import run_semgrep
from scanners.gitleaks_runner import run_gitleaks
from scanners.shellcheck_runner import run_shellcheck
from scanners.hadolint_runner import run_hadolint
from scanners.trivy_runner import run_trivy
from surface.extractor import build_deployment_manifest


def _dispatch_llm(
    prompt: str,
    system_instruction: str,
    provider_config: Dict[str, Any],
    timeout: int = 60,
    max_tokens: int = 8192,
) -> Dict[str, Any]:
    provider = provider_config.get("provider", "gemini")
    model = provider_config.get("model", "gemini-2.5-flash")
    api_key = provider_config.get("api_key", "")
    base_url = provider_config.get("base_url", "")

    # Ollama endpoint
    if provider == "ollama":
        url = f"{base_url.rstrip('/')}/api/generate"
        effective_timeout = max(int(timeout), 240)
        payload = {
            "model": model,
            "prompt": prompt,
            "system": system_instruction,
            "stream": False,
            "think": bool(provider_config.get("think", False)),
            "options": {
                "temperature": 0.1,
                "num_predict": max_tokens,
            },
        }
        with httpx.Client(timeout=effective_timeout) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return {
                "text": data.get("response", ""),
                "tokens_in": data.get("prompt_eval_count", 0),
                "tokens_out": data.get("eval_count", 0),
            }

    # Gemini native REST endpoint
    if provider == "gemini":
        # SEC-07: Pass API key via header to prevent credential leaks in URL exceptions
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": max_tokens},
        }
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            text = ""
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts)
            usage = data.get("usageMetadata", {})
            return {
                "text": text,
                "tokens_in": usage.get("promptTokenCount", 0),
                "tokens_out": usage.get("candidatesTokenCount", 0),
            }

    # Anthropic Messages API
    if provider == "anthropic":
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "system": system_instruction,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.1,
        }
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("content", [])
            text = "".join(c.get("text", "") for c in content if c.get("type") == "text")
            usage = data.get("usage", {})
            return {
                "text": text,
                "tokens_in": usage.get("input_tokens", 0),
                "tokens_out": usage.get("output_tokens", 0),
            }

    # OpenAI / OpenRouter / OpenAI-compatible endpoint
    if provider == "openrouter" and not base_url:
        base_url = "https://openrouter.ai/api/v1"

    endpoint = f"{base_url.rstrip('/')}/chat/completions" if base_url else "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices", [])
        text = choices[0].get("message", {}).get("content", "") if choices else ""
        usage = data.get("usage", {})
        return {
            "text": text,
            "tokens_in": usage.get("prompt_tokens", 0),
            "tokens_out": usage.get("completion_tokens", 0),
        }


def call_llm(
    prompt: str,
    system_instruction: str,
    provider_config: Dict[str, Any],
    model_role: str = "triage",
    timeout: int = 60,
    max_tokens: int = 8192,
) -> Dict[str, Any]:
    """
    Invoke configured LLM provider (Gemini, Anthropic, OpenAI, Ollama, or OpenAI-compatible)
    and asynchronously emit a secret-redacted Langfuse trace when configured.
    Returns {"text": ..., "tokens_in": ..., "tokens_out": ...}
    """
    provider = provider_config.get("provider", "gemini")
    model = provider_config.get("model", "gemini-2.5-flash")
    started_at = datetime.now(timezone.utc)
    try:
        result = _dispatch_llm(
            prompt,
            system_instruction,
            provider_config,
            timeout=timeout,
            max_tokens=max_tokens,
        )
    except Exception as exc:
        ended_at = datetime.now(timezone.utc)
        record_llm_generation(
            provider_config=provider_config,
            provider=provider,
            model=model,
            model_role=model_role,
            system_instruction=system_instruction,
            prompt=prompt,
            output_text=None,
            tokens_in=0,
            tokens_out=0,
            duration_ms=int((ended_at - started_at).total_seconds() * 1000),
            started_at=started_at,
            ended_at=ended_at,
            error=f"{type(exc).__name__}",
        )
        raise
    ended_at = datetime.now(timezone.utc)
    record_llm_generation(
        provider_config=provider_config,
        provider=provider,
        model=model,
        model_role=model_role,
        system_instruction=system_instruction,
        prompt=prompt,
        output_text=result.get("text", ""),
        tokens_in=int(result.get("tokens_in", 0) or 0),
        tokens_out=int(result.get("tokens_out", 0) or 0),
        duration_ms=int((ended_at - started_at).total_seconds() * 1000),
        started_at=started_at,
        ended_at=ended_at,
    )
    return result


def run_deterministic_prepass(
    target_dir: Path,
    trivy_enabled: bool = True,
    trivy_offline: bool = False,
) -> Dict[str, Any]:
    """
    Run static scanners and surface extractor without LLM calls.
    Returns prepass results bundle.
    """
    manifest = build_deployment_manifest(target_dir)
    custom_rules = Path(__file__).parent.parent / "rules"
    semgrep_leads = run_semgrep(target_dir, custom_rules_dir=custom_rules)
    gitleaks_leads = run_gitleaks(target_dir)
    shellcheck_leads = run_shellcheck(target_dir)
    hadolint_leads = run_hadolint(target_dir)
    trivy_leads = run_trivy(target_dir, offline=trivy_offline) if trivy_enabled else []

    all_leads = []
    all_leads.extend(semgrep_leads)
    all_leads.extend(gitleaks_leads)
    all_leads.extend(shellcheck_leads)
    all_leads.extend(hadolint_leads)
    all_leads.extend(trivy_leads)

    return {
        "manifest": manifest,
        "leads": all_leads,
        "scanner_counts": {
            "semgrep": len(semgrep_leads),
            "gitleaks": len(gitleaks_leads),
            "shellcheck": len(shellcheck_leads),
            "hadolint": len(hadolint_leads),
            "trivy": len(trivy_leads),
            "cross_artifact_risks": len(manifest.get("cross_artifact_risks", [])),
        },
    }


def synthesize_patch_check(repo_dir: Path, target_file: str, patch_diff: str) -> str:
    """
    Verify if a proposed unified diff applies cleanly using git apply --check.
    Returns: 'proposed_applies_cleanly' | 'proposed_conflicts' | 'none'
    """
    if not patch_diff or not patch_diff.strip():
        return "none"

    try:
        import subprocess
        res = subprocess.run(
            [
                "git",
                "-c", "core.fsmonitor=false",
                "-c", "core.hooksPath=/dev/null",
                "-C", str(repo_dir),
                "apply", "--check", "-",
            ],
            input=patch_diff,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return "proposed_applies_cleanly" if res.returncode == 0 else "proposed_conflicts"
    except Exception:
        return "proposed_conflicts"
