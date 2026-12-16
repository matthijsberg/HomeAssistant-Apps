"""Direct SSRF-safe HTTP/PDF-to-Markdown extractor with WAF/JS-SPA block detection."""

from __future__ import annotations

import asyncio
import io
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from pypdf import PdfReader

logger = logging.getLogger("searxng_web.extractor")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)

MAX_REDIRECTS = 5
FALLBACK_HTTP_STATUSES = frozenset({403, 429, 503, 520, 521, 522, 523, 524, 525, 526})

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

_BOT_CHALLENGE_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "access denied",
    "checking your browser",
    "verify you are human",
    "one more step",
    "ddos-guard",
    "robot or human",
    "are you a robot",
    "pardon our interruption",
    "security check",
)

_BOT_CHALLENGE_BODY_MARKERS = (
    "cf-browser-verification",
    "cf-challenge",
    "__cf_chl_opt",
    "challenges.cloudflare.com",
    "turnstile.js",
    "captcha-delivery.com",
    "geo.captcha-delivery.com",
    "datadome",
    "px-captcha",
    "_pxhd",
    "enable javascript and cookies to continue",
)

_SPA_SHELL_MARKERS = (
    "__next_data__",
    "__nuxt__",
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    "data-reactroot",
    "you need to enable javascript to run this app",
    "please enable javascript",
)


@dataclass
class ExtractResult:
    """Single URL extraction outcome."""

    url: str
    source_url: str
    title: str = ""
    content: str = ""
    status_code: int | None = None
    content_type: str = ""
    needs_fallback: bool = False
    fallback_reason: str | None = None
    error: str | None = None
    ssrf_blocked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "source_url": self.source_url,
            "title": self.title,
            "content": self.content,
            "status_code": self.status_code,
            "content_type": self.content_type,
            "needs_fallback": self.needs_fallback,
            "fallback_reason": self.fallback_reason,
            "error": self.error,
        }


def _is_forbidden_ip(ip_str: str) -> bool:
    """Return True if an IP address is private, loopback, link-local, or otherwise non-public."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(url: str) -> tuple[bool, str | None]:
    """Validate URL scheme and ensure all resolved DNS addresses are strictly public."""
    if not isinstance(url, str) or not url.strip():
        return False, "Empty URL"
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        return False, f"Unsupported URL scheme: {parsed.scheme or 'none'}"
    hostname = parsed.hostname
    if not hostname:
        return False, "URL has no hostname"

    lower_host = hostname.lower().rstrip(".")
    if lower_host in ("localhost", "localhost.localdomain") or lower_host.endswith(".local") or lower_host.endswith(".internal"):
        return False, f"Blocked private hostname: {hostname}"

    # Direct IP literal check
    try:
        ipaddress.ip_address(hostname)
        if _is_forbidden_ip(hostname):
            return False, f"Blocked private or non-public IP: {hostname}"
        return True, None
    except ValueError:
        pass

    # DNS resolution check (all A/AAAA records must be public)
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        return False, f"DNS resolution failed for {hostname}: {exc}"
    if not infos:
        return False, f"No DNS records for {hostname}"

    for _family, _type, _proto, _canon, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if _is_forbidden_ip(ip_str):
            return False, f"Blocked private or non-public resolved IP for {hostname}"
    return True, None


def extract_html_title(html: str) -> str:
    """Extract clean text inside the first ``<title>`` tag."""
    match = _TITLE_RE.search(html or "")
    if not match:
        return ""
    title = re.sub(r"\s+", " ", match.group(1)).strip()
    return title[:300]


def detect_bot_challenge(html: str, title: str) -> str | None:
    """Return a fallback reason if the HTML body looks like a WAF/CAPTCHA interstitial."""
    lower_title = (title or "").lower()
    for marker in _BOT_CHALLENGE_TITLE_MARKERS:
        if marker in lower_title:
            return f"bot_challenge_title:{marker}"

    # Inspect head + first 32 KB for challenge scripts/markers
    sample = (html or "")[:32_768].lower()
    for marker in _BOT_CHALLENGE_BODY_MARKERS:
        if marker in sample:
            return f"bot_challenge_body:{marker}"
    return None


def looks_like_empty_js_spa(html: str, extracted_text: str) -> bool:
    """True when HTML returned a client-rendered SPA shell with virtually no readable text."""
    text_len = len((extracted_text or "").strip())
    if text_len >= 120:
        return False
    lower_html = (html or "").lower()
    if any(marker in lower_html for marker in _SPA_SHELL_MARKERS):
        return True
    return len(html or "") > 4096 and text_len < 40


def extract_pdf_bytes(data: bytes) -> tuple[str, str]:
    """Extract text and optional title from raw PDF bytes using pypdf."""
    reader = PdfReader(io.BytesIO(data))
    title = ""
    if reader.metadata and getattr(reader.metadata, "title", None):
        title = str(reader.metadata.title).strip()
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"## Page {idx}\n\n{text}")
    return title, "\n\n".join(pages)


def extract_html_to_markdown(html: str, url: str) -> tuple[str, str]:
    """Extract clean Markdown and title from HTML via trafilatura."""
    title = extract_html_title(html)
    meta = trafilatura.extract_metadata(html, default_url=url)
    if meta and meta.title:
        title = str(meta.title).strip()

    content = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        include_formatting=True,
        favor_recall=True,
    )
    if not content:
        content = trafilatura.extract(
            html,
            url=url,
            output_format="txt",
            favor_recall=True,
        )
    return title, (content or "").strip()


async def fetch_and_extract_one(
    url: str,
    *,
    timeout_seconds: float = 20.0,
    max_bytes: int = 10_485_760,
    client: httpx.AsyncClient | None = None,
) -> ExtractResult:
    """Fetch a single URL directly (with per-hop SSRF validation) and extract clean content."""
    source_url = url.strip()
    safe, reason = await asyncio.to_thread(validate_public_url, source_url)
    if not safe:
        return ExtractResult(
            url=source_url,
            source_url=source_url,
            needs_fallback=False,
            error=f"SSRF blocked: {reason}",
            ssrf_blocked=True,
        )

    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.8,*/*;q=0.7",
        "Accept-Language": "nl-NL,nl;q=0.9,en-US;q=0.8,en;q=0.7",
        "DNT": "1",
        "Upgrade-Insecure-Requests": "1",
    }

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(timeout_seconds),
            http2=False,
        )

    current_url = source_url
    try:
        response: httpx.Response | None = None
        body_bytes = b""

        for _hop in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", current_url, headers=headers) as resp:
                status = resp.status_code
                if status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        return ExtractResult(
                            url=current_url,
                            source_url=source_url,
                            status_code=status,
                            needs_fallback=True,
                            fallback_reason="redirect_missing_location",
                            error=f"HTTP {status} redirect without Location header",
                        )
                    next_url = urljoin(current_url, location)
                    safe_hop, hop_reason = await asyncio.to_thread(validate_public_url, next_url)
                    if not safe_hop:
                        return ExtractResult(
                            url=next_url,
                            source_url=source_url,
                            status_code=status,
                            needs_fallback=False,
                            error=f"SSRF blocked on redirect: {hop_reason}",
                            ssrf_blocked=True,
                        )
                    current_url = next_url
                    continue

                # Read bounded body
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes(chunk_size=65_536):
                    total += len(chunk)
                    if total > max_bytes:
                        chunks.append(chunk[: max_bytes - (total - len(chunk))])
                        break
                    chunks.append(chunk)
                body_bytes = b"".join(chunks)
                response = resp
                break

        if response is None:
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                needs_fallback=True,
                fallback_reason="too_many_redirects",
                error=f"Exceeded {MAX_REDIRECTS} redirects",
            )

        status = response.status_code
        content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()

        if status in FALLBACK_HTTP_STATUSES:
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                status_code=status,
                content_type=content_type,
                needs_fallback=True,
                fallback_reason=f"http_{status}",
                error=f"HTTP {status} from origin (likely WAF or rate limit)",
            )

        if status >= 400:
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                status_code=status,
                content_type=content_type,
                needs_fallback=False,
                error=f"HTTP {status} from origin",
            )

        # PDF handling
        if content_type == "application/pdf" or body_bytes.startswith(b"%PDF-"):
            try:
                title, text = await asyncio.to_thread(extract_pdf_bytes, body_bytes)
            except Exception as exc:
                return ExtractResult(
                    url=current_url,
                    source_url=source_url,
                    status_code=status,
                    content_type="application/pdf",
                    needs_fallback=True,
                    fallback_reason="pdf_parse_error",
                    error=f"PDF parse error: {exc}",
                )
            if not text.strip():
                return ExtractResult(
                    url=current_url,
                    source_url=source_url,
                    status_code=status,
                    content_type="application/pdf",
                    needs_fallback=True,
                    fallback_reason="pdf_empty_or_scanned",
                    error="PDF contains no extractable text (possibly scanned image)",
                )
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                title=title,
                content=text,
                status_code=status,
                content_type="application/pdf",
                needs_fallback=False,
            )

        # Decode text
        encoding = response.encoding or "utf-8"
        try:
            decoded = body_bytes.decode(encoding, errors="replace")
        except LookupError:
            decoded = body_bytes.decode("utf-8", errors="replace")

        # Plain text / Markdown / JSON / XML — return as-is
        if content_type in (
            "text/plain",
            "text/markdown",
            "application/json",
            "application/xml",
            "text/xml",
            "application/rss+xml",
            "application/atom+xml",
        ):
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                title="",
                content=decoded.strip(),
                status_code=status,
                content_type=content_type,
                needs_fallback=False,
            )

        # HTML extraction
        raw_title = extract_html_title(decoded)
        challenge = detect_bot_challenge(decoded, raw_title)
        if challenge is not None:
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                title=raw_title,
                status_code=status,
                content_type=content_type or "text/html",
                needs_fallback=True,
                fallback_reason=challenge,
                error=f"Blocked by bot challenge ({challenge})",
            )

        title, markdown = await asyncio.to_thread(extract_html_to_markdown, decoded, current_url)
        if looks_like_empty_js_spa(decoded, markdown):
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                title=title or raw_title,
                content=markdown,
                status_code=status,
                content_type=content_type or "text/html",
                needs_fallback=True,
                fallback_reason="js_spa_empty",
                error="Page appears to require JavaScript rendering (empty SPA shell)",
            )

        if not markdown:
            return ExtractResult(
                url=current_url,
                source_url=source_url,
                title=title or raw_title,
                status_code=status,
                content_type=content_type or "text/html",
                needs_fallback=True,
                fallback_reason="empty_extraction",
                error="No readable content could be extracted from HTML",
            )

        return ExtractResult(
            url=current_url,
            source_url=source_url,
            title=title or raw_title,
            content=markdown,
            status_code=status,
            content_type=content_type or "text/html",
            needs_fallback=False,
        )

    except httpx.TimeoutException:
        return ExtractResult(
            url=current_url,
            source_url=source_url,
            needs_fallback=True,
            fallback_reason="timeout",
            error=f"Direct fetch timed out after {timeout_seconds:.0f}s",
        )
    except httpx.HTTPError as exc:
        return ExtractResult(
            url=current_url,
            source_url=source_url,
            needs_fallback=True,
            fallback_reason="network_error",
            error=f"Direct fetch error: {exc}",
        )
    finally:
        if owns_client:
            await client.aclose()


async def extract_urls(
    urls: list[str],
    *,
    timeout_seconds: float = 20.0,
    max_bytes: int = 10_485_760,
) -> list[ExtractResult]:
    """Extract multiple URLs concurrently while preserving input order."""
    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(timeout_seconds),
        http2=False,
    ) as client:
        tasks = [
            fetch_and_extract_one(
                u,
                timeout_seconds=timeout_seconds,
                max_bytes=max_bytes,
                client=client,
            )
            for u in urls
        ]
        return list(await asyncio.gather(*tasks))
