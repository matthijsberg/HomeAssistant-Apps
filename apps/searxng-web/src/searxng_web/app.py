"""FastAPI gateway exposing SearXNG /search (with auto-fallback), /extract, and /health."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from . import __version__
from .config import GatewayConfig, load_gateway_config
from .extractor import DEFAULT_USER_AGENT, extract_urls

logger = logging.getLogger("searxng_web.app")


def _needs_google_unwrap(url: str) -> str | None:
    """Return a full ``https://www.google.com/url?...`` URL if SearXNG emitted a broken Google redirect stub."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if u.startswith("http:///url?"):
        return "https://www.google.com" + u[len("http://") :]
    if u.startswith("https:///url?"):
        return "https://www.google.com" + u[len("https://") :]
    if u.startswith("/url?"):
        return "https://www.google.com" + u
    parsed = urlparse(u)
    if parsed.netloc in ("www.google.com", "google.com") and parsed.path == "/url":
        return u
    return None


async def unwrap_google_redirect_urls(
    results: list[dict[str, Any]],
    *,
    resolver_client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    """Resolve Google's ``http:///url?opi=...&q=CAES...`` redirect stubs to clean destination URLs."""
    targets: list[tuple[int, str]] = []
    for idx, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        google_url = _needs_google_unwrap(str(item.get("url") or ""))
        if not google_url:
            continue
        # Fast path: plain ?q=https://... parameter needs no network round-trip
        q_vals = parse_qs(urlparse(google_url).query).get("q") or []
        if q_vals and q_vals[0].startswith(("http://", "https://")):
            item["url"] = q_vals[0]
            continue
        targets.append((idx, google_url))

    if not targets:
        return results

    owns_client = resolver_client is None
    client = resolver_client or httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(4.0),
        headers={"User-Agent": DEFAULT_USER_AGENT},
    )

    async def _resolve_one(idx: int, google_url: str) -> tuple[int, str | None]:
        try:
            resp = await client.get(google_url)
            loc = resp.headers.get("location", "").strip()
            if loc.startswith(("http://", "https://")):
                return idx, loc
        except Exception as exc:
            logger.debug("Failed to unwrap Google redirect %s: %s", google_url[:80], exc)
        return idx, None

    try:
        resolved = await asyncio.gather(*(_resolve_one(i, u) for i, u in targets))
    finally:
        if owns_client:
            await client.aclose()

    broken_indices: set[int] = set()
    for idx, clean_url in resolved:
        if clean_url:
            results[idx]["url"] = clean_url
        else:
            broken_indices.add(idx)

    if broken_indices:
        results = [item for i, item in enumerate(results) if i not in broken_indices]

    # Drop any remaining hostless/cloaked URLs (e.g. Brave's http:///go/v1/...)
    return [
        item
        for item in results
        if not isinstance(item, dict)
        or (bool(urlparse(str(item.get("url") or "")).netloc))
    ]


@dataclass
class GatewayStats:
    """In-memory telemetry counters exposed on /health."""

    searches_total: int = 0
    searches_primary_ok: int = 0
    searches_fallback_used: int = 0
    searches_failed: int = 0
    extracts_total: int = 0
    extracts_ok: int = 0
    extracts_needs_fallback: int = 0
    extracts_ssrf_blocked: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "searches_total": self.searches_total,
            "searches_primary_ok": self.searches_primary_ok,
            "searches_fallback_used": self.searches_fallback_used,
            "searches_failed": self.searches_failed,
            "extracts_total": self.extracts_total,
            "extracts_ok": self.extracts_ok,
            "extracts_needs_fallback": self.extracts_needs_fallback,
            "extracts_ssrf_blocked": self.extracts_ssrf_blocked,
        }


class ExtractRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=10)
    format: str = Field(default="markdown")
    timeout: float | None = Field(default=None, ge=2.0, le=60.0)


def create_app(
    config: GatewayConfig | None = None,
    searxng_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Build the FastAPI application with injectable config and HTTP client for testing."""
    cfg = config or load_gateway_config()
    stats = GatewayStats()
    state: dict[str, Any] = {"searxng_client": searxng_client, "owns_client": searxng_client is None}

    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if state["searxng_client"] is None:
            state["searxng_client"] = httpx.AsyncClient(
                base_url=cfg.searxng_base_url,
                timeout=httpx.Timeout(float(cfg.search_timeout_seconds)),
            )
            state["owns_client"] = True
        try:
            yield
        finally:
            if state["owns_client"] and state["searxng_client"] is not None:
                await state["searxng_client"].aclose()
                state["searxng_client"] = None

    app = FastAPI(
        title="SearXNG Web Gateway",
        version=__version__,
        lifespan=lifespan,
    )

    async def _query_searxng(
        query: str,
        engines: str,
        pageno: int,
        language: str,
        safesearch: int,
    ) -> dict[str, Any]:
        client: httpx.AsyncClient = state["searxng_client"]
        params = {
            "q": query,
            "format": "json",
            "pageno": str(pageno),
            "engines": engines,
            "language": language,
            "safesearch": str(safesearch),
        }
        resp = await client.get(
            "/search",
            params=params,
            headers={
                "Accept": "application/json",
                "X-Forwarded-For": "127.0.0.1",
                "X-Real-IP": "127.0.0.1",
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("SearXNG returned non-dict JSON")
        if isinstance(payload.get("results"), list) and payload["results"]:
            payload["results"] = await unwrap_google_redirect_urls(payload["results"])
        return payload

    @app.get("/health")
    async def health() -> dict[str, Any]:
        searxng_up = False
        client: httpx.AsyncClient | None = state["searxng_client"]
        if client is not None:
            try:
                r = await client.get("/healthz", timeout=3.0)
                searxng_up = r.status_code == 200
            except Exception:
                try:
                    r = await client.get("/", timeout=3.0)
                    searxng_up = r.status_code < 500
                except Exception:
                    searxng_up = False

        return {
            "status": "ok" if searxng_up else "degraded",
            "version": __version__,
            "searxng_up": searxng_up,
            "primary_engine": cfg.primary_engine,
            "effective_primary": cfg.resolve_primary_engines_param(),
            "enabled_engines": list(cfg.enabled_engines),
            "auto_fallback_enabled": cfg.auto_fallback_enabled,
            "fallback_chain": cfg.resolve_fallback_chain(),
            "default_language": cfg.default_language,
            "stats": stats.to_dict(),
        }

    @app.get("/search")
    async def search(
        q: str = Query(..., min_length=1, description="Search query"),
        format: str = Query(default="json"),
        pageno: int = Query(default=1, ge=1, le=20),
        engines: str | None = Query(default=None),
        language: str | None = Query(default=None),
        safesearch: int | None = Query(default=None, ge=0, le=2),
    ) -> dict[str, Any]:
        del format  # Gateway JSON API always serves SearXNG JSON shape
        stats.searches_total += 1
        lang = (language or cfg.default_language).strip() or "auto"
        safe = cfg.safe_search if safesearch is None else safesearch

        explicit_engines = (engines or "").strip()
        primary_engines = explicit_engines or cfg.resolve_primary_engines_param()

        primary_error: str | None = None
        primary_payload: dict[str, Any] | None = None
        try:
            primary_payload = await _query_searxng(q, primary_engines, pageno, lang, safe)
        except Exception as exc:
            primary_error = str(exc)
            logger.warning("Primary search (%s) failed for %r: %s", primary_engines, q, exc)

        if primary_payload is not None and primary_payload.get("results"):
            stats.searches_primary_ok += 1
            primary_payload["gateway_meta"] = {
                "engine_used": primary_engines,
                "fallback_used": False,
                "fallback_from": None,
                "unresponsive_engines": primary_payload.get("unresponsive_engines", []),
            }
            return primary_payload

        # Auto-fallback when primary returned 0 results / CAPTCHA / error (and caller didn't force engines)
        unresponsive = (primary_payload or {}).get("unresponsive_engines", [])
        if not explicit_engines:
            for fb_engine in cfg.resolve_fallback_chain():
                logger.info(
                    "Primary engine '%s' returned no results (unresponsive=%s, err=%s); trying fallback '%s'",
                    primary_engines,
                    unresponsive,
                    primary_error,
                    fb_engine,
                )
                try:
                    fb_payload = await _query_searxng(q, fb_engine, pageno, lang, safe)
                except Exception as exc:
                    logger.warning("Fallback search (%s) failed for %r: %s", fb_engine, q, exc)
                    continue
                if fb_payload.get("results"):
                    stats.searches_fallback_used += 1
                    fb_payload["gateway_meta"] = {
                        "engine_used": fb_engine,
                        "fallback_used": True,
                        "fallback_from": primary_engines,
                        "primary_error": primary_error,
                        "primary_unresponsive_engines": unresponsive,
                    }
                    return fb_payload

        if primary_payload is not None:
            stats.searches_failed += 1
            primary_payload["gateway_meta"] = {
                "engine_used": primary_engines,
                "fallback_used": False,
                "fallback_from": None,
                "unresponsive_engines": unresponsive,
            }
            return primary_payload

        stats.searches_failed += 1
        raise HTTPException(
            status_code=502,
            detail=f"SearXNG upstream failed ({primary_engines}): {primary_error}",
        )

    @app.post("/extract")
    async def extract(req: ExtractRequest) -> dict[str, Any]:
        timeout = req.timeout if req.timeout is not None else float(cfg.extract_timeout_seconds)
        results = await extract_urls(
            req.urls,
            timeout_seconds=timeout,
            max_bytes=cfg.extract_max_bytes,
        )
        for item in results:
            stats.extracts_total += 1
            if item.ssrf_blocked:
                stats.extracts_ssrf_blocked += 1
            elif item.needs_fallback:
                stats.extracts_needs_fallback += 1
            elif not item.error:
                stats.extracts_ok += 1
        return {"results": [r.to_dict() for r in results]}

    return app


app = create_app()
