"""Unit tests for Ollama Web UI proxy server (web_server.py).

Tests streaming proxying, background session tracking, reconnection resilience,
chunked transfer encoding, and security controls (static allowlist, path traversal,
CRLF header-injection defense, CSRF origin/content-type/ingress checks,
saturation safety without evicting active sessions, payload limits, security headers).
"""

import json
import threading
import time

import requests

import web_server
from web_server import (
    BoundedThreadingTCPServer,
    ProxyHandler,
    SessionManager,
    start_chat_worker,
    validate_api_path,
    validate_message_id,
)


class MockStreamingResponse:
    """Mock requests streaming response simulating Ollama /api/chat stream."""

    def __init__(self, chunks, status_code=200):
        self.chunks = chunks
        self.status_code = status_code
        self.text = "Error" if status_code != 200 else ""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def iter_lines(self, delimiter=b"\n"):
        for chunk in self.chunks:
            time.sleep(0.01)
            yield chunk


def test_validate_api_path():
    assert validate_api_path("/api/tags") == "/api/tags"
    assert validate_api_path("/v1/chat/completions") == "/v1/chat/completions"
    assert validate_api_path("/api/../../etc/passwd") is None
    assert validate_api_path("/api/%2e%2e/secret") is None
    assert validate_api_path("/api/%252e%252e/secret") is None
    assert validate_api_path("/api/tags%3Ffoo=bar") is None
    assert validate_api_path("/api/tags%23frag") is None
    assert validate_api_path("/api/foo\\bar") is None
    assert validate_api_path("/etc/passwd") is None
    assert validate_api_path("/api/test@evil.com") is None
    assert validate_api_path("/api/bad\r\nheader") is None
    assert validate_api_path("/api/bad%0d%0aheader") is None


def test_validate_message_id():
    assert validate_message_id("msg_123-abc.456") == "msg_123-abc.456"
    assert validate_message_id("") is None
    assert validate_message_id("msg\r\nSet-Cookie: evil=1") is None
    assert validate_message_id("msg\nfoo") is None
    assert validate_message_id("msg_émoji_🚀") is None
    assert validate_message_id("a" * 129) is None
    assert validate_message_id(12345) is None


def test_session_manager_lifecycle_and_saturation_safety():
    """Saturated rejections must never create dangling sessions or evict active running sessions."""
    mgr = SessionManager(max_sessions=2, ttl=1.0, max_active_workers=2)
    s1, out1 = mgr.prepare_and_claim("msg_1", model="qwen2.5:7b", request_hash="h1")
    assert out1 == "claimed" and s1 is not None
    with s1["condition"]:
        assert mgr.append_chunk_locked(s1, b"chunk-1\n") is True

    s2, out2 = mgr.prepare_and_claim("msg_2", model="qwen2.5:7b", request_hash="h2")
    assert out2 == "claimed" and s2 is not None

    # Saturated requests must be rejected without creating sessions or evicting s1/s2
    s3, out3 = mgr.prepare_and_claim("msg_3", model="qwen2.5:7b", request_hash="h3")
    assert out3 == "saturated" and s3 is None
    assert mgr.get("msg_3") is None
    assert mgr.get("msg_1") is s1
    assert mgr.get("msg_2") is s2
    assert mgr.total_bytes == len(b"chunk-1\n")

    # Conflicting hash on existing id returns conflict
    _, out_conflict = mgr.prepare_and_claim("msg_1", model="qwen2.5:7b", request_hash="different")
    assert out_conflict == "conflict"

    # Matching hash returns existing session
    same, out_existing = mgr.prepare_and_claim("msg_1", model="qwen2.5:7b", request_hash="h1")
    assert out_existing == "existing" and same is s1

    # Once s1 finishes and releases worker, msg_3 can claim and evict completed s1
    s1["done"] = True
    mgr.release_worker()
    s3_ok, out3_ok = mgr.prepare_and_claim("msg_3", model="qwen2.5:7b", request_hash="h3")
    assert out3_ok == "claimed" and s3_ok is not None
    assert mgr.get("msg_1") is None
    assert mgr.get("msg_2") is s2


def test_session_manager_ttl():
    mgr = SessionManager(max_sessions=10, ttl=0.05)
    s = mgr.get_or_create("msg_temp")
    s["done"] = True
    assert mgr.get("msg_temp") is not None
    time.sleep(0.07)
    mgr._cleanup()
    assert mgr.get("msg_temp") is None


def test_start_chat_worker_success_and_header_filtering(monkeypatch):
    mgr = SessionManager()
    session = mgr.get_or_create("msg_test", model="qwen2.5:7b")
    captured_headers = {}

    mock_lines = [
        json.dumps({"message": {"role": "assistant", "content": "Hallo"}, "done": False}).encode("utf-8"),
        json.dumps({"message": {"role": "assistant", "content": " wereld!"}, "done": False}).encode("utf-8"),
        json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 2}).encode("utf-8"),
    ]

    def mock_post(url, data=None, headers=None, stream=False, timeout=600):
        captured_headers.update(headers or {})
        return MockStreamingResponse(mock_lines)

    monkeypatch.setattr(requests, "post", mock_post)

    body = json.dumps({"model": "qwen2.5:7b", "messages": [{"role": "user", "content": "Hi"}]}).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Untrusted": "drop-me", "Cookie": "secret=1"}

    start_chat_worker(session, body, headers, ollama_url="http://mock:11434", manager=mgr)

    assert "X-Untrusted" not in captured_headers
    assert "Cookie" not in captured_headers
    assert captured_headers.get("Content-Type") == "application/json"
    assert session["status"] == "done"
    assert session["done"] is True
    assert len(session["chunks"]) == 3
    assert b"Hallo" in session["chunks"][0]
    assert b"wereld!" in session["chunks"][1]
    assert b'"done": true' in session["chunks"][2].lower()


def test_start_chat_worker_error(monkeypatch):
    mgr = SessionManager()
    session = mgr.get_or_create("msg_fail")

    def mock_post(url, data=None, headers=None, stream=False, timeout=600):
        return MockStreamingResponse([], status_code=500)

    monkeypatch.setattr(requests, "post", mock_post)

    start_chat_worker(session, b"{}", {}, ollama_url="http://mock:11434", manager=mgr)

    assert session["status"] == "error"
    assert session["done"] is True
    assert "HTTP 500" in session["error"]


def test_http_proxy_chat_stream_resume_and_ingress_origins(monkeypatch):
    """End-to-end integration test: streaming, resume, idempotency, conflict, and valid Origins."""
    mock_lines = [
        json.dumps({"message": {"role": "assistant", "thinking": "Ik denk na..."}, "done": False}).encode("utf-8"),
        json.dumps({"message": {"role": "assistant", "content": "Hier is je script"}, "done": False}).encode("utf-8"),
        json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 10}).encode("utf-8"),
    ]

    orig_post = requests.post
    worker_calls = {"count": 0}

    def mock_post(url, data=None, headers=None, stream=False, timeout=600, **kwargs):
        if "127.0.0.1" in url and "11434" not in url:
            return orig_post(url, data=data, headers=headers, stream=stream, timeout=timeout, **kwargs)
        worker_calls["count"] += 1
        return MockStreamingResponse(mock_lines)

    monkeypatch.setattr(requests, "post", mock_post)

    server = BoundedThreadingTCPServer(("127.0.0.1", 0), ProxyHandler, max_concurrent=16)
    port = server.server_address[1]
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        # 1. Same-origin browser POST (Origin matches Host) MUST succeed
        msg_id = "msg_stream_e2e"
        payload = {
            "model": "ornith-1.5:35b",
            "messages": [{"role": "user", "content": "Demo"}],
            "stream": True,
            "message_id": msg_id,
        }
        res = requests.post(
            f"http://127.0.0.1:{port}/api/chat",
            json=payload,
            headers={"Origin": f"http://127.0.0.1:{port}"},
            stream=True,
            timeout=10,
        )
        assert res.status_code == 200
        assert res.headers.get("Transfer-Encoding") == "chunked"
        assert res.headers.get("X-Message-ID") == msg_id
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert "Access-Control-Allow-Origin" not in res.headers

        received_chunks = [json.loads(line.decode("utf-8")) for line in res.iter_lines() if line]
        assert len(received_chunks) == 3
        assert received_chunks[0]["message"]["thinking"] == "Ik denk na..."
        assert received_chunks[1]["message"]["content"] == "Hier is je script"
        assert received_chunks[2]["done"] is True
        res.close()

        # 2. Reverse-proxy / HA Ingress POST with Origin matching X-Forwarded-Host MUST succeed
        fwd_res = requests.post(
            f"http://127.0.0.1:{port}/api/chat",
            json={**payload, "message_id": "msg_fwd_host"},
            headers={"Origin": "https://ha.example.com:8123", "X-Forwarded-Host": "ha.example.com:8123"},
            stream=True,
            timeout=10,
        )
        assert fwd_res.status_code == 200
        list(fwd_res.iter_lines())
        fwd_res.close()

        # 3. HA Supervisor Ingress POST with X-Ingress-Path from trusted peer MUST succeed
        ing_res = requests.post(
            f"http://127.0.0.1:{port}/api/chat",
            json={**payload, "message_id": "msg_ingress_hop"},
            headers={"Origin": "https://external.ha.local:8123", "X-Ingress-Path": "/api/hassio_ingress/token"},
            stream=True,
            timeout=10,
        )
        assert ing_res.status_code == 200
        list(ing_res.iter_lines())
        ing_res.close()

        # 4. Identical retry POST with same message_id replays without spawning a second worker
        before_retry = worker_calls["count"]
        dup_res = requests.post(f"http://127.0.0.1:{port}/api/chat", json=payload, stream=True, timeout=10)
        assert dup_res.status_code == 200
        dup_chunks = [json.loads(line.decode("utf-8")) for line in dup_res.iter_lines() if line]
        assert len(dup_chunks) == 3
        assert worker_calls["count"] == before_retry
        dup_res.close()

        # 5. Conflicting POST reusing message_id with different body MUST return 409
        conflict_payload = {**payload, "messages": [{"role": "user", "content": "Different prompt"}]}
        conflict_res = requests.post(f"http://127.0.0.1:{port}/api/chat", json=conflict_payload, timeout=10)
        assert conflict_res.status_code == 409

        # 6. Test GET /api/chat_resume with offset
        resume_res = requests.get(f"http://127.0.0.1:{port}/api/chat_resume?id={msg_id}&offset=1", timeout=10)
        assert resume_res.status_code == 200
        resume_chunks = [json.loads(line_item) for line_item in resume_res.iter_lines() if line_item]
        assert len(resume_chunks) == 2
        assert resume_chunks[0]["message"]["content"] == "Hier is je script"
        resume_res.close()

        # 7. Test GET /api/chat_resume for nonexistent session
        bad_res = requests.get(f"http://127.0.0.1:{port}/api/chat_resume?id=nonexistent", timeout=10)
        assert bad_res.status_code == 404

    finally:
        server.shutdown()
        server.server_close()


def test_security_controls_block_arbitrary_files_csrf_crlf_and_oversized_bodies(monkeypatch):
    """Verify static allowlist, CRLF/header-injection defense, CSRF checks, and payload limits."""
    monkeypatch.setattr(web_server, "MAX_REQUEST_BODY_BYTES", 1024)

    server = BoundedThreadingTCPServer(("127.0.0.1", 0), ProxyHandler, max_concurrent=16)
    port = server.server_address[1]
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        # Allowed root UI serves index.html with CSP & nosniff (GET & HEAD)
        r_index = requests.get(f"http://127.0.0.1:{port}/", timeout=5)
        assert r_index.status_code == 200
        assert "Ollama (Vulkan) Chat" in r_index.text
        assert r_index.headers.get("X-Content-Type-Options") == "nosniff"
        assert "default-src 'self'" in r_index.headers.get("Content-Security-Policy", "")
        r_head = requests.head(f"http://127.0.0.1:{port}/", timeout=5)
        assert r_head.status_code == 200

        # Arbitrary container / repo files MUST be blocked (404)
        for forbidden in ("/etc/passwd", "/web_server.py", "/config.yaml", "/run.sh", "/../config.yaml"):
            r_forb = requests.get(f"http://127.0.0.1:{port}{forbidden}", timeout=5)
            assert r_forb.status_code == 404, f"Expected 404 for {forbidden}, got {r_forb.status_code}"

        # API path traversal & encoded delimiters MUST be rejected (400)
        for bad_api in ("/api/%2e%2e/etc/passwd", "/api/%252e%252e/x", "/api/tags%3Ffoo=1"):
            r_trav = requests.get(f"http://127.0.0.1:{port}{bad_api}", timeout=5)
            assert r_trav.status_code == 400

        # CRLF / non-ASCII message_id MUST be rejected (400)
        for bad_id in ("bad\r\nX-Injected: 1", "bad_🚀", "bad id with spaces"):
            r_id = requests.post(
                f"http://127.0.0.1:{port}/api/chat",
                json={"model": "qwen4", "messages": [], "message_id": bad_id},
                timeout=5,
            )
            assert r_id.status_code == 400
        r_resume_bad = requests.get(f"http://127.0.0.1:{port}/api/chat_resume?id=bad%0d%0aX:1", timeout=5)
        assert r_resume_bad.status_code == 400

        # Cross-origin browser POST (CSRF) MUST be rejected (403)
        r_csrf = requests.post(
            f"http://127.0.0.1:{port}/api/chat",
            json={"model": "qwen4", "messages": []},
            headers={"Origin": "https://evil.example"},
            timeout=5,
        )
        assert r_csrf.status_code == 403

        # text/plain simple-POST CSRF MUST be rejected (415)
        r_plain = requests.post(
            f"http://127.0.0.1:{port}/api/chat",
            data='{"model":"qwen4","messages":[]}',
            headers={"Content-Type": "text/plain"},
            timeout=5,
        )
        assert r_plain.status_code == 415

        # Oversized POST body MUST be rejected with 413
        r_big = requests.post(
            f"http://127.0.0.1:{port}/api/generate",
            data=b"x" * 2048,
            headers={"Content-Type": "application/json"},
            timeout=5,
        )
        assert r_big.status_code == 413

    finally:
        server.shutdown()
        server.server_close()


def test_slow_trickle_upload_hits_total_deadline(monkeypatch):
    """Slow trickle uploads that send bytes faster than idle timeout must still abort at total deadline."""
    import socket as std_socket

    monkeypatch.setattr(web_server, "REQUEST_READ_TIMEOUT_S", 0.35)
    server = BoundedThreadingTCPServer(("127.0.0.1", 0), ProxyHandler, max_concurrent=4)
    port = server.server_address[1]
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        with std_socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/generate HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: 500\r\n\r\n"
            )
            t0 = time.monotonic()
            # Trickle 1 byte every 0.08s — well below 0.35s per-read, but exceeds 0.35s total
            for _ in range(10):
                try:
                    sock.sendall(b"{")
                except OSError:
                    break
                time.sleep(0.08)
            sock.settimeout(2.0)
            resp = b""
            try:
                resp = sock.recv(1024)
            except OSError:
                pass
            elapsed = time.monotonic() - t0
            assert b"408" in resp, f"Expected 408 timeout response, got {resp!r}"
            assert elapsed < 2.0
    finally:
        server.shutdown()
        server.server_close()


def test_chunked_framing_rejects_truncated_and_accepts_trailers(monkeypatch):
    """Chunked request parser must reject truncated framing (400) and accept valid trailers."""
    import socket as std_socket

    captured_body = {}

    class DummyResp:
        status_code = 200
        headers = {"Content-Type": "application/json"}
        content = b'{"ok":true}'

    def mock_request(method, url, data=None, headers=None, stream=False, timeout=300):
        captured_body["data"] = data
        return DummyResp()

    monkeypatch.setattr(requests, "request", mock_request)

    server = BoundedThreadingTCPServer(("127.0.0.1", 0), ProxyHandler, max_concurrent=4)
    port = server.server_address[1]
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        # 1. Truncated chunked body (missing terminating 0 chunk) -> 400
        with std_socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/generate HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n"
                b"2\r\n{}\r\n"
            )
            sock.shutdown(std_socket.SHUT_WR)
            resp = sock.recv(1024)
            assert b"400" in resp, f"Expected 400 on truncated chunked body, got {resp!r}"

        # 2. Malformed chunk-size tokens (sign, 0x prefix, underscores, leading space) -> 400
        for bad_size in (b"+2", b"0x2", b"1_0", b" 2"):
            with std_socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(
                    b"POST /api/generate HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Transfer-Encoding: chunked\r\n\r\n"
                    + bad_size
                    + b"\r\n{}\r\n0\r\n\r\n"
                )
                resp = sock.recv(1024)
                assert b"400" in resp, f"Expected 400 on malformed chunk size {bad_size!r}, got {resp!r}"

        # 3. Valid chunked body with trailer headers -> 200
        with std_socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                b"POST /api/generate HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n"
                b"2\r\n{}\r\n"
                b"0\r\nX-Trailer: ok\r\n\r\n"
            )
            resp = sock.recv(1024)
            assert b"200" in resp, f"Expected 200 on valid chunked body with trailers, got {resp!r}"
            assert captured_body.get("data") == b"{}"
    finally:
        server.shutdown()
        server.server_close()
