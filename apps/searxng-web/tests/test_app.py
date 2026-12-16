"""Integration tests for FastAPI /health, /search (with Google->fallback), and /extract."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from searxng_web import extractor
from searxng_web.app import create_app
from searxng_web.config import load_gateway_config


def test_search_primary_google_succeeds():
    calls: list[str] = []

    def _mock_searx(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        eng = req.url.params.get("engines", "")
        calls.append(eng)
        return httpx.Response(
            200,
            json={
                "query": req.url.params.get("q"),
                "results": [
                    {"title": "Result 1", "url": "https://example.com", "content": "Snippet", "engine": eng}
                ],
                "unresponsive_engines": [],
            },
        )

    cfg = load_gateway_config(raw_options={"primary_engine": "google", "fallback_engines": "duckduckgo,bing"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_searx), base_url="http://searx.test")
    app = create_app(config=cfg, searxng_client=client)

    with TestClient(app) as tc:
        r = tc.get("/search", params={"q": "home assistant", "format": "json"})
        assert r.status_code == 200
        body = r.json()
        assert calls == ["google"]
        assert body["gateway_meta"]["engine_used"] == "google"
        assert body["gateway_meta"]["fallback_used"] is False
        assert len(body["results"]) == 1

        h = tc.get("/health").json()
        assert h["status"] == "ok"
        assert h["stats"]["searches_primary_ok"] == 1


def test_search_google_captcha_auto_falls_back_to_duckduckgo():
    calls: list[str] = []

    def _mock_searx(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/healthz":
            return httpx.Response(200, text="OK")
        eng = req.url.params.get("engines", "")
        calls.append(eng)
        if eng == "google":
            return httpx.Response(
                200,
                json={"query": "test", "results": [], "unresponsive_engines": [["google", "CAPTCHA"]]},
            )
        return httpx.Response(
            200,
            json={
                "query": "test",
                "results": [
                    {"title": "DDG Hit", "url": "https://ddg.example", "content": "Fallback snippet", "engine": eng}
                ],
                "unresponsive_engines": [],
            },
        )

    cfg = load_gateway_config(
        raw_options={
            "primary_engine": "google",
            "auto_fallback_enabled": True,
            "fallback_engines": "duckduckgo,bing",
        }
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_searx), base_url="http://searx.test")
    app = create_app(config=cfg, searxng_client=client)

    with TestClient(app) as tc:
        r = tc.get("/search", params={"q": "test"})
        assert r.status_code == 200
        body = r.json()
        assert calls == ["google", "duckduckgo"]
        assert body["gateway_meta"]["engine_used"] == "duckduckgo"
        assert body["gateway_meta"]["fallback_used"] is True
        assert body["gateway_meta"]["fallback_from"] == "google"
        assert body["results"][0]["title"] == "DDG Hit"

        h = tc.get("/health").json()
        assert h["stats"]["searches_fallback_used"] == 1


def test_search_explicit_engines_override_bypasses_fallback():
    calls: list[str] = []

    def _mock_searx(req: httpx.Request) -> httpx.Response:
        eng = req.url.params.get("engines", "")
        calls.append(eng)
        return httpx.Response(200, json={"query": "test", "results": [], "unresponsive_engines": []})

    cfg = load_gateway_config(raw_options={"primary_engine": "google", "fallback_engines": "duckduckgo,bing"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_searx), base_url="http://searx.test")
    app = create_app(config=cfg, searxng_client=client)

    with TestClient(app) as tc:
        r = tc.get("/search", params={"q": "test", "engines": "bing"})
        assert r.status_code == 200
        assert calls == ["bing"]


def test_unwrap_google_redirect_urls():
    import asyncio
    from searxng_web.app import unwrap_google_redirect_urls

    resolver = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(302, headers={"location": "https://www.robbshop.nl/blog/update"})
        ),
        follow_redirects=False,
    )
    results = [
        {"title": "Encrypted", "url": "http:///url?opi=89978449&q=CAESdgHEIkXX&sa=U"},
        {"title": "PlainQ", "url": "http:///url?q=https://example.org/docs&sa=U"},
        {"title": "Clean", "url": "https://github.com/home-assistant/core"},
        {"title": "Cloaked", "url": "http:///go/v1/abc123"},
    ]
    cleaned = asyncio.run(unwrap_google_redirect_urls(results, resolver_client=resolver))
    assert len(cleaned) == 3
    assert cleaned[0]["url"] == "https://www.robbshop.nl/blog/update"
    assert cleaned[1]["url"] == "https://example.org/docs"
    assert cleaned[2]["url"] == "https://github.com/home-assistant/core"


def test_extract_endpoint_reports_stats(monkeypatch):
    async def _fake_extract(urls, **_kw):
        return [
            extractor.ExtractResult(
                url=urls[0],
                source_url=urls[0],
                title="OK Page",
                content="Extracted content body",
                status_code=200,
                content_type="text/html",
            )
        ]

    monkeypatch.setattr("searxng_web.app.extract_urls", _fake_extract)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text="OK")),
        base_url="http://searx.test",
    )
    app = create_app(config=load_gateway_config(raw_options={}), searxng_client=client)

    with TestClient(app) as tc:
        r = tc.post("/extract", json={"urls": ["https://example.com"]})
        assert r.status_code == 200
        data = r.json()
        assert data["results"][0]["title"] == "OK Page"
        assert data["results"][0]["needs_fallback"] is False
        h = tc.get("/health").json()
        assert h["stats"]["extracts_ok"] == 1
