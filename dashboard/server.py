#!/usr/bin/env python3
"""Servidor web local (solo 127.0.0.1:8788) para panel biometrico BioSync + Intervals.icu.

Seguridad:
- Escucha exclusivamente en loopback (aislado de `tailscale serve` en 8787).
- Validacion estricta de Host (anti DNS-rebinding), Fetch Metadata (Sec-Fetch-Site),
  Origin y token CSRF por sesion para escrituras/acciones POST.
- CSP estricta con nonce por peticion, Trusted Types, COOP/CORP/X-Frame-Options/nosniff.
- Sin dependencias externas ni CDNs; actualiza en vivo via Server-Sent Events (SSE).
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text  # noqa: E402
from dashboard.metrics import (  # noqa: E402
    SAFE_ID_RE,
    build_agent_brief_markdown,
    build_overview,
    compute_data_version,
    load_activity_detail,
    save_athlete_profile,
    save_journal_entry,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_POST_BYTES = 16 * 1024  # 16 KiB
MAX_SSE_CLIENTS = 6
SOCKET_TIMEOUT_SECS = 15.0
SYNC_TIMEOUT_SECS = 35

ALLOWED_STATIC: dict[str, tuple[str, str]] = {
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/static/fonts/inter-var-latin.woff2": ("fonts/inter-var-latin.woff2", "font/woff2"),
    "/static/fonts/jetbrains-mono-var-latin.woff2": ("fonts/jetbrains-mono-var-latin.woff2", "font/woff2"),
}


class LocalDashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16


def _read_exact(stream: Any, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(min(remaining, 16384))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def make_handler(
    data_dir: Path,
    port: int,
    csrf_token: str,
    stop_event: threading.Event,
    static_dir: Path = STATIC_DIR,
) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"}

    journal_lock = threading.Lock()
    sync_lock = threading.Lock()
    sse_slots = threading.BoundedSemaphore(MAX_SSE_CLIENTS)

    class DashboardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = SOCKET_TIMEOUT_SECS

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(self.timeout)

        def log_message(self, fmt: str, *args: Any) -> None:
            ts = datetime.now().strftime("%H:%M:%S")
            sys.stdout.write(f"[{ts}] {self.address_string()} - {fmt % args}\n")
            sys.stdout.flush()

        def _common_headers(self, csp: str | None = None) -> None:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
            self.send_header("Vary", "Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site")
            if csp:
                self.send_header("Content-Security-Policy", csp)

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            csp: str | None = None,
            cache_control: str = "no-store",
        ) -> None:
            if status >= 400:
                self.close_connection = True
            self.send_response(status)
            self._common_headers(csp=csp)
            if status >= 400:
                self.send_header("Connection", "close")
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, body, "application/json; charset=utf-8")

        def _check_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:
                self._send_json(403, {"error": "forbidden_host"})
                return False
            return True

        def _check_fetch_metadata(self, allow_navigate: bool) -> bool:
            site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
            dest = (self.headers.get("Sec-Fetch-Dest") or "").strip().lower()
            if not site:
                return True
            if site in ("same-origin", "none"):
                return True
            if (
                allow_navigate
                and site == "cross-site"
                and mode == "navigate"
                and self.command == "GET"
                and dest not in ("object", "embed", "iframe")
            ):
                return True
            self._send_json(403, {"error": "forbidden_fetch_metadata"})
            return False

        def _check_csrf_and_origin(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip().lower()
            if not origin or origin not in allowed_origins:
                self._send_json(403, {"error": "forbidden_origin"})
                return False
            provided = (self.headers.get("X-CSRF-Token") or "").strip()
            if not provided or not hmac.compare_digest(provided, csrf_token):
                self._send_json(403, {"error": "invalid_csrf_token"})
                return False
            return True

        def _serve_index(self) -> None:
            index_path = static_dir / "index.html"
            if not index_path.is_file():
                self._send_json(500, {"error": "missing_index_html"})
                return
            nonce = secrets.token_urlsafe(18)
            html = index_path.read_text(encoding="utf-8")
            html = html.replace("__CSP_NONCE__", nonce).replace("__CSRF_TOKEN__", csrf_token)
            csp = "; ".join(
                [
                    "default-src 'self'",
                    f"script-src 'nonce-{nonce}' 'strict-dynamic'",
                    "style-src 'self'",
                    "font-src 'self'",
                    "img-src 'self' data:",
                    "connect-src 'self'",
                    "object-src 'none'",
                    "base-uri 'none'",
                    "frame-ancestors 'none'",
                    "form-action 'self'",
                    "require-trusted-types-for 'script'",
                ]
            )
            self._send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8", csp=csp)

        def _serve_sse(self) -> None:
            if not sse_slots.acquire(blocking=False):
                self._send_json(503, {"error": "too_many_event_streams"})
                return
            try:
                self.connection.settimeout(None)
                self.send_response(200)
                self._common_headers()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                last_ver = compute_data_version(data_dir)
                init_msg = f"event: ready\ndata: {json.dumps({'version': last_ver})}\n\n"
                self.wfile.write(init_msg.encode("utf-8"))
                self.wfile.flush()

                ticks = 0
                while not stop_event.is_set():
                    if stop_event.wait(2.0):
                        break
                    ticks += 1
                    cur_ver = compute_data_version(data_dir)
                    if cur_ver != last_ver:
                        last_ver = cur_ver
                        msg = f"event: update\ndata: {json.dumps({'version': cur_ver})}\n\n"
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                        ticks = 0
                    elif ticks >= 10:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        ticks = 0
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                sse_slots.release()

        def do_HEAD(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlparse(self.path).path
            if path in ("/", "/index.html", "/api/health") or path in ALLOWED_STATIC:
                self.send_response(200)
                self._common_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self._common_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(404)
            self._common_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlparse(self.path).path

            if path == "/favicon.ico":
                self.send_response(204)
                self._common_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path == "/" or path == "/index.html":
                if not self._check_fetch_metadata(allow_navigate=True):
                    return
                self._serve_index()
                return

            if path in ALLOWED_STATIC:
                if not self._check_fetch_metadata(allow_navigate=False):
                    return
                fname, ctype = ALLOWED_STATIC[path]
                fpath = static_dir / fname
                if not fpath.is_file():
                    self._send_json(404, {"error": "not_found"})
                    return
                self._send_bytes(200, fpath.read_bytes(), ctype, cache_control="no-cache")
                return

            if not self._check_fetch_metadata(allow_navigate=False):
                return

            if path == "/api/health":
                self._send_json(200, {"status": "ok", "version": compute_data_version(data_dir)})
                return

            if path == "/api/overview":
                try:
                    overview = build_overview(data_dir)
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[error] /api/overview: {exc}\n")
                    sys.stderr.flush()
                    self._send_json(500, {"error": "overview_failed"})
                    return
                self._send_json(200, overview)
                return

            if path.startswith("/api/activity/"):
                act_id = path[len("/api/activity/") :].strip("/")
                if not SAFE_ID_RE.match(act_id):
                    self._send_json(400, {"error": "invalid_activity_id"})
                    return
                detail = load_activity_detail(data_dir, act_id)
                if detail is None:
                    self._send_json(404, {"error": "activity_not_found"})
                    return
                self._send_json(200, detail)
                return

            if path == "/api/agent-brief":
                try:
                    overview = build_overview(data_dir)
                    md = build_agent_brief_markdown(overview)
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[error] GET /api/agent-brief: {exc}\n")
                    sys.stderr.flush()
                    self._send_json(500, {"error": "brief_failed"})
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "generated_at": overview.get("generated_at"),
                        "markdown": md,
                    },
                )
                return

            if path == "/api/events":
                self._serve_sse()
                return

            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            if not self._check_fetch_metadata(allow_navigate=False):
                return
            if not self._check_csrf_and_origin():
                return

            path = urlparse(self.path).path

            if path == "/api/athlete-profile":
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                if length <= 0 or length > MAX_POST_BYTES:
                    self._send_json(413 if length > MAX_POST_BYTES else 400, {"error": "invalid_body_size"})
                    return
                raw = _read_exact(self.rfile, length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid_json"})
                    return
                if not isinstance(body, dict):
                    self._send_json(400, {"error": "expected_json_object"})
                    return
                with journal_lock:
                    try:
                        profile = save_athlete_profile(data_dir, body)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                self._send_json(200, {"ok": True, "profile": profile, "version": compute_data_version(data_dir)})
                return

            if path == "/api/journal":
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json(400, {"error": "invalid_content_length"})
                    return
                if length <= 0 or length > MAX_POST_BYTES:
                    self._send_json(413 if length > MAX_POST_BYTES else 400, {"error": "invalid_body_size"})
                    return
                raw = _read_exact(self.rfile, length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid_json"})
                    return
                if not isinstance(body, dict):
                    self._send_json(400, {"error": "expected_json_object"})
                    return
                with journal_lock:
                    try:
                        res = save_journal_entry(data_dir, body)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                self._send_json(200, {"ok": True, **res, "version": compute_data_version(data_dir)})
                return

            if path == "/api/sync-intervals":
                if not sync_lock.acquire(blocking=False):
                    self._send_json(409, {"error": "sync_already_running"})
                    return
                try:
                    script = ROOT / "intervals" / "sync_intervals.py"
                    cmd = [
                        sys.executable,
                        str(script),
                        "--days",
                        "30",
                        "--streams",
                        "--max-streams",
                        "20",
                        "--data-dir",
                        str(data_dir),
                    ]
                    proc = subprocess.run(
                        cmd,
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=SYNC_TIMEOUT_SECS,
                        check=False,
                    )
                    out_lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
                    err_lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
                    if proc.returncode != 0:
                        if err_lines:
                            sys.stderr.write(f"[error] sync_intervals: {err_lines[-1]}\n")
                            sys.stderr.flush()
                        self._send_json(
                            502,
                            {
                                "ok": False,
                                "error": "intervals_sync_failed",
                                "message": "Error al sincronizar Intervals.icu; revisa la consola local.",
                            },
                        )
                        return
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "message": (out_lines[0] if out_lines else "Intervals.icu actualizado.")[:200],
                            "version": compute_data_version(data_dir),
                        },
                    )
                except subprocess.TimeoutExpired:
                    self._send_json(504, {"ok": False, "error": "intervals_sync_timeout"})
                finally:
                    sync_lock.release()
                return

            if path == "/api/agent-brief":
                try:
                    overview = build_overview(data_dir)
                    md = build_agent_brief_markdown(overview)
                    brief_path = data_dir / "latest_brief.md"
                    atomic_write_text(brief_path, md, mode=0o600)
                except Exception as exc:  # noqa: BLE001
                    sys.stderr.write(f"[error] POST /api/agent-brief: {exc}\n")
                    sys.stderr.flush()
                    self._send_json(500, {"error": "brief_save_failed"})
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "generated_at": overview.get("generated_at"),
                        "saved_file": brief_path.name,
                        "markdown": md,
                    },
                )
                return

            self._send_json(404, {"error": "not_found"})

    return DashboardHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Panel biometrico local BioSync + Intervals.icu (solo loopback)")
    parser.add_argument("--host", default="127.0.0.1", help="Solo loopback permitido (127.0.0.1)")
    parser.add_argument("--port", type=int, default=8788, help="Puerto local (por defecto 8788)")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        sys.stderr.write("Error: por privacidad, el panel solo escucha en loopback (127.0.0.1).\n")
        return 1

    csrf_token = secrets.token_urlsafe(32)
    stop_event = threading.Event()
    handler = make_handler(args.data_dir, args.port, csrf_token, stop_event)
    server = LocalDashboardServer((args.host, args.port), handler)

    def _shutdown(_signum: int, _frame: Any) -> None:
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    sys.stdout.write(f"Panel biometrico local listo en http://{args.host}:{args.port} (aislado de Tailscale)\n")
    sys.stdout.write(f"Leyendo datos sin GPS desde: {args.data_dir}\n")
    sys.stdout.flush()

    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop_event.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
