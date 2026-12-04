import hashlib
import http.server
import json
import os
import posixpath
import re
import socketserver
import sys
import threading
import time
import urllib.parse
import uuid
from collections import OrderedDict
from pathlib import Path

import requests

PORT = 8099
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
WEBUI_ROOT = Path(__file__).resolve().parent
MAX_REQUEST_BODY_BYTES = 50 * 1024 * 1024  # 50 MiB (allows multimodal image payloads)
MAX_SESSION_BYTES = 16 * 1024 * 1024  # 16 MiB cap per buffered chat stream
MAX_TOTAL_SESSION_BYTES = 128 * 1024 * 1024  # 128 MiB global cap (protects unified iGPU RAM)
MAX_ACTIVE_WORKERS = 16
MAX_CONCURRENT_REQUESTS = 64
REQUEST_READ_TIMEOUT_S = 30.0
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ALLOWED_UPSTREAM_HEADERS = frozenset({"content-type", "accept", "authorization"})
TRUSTED_INGRESS_PEERS = frozenset({"172.30.32.2", "127.0.0.1", "::1"})
STATIC_ALLOWLIST: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/marked.umd.js": ("static/marked.umd.js", "application/javascript; charset=utf-8"),
    "/static/purify.min.js": ("static/purify.min.js", "application/javascript; charset=utf-8"),
}
CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'"
)


class RequestValidationError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def validate_message_id(raw_id: object) -> str | None:
    """Validate message_id strictly as a header-safe ASCII token."""
    if not isinstance(raw_id, str):
        return None
    if not MESSAGE_ID_RE.fullmatch(raw_id):
        return None
    return raw_id


def validate_api_path(raw_path: str) -> str | None:
    """Validate and normalize an Ollama API proxy path to prevent traversal/SSRF."""
    if not raw_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        return None
    decoded = urllib.parse.unquote(raw_path)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        return None
    if any(ch in decoded for ch in ("\\", "@", "?", "#", "%")):
        return None
    segments = [seg for seg in decoded.split("/") if seg]
    if any(seg in (".", "..") for seg in segments):
        return None
    normalized = posixpath.normpath("/" + "/".join(segments))
    if not (normalized.startswith("/api/") or normalized.startswith("/v1/")):
        return None
    return normalized


class SessionManager:
    """Thread-safe manager for active and historical chat generation sessions."""

    def __init__(
        self,
        max_sessions: int = 50,
        ttl: float = 3600.0,
        max_total_bytes: int = MAX_TOTAL_SESSION_BYTES,
        max_active_workers: int = MAX_ACTIVE_WORKERS,
    ):
        self._lock = threading.Lock()
        self.sessions: OrderedDict[str, dict] = OrderedDict()
        self.max_sessions = max_sessions
        self.ttl = ttl
        self.max_total_bytes = max_total_bytes
        self.max_active_workers = max_active_workers
        self.total_bytes = 0
        self.active_workers = 0

    def _new_session_dict(self, message_id: str, model: str, request_hash: str) -> dict:
        return {
            "id": message_id,
            "model": model,
            "request_hash": request_hash,
            "created_at": time.time(),
            "status": "pending",  # 'pending', 'running', 'done', 'error'
            "started": False,
            "chunks": [],  # list of bytes
            "total_bytes": 0,
            "done": False,
            "error": None,
            "condition": threading.Condition(self._lock),
        }

    def get_or_create(self, message_id: str, model: str = "", request_hash: str = "") -> dict:
        with self._lock:
            if message_id in self.sessions:
                return self.sessions[message_id]

            self._cleanup_locked()
            session = self._new_session_dict(message_id, model, request_hash)
            self.sessions[message_id] = session
            self._evict_completed_locked()
            return session

    def prepare_and_claim(
        self, message_id: str, model: str = "", request_hash: str = ""
    ) -> tuple[dict | None, str]:
        """Atomically look up or create a session and claim its worker under one lock.

        Returns (session, outcome) where outcome is one of:
          - 'claimed': new session created and worker slot reserved
          - 'existing': matching existing session returned (replay/attach)
          - 'conflict': message_id already exists with a different request_hash
          - 'saturated': worker or session table capacity exhausted (no dangling session created)
        """
        with self._lock:
            self._cleanup_locked()
            existing = self.sessions.get(message_id)
            if existing is not None:
                if existing.get("request_hash") and request_hash and existing["request_hash"] != request_hash:
                    return None, "conflict"
                if existing.get("started"):
                    return existing, "existing"
                if self.active_workers >= self.max_active_workers:
                    return None, "saturated"
                existing["started"] = True
                self.active_workers += 1
                return existing, "claimed"

            if self.active_workers >= self.max_active_workers:
                return None, "saturated"

            # Make room only by evicting completed/idle sessions; never evict running workers
            while len(self.sessions) >= self.max_sessions:
                if not self._evict_one_inactive_locked():
                    return None, "saturated"

            session = self._new_session_dict(message_id, model, request_hash)
            session["started"] = True
            self.active_workers += 1
            self.sessions[message_id] = session
            return session, "claimed"

    def claim_worker(self, session: dict) -> tuple[bool, bool]:
        """Atomically claim worker execution for an existing session."""
        with self._lock:
            if session.get("started"):
                return False, False
            if self.active_workers >= self.max_active_workers:
                return False, True
            session["started"] = True
            self.active_workers += 1
            return True, False

    def release_worker(self) -> None:
        with self._lock:
            if self.active_workers > 0:
                self.active_workers -= 1

    def append_chunk_locked(self, session: dict, chunk_bytes: bytes) -> bool:
        """Append chunk while enforcing per-session and global byte budgets.

        Caller MUST hold session['condition'] (backed by self._lock).
        """
        chunk_len = len(chunk_bytes)
        if session["total_bytes"] + chunk_len > MAX_SESSION_BYTES:
            return False

        # Evict oldest completed sessions to stay within global byte budget
        while self.total_bytes + chunk_len > self.max_total_bytes:
            if not self._evict_one_inactive_locked(exclude_id=session["id"]):
                return False

        session["chunks"].append(chunk_bytes)
        session["total_bytes"] += chunk_len
        self.total_bytes += chunk_len
        return True

    def get(self, message_id: str) -> dict | None:
        with self._lock:
            return self.sessions.get(message_id)

    def _is_active_worker(self, session: dict) -> bool:
        return bool(session.get("started") and not session.get("done"))

    def _evict_one_inactive_locked(self, exclude_id: str | None = None) -> bool:
        # Prefer completed sessions first
        for k, v in list(self.sessions.items()):
            if k != exclude_id and v["done"]:
                self._drop_session_locked(k)
                return True
        # Next evict unstarted pending sessions (never running workers)
        for k, v in list(self.sessions.items()):
            if k != exclude_id and not self._is_active_worker(v):
                self._drop_session_locked(k)
                return True
        return False

    def _drop_session_locked(self, key: str) -> None:
        removed = self.sessions.pop(key, None)
        if removed is not None:
            self.total_bytes = max(0, self.total_bytes - removed.get("total_bytes", 0))

    def _cleanup(self):
        with self._lock:
            self._cleanup_locked()

    def _cleanup_locked(self):
        now = time.time()
        expired = [
            k
            for k, v in self.sessions.items()
            if (not self._is_active_worker(v)) and (now - v["created_at"] > self.ttl)
        ]
        for k in expired:
            self._drop_session_locked(k)
        self._evict_completed_locked()

    def _evict_completed_locked(self):
        while len(self.sessions) > self.max_sessions:
            if not self._evict_one_inactive_locked():
                break


session_manager = SessionManager(
    max_sessions=50,
    ttl=3600.0,
    max_total_bytes=MAX_TOTAL_SESSION_BYTES,
    max_active_workers=MAX_ACTIVE_WORKERS,
)


def _filter_upstream_headers(headers: dict) -> dict[str, str]:
    return {
        k: v
        for k, v in headers.items()
        if k.lower() in ALLOWED_UPSTREAM_HEADERS
    }


def start_chat_worker(
    session: dict,
    body_bytes: bytes,
    headers: dict,
    ollama_url: str = OLLAMA_URL,
    manager: SessionManager | None = None,
):
    """Background worker that calls Ollama streaming endpoint and buffers all chunks.

    Resilient to client disconnections: even if the browser drops connection mid-stream,
    this worker continues buffering until the model finishes generating.
    """
    mgr = manager or session_manager
    try:
        with session["condition"]:
            session["status"] = "running"

        url = f"{ollama_url.rstrip('/')}/api/chat"

        try:
            payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            payload = {}

        # Force streaming from Ollama backend
        payload["stream"] = True
        payload.pop("message_id", None)  # internal tracking only
        req_body = json.dumps(payload).encode("utf-8")

        req_headers = _filter_upstream_headers(headers)
        req_headers["Content-Type"] = "application/json"

        with requests.post(url, data=req_body, headers=req_headers, stream=True, timeout=600) as resp:
            if resp.status_code != 200:
                err_text = resp.text[:2000]
                with session["condition"]:
                    session["status"] = "error"
                    session["error"] = f"Ollama HTTP {resp.status_code}: {err_text}"
                    session["done"] = True
                    err_chunk = (
                        json.dumps({
                            "error": f"HTTP {resp.status_code}: {err_text}",
                            "done": True,
                        })
                        + "\n"
                    ).encode("utf-8")
                    session["chunks"].append(err_chunk)
                    session["condition"].notify_all()
                return

            for line in resp.iter_lines(delimiter=b"\n"):
                if not line:
                    continue
                chunk_bytes = line + b"\n"
                with session["condition"]:
                    if not mgr.append_chunk_locked(session, chunk_bytes):
                        session["status"] = "error"
                        session["error"] = "Session buffer limit exceeded"
                        session["done"] = True
                        limit_chunk = (
                            json.dumps({"error": "Response buffer limit exceeded", "done": True}) + "\n"
                        ).encode("utf-8")
                        session["chunks"].append(limit_chunk)
                        session["condition"].notify_all()
                        return
                    session["condition"].notify_all()

            with session["condition"]:
                session["status"] = "done"
                session["done"] = True
                session["condition"].notify_all()

    except Exception as e:
        print(f"Chat worker error: {e}", file=sys.stderr)
        with session["condition"]:
            session["status"] = "error"
            session["error"] = str(e)
            session["done"] = True
            err_chunk = (
                json.dumps({
                    "error": "Upstream Ollama streaming error",
                    "done": True,
                })
                + "\n"
            ).encode("utf-8")
            session["chunks"].append(err_chunk)
            session["condition"].notify_all()
    finally:
        mgr.release_worker()


class BoundedThreadingTCPServer(socketserver.ThreadingTCPServer):
    """ThreadingTCPServer that bounds concurrent request handler threads."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, max_concurrent: int = MAX_CONCURRENT_REQUESTS):
        self._request_slots = threading.BoundedSemaphore(max_concurrent)
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            try:
                if hasattr(request, "sendall"):
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Type: text/plain\r\n"
                        b"Content-Length: 19\r\n"
                        b"Connection: close\r\n\r\n"
                        b"Server busy (503)\r\n"
                    )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_READ_TIMEOUT_S

    def _split_path(self):
        split = urllib.parse.urlsplit(self.path)
        norm_path = "/" + split.path.lstrip("/")
        query = urllib.parse.parse_qs(split.query)
        return norm_path, query

    def _send_security_headers(self, is_html: bool = False):
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_html:
            self.send_header("Content-Security-Policy", CSP_POLICY)

    def _check_origin_and_content_type(self, require_json: bool = True) -> None:
        """Prevent cross-origin browser CSRF writes on state-changing routes.

        Allows:
        - Non-browser API clients (no Origin header)
        - Same-origin browser requests matching Host or X-Forwarded-Host
        - Authenticated Home Assistant Supervisor Ingress requests (X-Ingress-Path from Supervisor IP)
        Rejects:
        - Cross-origin browser writes (403)
        - Non-JSON simple-request CSRF payloads such as text/plain (415)
        """
        origin = self.headers.get("Origin")
        if origin:
            peer_ip = self.client_address[0] if self.client_address else ""
            is_trusted_ingress = bool(self.headers.get("X-Ingress-Path")) and peer_ip in TRUSTED_INGRESS_PEERS
            if not is_trusted_ingress:
                accepted_hosts: set[str] = set()
                raw_host = (self.headers.get("Host") or "").strip().lower()
                if raw_host:
                    accepted_hosts.add(raw_host)
                raw_fwd_host = (self.headers.get("X-Forwarded-Host") or "").split(",", 1)[0].strip().lower()
                if raw_fwd_host:
                    accepted_hosts.add(raw_fwd_host)

                parsed_origin = urllib.parse.urlsplit(origin)
                origin_netloc = parsed_origin.netloc.lower()
                if not origin_netloc or origin_netloc not in accepted_hosts:
                    raise RequestValidationError(403, "Cross-origin request rejected")

        if require_json:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype and ctype != "application/json":
                raise RequestValidationError(415, "Content-Type must be application/json")
            if origin and not ctype:
                raise RequestValidationError(415, "Content-Type must be application/json")

    def _serve_static(self, norm_path: str, head_only: bool = False):
        entry = STATIC_ALLOWLIST.get(norm_path)
        if not entry:
            self.send_error(404, "Not Found")
            return
        rel_path, content_type = entry
        file_path = (WEBUI_ROOT / rel_path).resolve()
        try:
            file_path.relative_to(WEBUI_ROOT.resolve())
        except ValueError:
            self.send_error(403, "Forbidden")
            return
        if not file_path.is_file():
            self.send_error(404, "Asset not found")
            return

        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers(is_html=content_type.startswith("text/html"))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self):
        norm_path, _ = self._split_path()
        if norm_path in STATIC_ALLOWLIST:
            self._serve_static(norm_path, head_only=True)
            return
        self.send_error(404, "Not Found")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_security_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def write_chunk(self, data: bytes):
        if not data:
            return
        header = f"{len(data):X}\r\n".encode("latin1")
        self.wfile.write(header + data + b"\r\n")
        self.wfile.flush()

    def finish_chunked(self):
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def stream_session(self, session: dict, start_offset: int = 0):
        """Stream chunks from session to connected HTTP client using chunked transfer encoding."""
        # Long-running generations can exceed the 30s request-read timeout
        self.connection.settimeout(600.0)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("X-Message-ID", session["id"])
        self._send_security_headers()
        self.end_headers()

        cursor = max(0, start_offset)
        try:
            while True:
                chunks_to_send = []
                is_done = False

                with session["condition"]:
                    if cursor < len(session["chunks"]):
                        chunks_to_send = session["chunks"][cursor:]
                        cursor += len(chunks_to_send)
                    elif session["done"]:
                        is_done = True
                    else:
                        session["condition"].wait(timeout=1.0)
                        if cursor < len(session["chunks"]):
                            chunks_to_send = session["chunks"][cursor:]
                            cursor += len(chunks_to_send)
                        if session["done"] and cursor >= len(session["chunks"]):
                            is_done = True

                for chunk in chunks_to_send:
                    self.write_chunk(chunk)

                if is_done:
                    self.finish_chunked()
                    self.close_connection = True
                    break

        except (BrokenPipeError, ConnectionResetError, OSError):
            # Client disconnected mid-stream (mobile 5G drop / page reload);
            # background worker keeps running to completion.
            self.close_connection = True
        finally:
            self.close_connection = True
            try:
                self.connection.settimeout(REQUEST_READ_TIMEOUT_S)
            except OSError:
                pass

    def _read_exact_with_deadline(self, length: int, deadline: float) -> bytes:
        buf = bytearray()
        remaining = length
        while remaining > 0:
            time_left = deadline - time.monotonic()
            if time_left <= 0:
                raise RequestValidationError(408, "Request upload timed out")
            self.connection.settimeout(time_left)
            try:
                read_fn = getattr(self.rfile, "read1", self.rfile.read)
                piece = read_fn(min(remaining, 65536))
            except TimeoutError as exc:
                raise RequestValidationError(408, "Request upload timed out") from exc
            if not piece:
                raise RequestValidationError(400, "Unexpected EOF reading request body")
            buf.extend(piece)
            remaining -= len(piece)
        return bytes(buf)

    def _readline_with_deadline(self, max_len: int, deadline: float) -> bytes:
        line = bytearray()
        while len(line) < max_len:
            time_left = deadline - time.monotonic()
            if time_left <= 0:
                raise RequestValidationError(408, "Request upload timed out")
            self.connection.settimeout(time_left)
            try:
                read_fn = getattr(self.rfile, "read1", self.rfile.read)
                ch = read_fn(1)
            except TimeoutError as exc:
                raise RequestValidationError(408, "Request upload timed out") from exc
            if not ch:
                raise RequestValidationError(400, "Unexpected EOF reading chunked framing")
            line.extend(ch)
            if ch == b"\n":
                return bytes(line)
        raise RequestValidationError(400, "Chunked framing line exceeds limit")

    def _read_request_body(self) -> bytes:
        deadline = time.monotonic() + REQUEST_READ_TIMEOUT_S
        try:
            transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
            if "chunked" in transfer_encoding:
                buf = bytearray()
                while True:
                    raw_size_line = self._readline_with_deadline(128, deadline)
                    if not raw_size_line.endswith(b"\r\n"):
                        raise RequestValidationError(400, "Malformed chunk size line")
                    size_token = raw_size_line[:-2].split(b";", 1)[0]
                    if not re.fullmatch(rb"[0-9A-Fa-f]+", size_token):
                        raise RequestValidationError(400, "Invalid chunk size")
                    chunk_len = int(size_token, 16)
                    if chunk_len == 0:
                        # Consume optional trailer headers until terminating blank CRLF line
                        for _ in range(32):
                            trailer_line = self._readline_with_deadline(1024, deadline)
                            if not trailer_line.endswith(b"\r\n"):
                                raise RequestValidationError(400, "Malformed chunk trailer")
                            if trailer_line == b"\r\n":
                                return bytes(buf)
                        raise RequestValidationError(400, "Too many chunk trailers")
                    if len(buf) + chunk_len > MAX_REQUEST_BODY_BYTES:
                        raise RequestValidationError(413, "Request body too large")
                    buf.extend(self._read_exact_with_deadline(chunk_len, deadline))
                    crlf = self._read_exact_with_deadline(2, deadline)
                    if crlf != b"\r\n":
                        raise RequestValidationError(400, "Missing CRLF after chunk payload")

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                return b""
            try:
                content_length = int(raw_len)
            except ValueError as exc:
                raise RequestValidationError(400, "Invalid Content-Length") from exc
            if content_length < 0:
                raise RequestValidationError(400, "Negative Content-Length")
            if content_length > MAX_REQUEST_BODY_BYTES:
                raise RequestValidationError(413, "Request body too large")
            if content_length > 0:
                return self._read_exact_with_deadline(content_length, deadline)
            return b""
        finally:
            try:
                self.connection.settimeout(REQUEST_READ_TIMEOUT_S)
            except OSError:
                pass

    def do_GET(self):
        norm_path, query = self._split_path()

        if norm_path == "/api/chat_resume":
            message_ids = query.get("id", [])
            offsets = query.get("offset", ["0"])
            if not message_ids:
                self.send_error(400, "Missing 'id' parameter")
                return

            message_id = validate_message_id(message_ids[0])
            if not message_id:
                self.send_error(400, "Invalid 'id' parameter")
                return

            try:
                start_offset = max(0, int(offsets[0]))
            except ValueError:
                start_offset = 0

            session = session_manager.get(message_id)
            if not session:
                self.send_error(404, "Session not found or expired")
                return

            self.stream_session(session, start_offset=start_offset)
            return

        if norm_path in STATIC_ALLOWLIST:
            self._serve_static(norm_path)
            return

        if norm_path.startswith("/api/") or norm_path.startswith("/v1/"):
            safe_path = validate_api_path(norm_path)
            if not safe_path:
                self.send_error(400, "Invalid API path")
                return
            self.proxy_request("GET", safe_path)
            return

        self.send_error(404, "Not Found")

    def do_POST(self):
        norm_path, _ = self._split_path()
        safe_path = validate_api_path(norm_path)
        if not safe_path:
            if norm_path.startswith("/api/") or norm_path.startswith("/v1/"):
                self.send_error(400, "Invalid API path")
            else:
                self.send_error(404, "Not Found")
            return

        try:
            self._check_origin_and_content_type(require_json=True)
            body = self._read_request_body()
        except RequestValidationError as err:
            self.close_connection = True
            self.send_error(err.status_code, err.message)
            return

        if safe_path == "/api/chat":
            try:
                payload = json.loads(body.decode("utf-8")) if body else {}
                if not isinstance(payload, dict):
                    self.send_error(400, "JSON body must be an object")
                    return
            except Exception:
                self.send_error(400, "Invalid JSON body")
                return

            raw_msg_id = payload.get("message_id")
            if raw_msg_id is not None:
                message_id = validate_message_id(raw_msg_id)
                if not message_id:
                    self.send_error(400, "Invalid message_id")
                    return
            else:
                message_id = None

            # If client requests streaming or provides message_id, use background worker
            if payload.get("stream", True) or message_id:
                if not message_id:
                    message_id = f"msg_{uuid.uuid4().hex}"

                canonical = {k: v for k, v in payload.items() if k != "message_id"}
                request_hash = hashlib.sha256(
                    json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest()

                model_name = str(payload.get("model", ""))
                session, outcome = session_manager.prepare_and_claim(
                    message_id,
                    model=model_name,
                    request_hash=request_hash,
                )
                if outcome == "conflict":
                    self.send_error(409, "message_id already used for a different request")
                    return
                if outcome == "saturated" or session is None:
                    self.send_error(503, "Too many concurrent chat sessions")
                    return
                if outcome == "claimed":
                    worker = threading.Thread(
                        target=start_chat_worker,
                        args=(session, body, dict(self.headers), OLLAMA_URL, session_manager),
                        daemon=True,
                    )
                    worker.start()

                self.stream_session(session, start_offset=0)
                return

            self.proxy_request("POST", safe_path, body=body)
            return

        self.proxy_request("POST", safe_path, body=body)

    def do_DELETE(self):
        norm_path, _ = self._split_path()
        safe_path = validate_api_path(norm_path)
        if not safe_path:
            if norm_path.startswith("/api/") or norm_path.startswith("/v1/"):
                self.send_error(400, "Invalid API path")
            else:
                self.send_error(404, "Not Found")
            return

        try:
            self._check_origin_and_content_type(require_json=False)
            body = self._read_request_body()
        except RequestValidationError as err:
            self.close_connection = True
            self.send_error(err.status_code, err.message)
            return

        self.proxy_request("DELETE", safe_path, body=body)

    def proxy_request(self, method: str, norm_path: str, body: bytes | None = None):
        url = f"{OLLAMA_URL}{norm_path}"
        try:
            headers = _filter_upstream_headers(dict(self.headers))
            resp = requests.request(method, url, data=body, headers=headers, stream=False, timeout=300)

            self.send_response(resp.status_code)
            content = resp.content
            for key, value in resp.headers.items():
                if key.lower() not in (
                    "content-encoding",
                    "transfer-encoding",
                    "content-length",
                    "connection",
                    "access-control-allow-origin",
                ):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(content)))
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(content)

        except Exception as e:
            print(f"Proxy error ({method} {norm_path}): {e}", file=sys.stderr)
            self.send_error(502, "Upstream Ollama proxy error")


if __name__ == "__main__":
    with BoundedThreadingTCPServer(("", PORT), ProxyHandler, max_concurrent=MAX_CONCURRENT_REQUESTS) as httpd:
        print(f"Serving UI on port {PORT} from {WEBUI_ROOT}")
        httpd.serve_forever()
