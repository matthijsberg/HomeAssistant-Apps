"""Tests for direct SSRF-safe extractor and bot/SPA detection."""

from __future__ import annotations

import asyncio
import socket

import httpx

from searxng_web import extractor


def test_validate_public_url_blocks_private_and_local(monkeypatch):
    for bad in [
        "http://127.0.0.1:8080/secret",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://172.30.32.1:8123/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://supervisor.local/core",
        "file:///etc/passwd",
        "ftp://example.com/file",
    ]:
        ok, reason = extractor.validate_public_url(bad)
        assert not ok, f"Expected {bad} to be blocked"
        assert reason

    # DNS resolving to private IP must also be blocked
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.10.5", 443))],
    )
    ok, reason = extractor.validate_public_url("https://rebind.example.com/")
    assert not ok
    assert "private" in (reason or "").lower()


def test_validate_public_url_allows_public_ip(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    ok, reason = extractor.validate_public_url("https://example.com/docs")
    assert ok
    assert reason is None


def test_detect_bot_challenge_and_spa():
    assert extractor.detect_bot_challenge("<html><title>Just a moment...</title></html>", "Just a moment...")
    assert extractor.detect_bot_challenge(
        '<html><body><script src="https://challenges.cloudflare.com/turnstile.js"></script></body></html>',
        "Loading",
    )
    assert extractor.detect_bot_challenge("<html><body>Hello world</body></html>", "Hello") is None

    assert extractor.looks_like_empty_js_spa('<div id="root"></div><noscript>Enable JS</noscript>', "") is True
    assert extractor.looks_like_empty_js_spa("<html><body>" + "word " * 80 + "</body></html>", "word " * 80) is False


def test_fetch_and_extract_html_success(monkeypatch):
    monkeypatch.setattr(extractor, "validate_public_url", lambda _u: (True, None))

    html = """<!doctype html>
    <html>
      <head><title>Test Article</title></head>
      <body>
        <article>
          <h1>Test Article</h1>
          <p>This is a full-length test paragraph explaining how local extraction saves API credits
          while preserving clean Markdown output, links, and headings for downstream language models.</p>
          <p>Second paragraph with additional meaningful details so trafilatura extracts it cleanly.</p>
        </article>
      </body>
    </html>"""

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)
    )

    async def _run():
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            return await extractor.fetch_and_extract_one("https://example.com/article", client=client)

    res = asyncio.run(_run())
    assert res.error is None
    assert res.needs_fallback is False
    assert "Test Article" in res.title
    assert "local extraction saves API credits" in res.content


def test_fetch_and_extract_403_triggers_fallback_but_404_does_not(monkeypatch):
    monkeypatch.setattr(extractor, "validate_public_url", lambda _u: (True, None))

    def _handler(req: httpx.Request) -> httpx.Response:
        if "blocked" in str(req.url):
            return httpx.Response(403, headers={"content-type": "text/html"}, text="Forbidden")
        return httpx.Response(404, headers={"content-type": "text/html"}, text="Not Found")

    transport = httpx.MockTransport(_handler)

    async def _run():
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            r403 = await extractor.fetch_and_extract_one("https://example.com/blocked", client=client)
            r404 = await extractor.fetch_and_extract_one("https://example.com/missing", client=client)
            return r403, r404

    r403, r404 = asyncio.run(_run())
    assert r403.needs_fallback is True
    assert r403.fallback_reason == "http_403"
    assert r404.needs_fallback is False
    assert r404.status_code == 404


def test_redirect_to_private_ip_is_blocked(monkeypatch):
    def _validate(url: str):
        if "127.0.0.1" in url:
            return False, "Blocked private IP"
        return True, None

    monkeypatch.setattr(extractor, "validate_public_url", _validate)
    transport = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"location": "http://127.0.0.1:8888/secret"})
    )

    async def _run():
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            return await extractor.fetch_and_extract_one("https://example.com/redir", client=client)

    res = asyncio.run(_run())
    assert res.ssrf_blocked is True
    assert res.needs_fallback is False
    assert "SSRF blocked" in (res.error or "")


def test_cloudflare_interstitial_flags_needs_fallback(monkeypatch):
    monkeypatch.setattr(extractor, "validate_public_url", lambda _u: (True, None))
    cf_html = "<html><head><title>Just a moment...</title></head><body>__cf_chl_opt</body></html>"
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-type": "text/html"}, text=cf_html)
    )

    async def _run():
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            return await extractor.fetch_and_extract_one("https://example.com/cf", client=client)

    res = asyncio.run(_run())
    assert res.needs_fallback is True
    assert (res.fallback_reason or "").startswith("bot_challenge")
