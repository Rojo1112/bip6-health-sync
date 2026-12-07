#!/usr/bin/env python3
"""Receptor HTTP local endurecido para snapshots biometricos de Amazfit Bip 6 (sin GPS).

Seguridad y fiabilidad:
- Escucha en 127.0.0.1:8787 por defecto (detras de `tailscale serve`).
- Autenticacion por token en tiempo constante (X-Sync-Token o Bearer).
- Eliminacion de campos GPS/ubicacion/altitud/clima con limite de profundidad JSON.
- Concurrencia acotada, timeout por socket, rate-limit, cuota de disco y apagado limpio SIGTERM.
- Escrituras atomicas con permisos 0600/0700, formato compacto y deduplicacion por SHA-256.
"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_utils import atomic_write_text, ensure_private_dir, load_dotenv, strip_gps  # noqa: E402

MAX_BODY_BYTES = 2 * 1024 * 1024       # 2 MiB por peticion
MAX_CONCURRENT_REQUESTS = 8
SOCKET_TIMEOUT_SECS = 15.0
RATE_LIMIT_MAX = 30                    # peticiones POST por ventana
RATE_LIMIT_WINDOW_SECS = 60.0
MAX_DATA_DIR_BYTES = 100 * 1024 * 1024  # 100 MiB cuota total en data/
MAX_HISTORY_BYTES = 20 * 1024 * 1024    # 20 MiB antes de rotar watch_history.jsonl


def _payload_fingerprint(clean_payload: dict[str, Any]) -> str:
    """Hash determinista del contenido biometrico ignorando collected_at_ms."""
    body = {k: v for k, v in clean_payload.items() if k != "collected_at_ms"}
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def _append_private_line(path: Path, line: str, max_bytes: int) -> None:
    if path.is_file():
        try:
            if path.stat().st_size >= max_bytes:
                rotated = path.with_suffix(".jsonl.1")
                os.replace(path, rotated)
        except OSError:
            pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as fh:
        fh.write((line + "\n").encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())


def _read_exact(stream: Any, length: int) -> bytes:
    chunks: list[bytes] = []
    remaining = length
    while remaining > 0:
        chunk = stream.read(min(remaining, 65536))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _load_last_fingerprint(latest_path: Path) -> tuple[str | None, str | None]:
    if not latest_path.is_file():
        return None, None
    try:
        doc = json.loads(latest_path.read_text(encoding="utf-8"))
        payload = doc.get("payload")
        if isinstance(payload, dict):
            return _payload_fingerprint(payload), str(doc.get("saved") or latest_path.name)
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return None, None


class HardenedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16


def make_handler(token: str, data_dir: Path) -> type[BaseHTTPRequestHandler]:
    ensure_private_dir(data_dir)
    snapshots_dir = data_dir / "watch_snapshots"
    ensure_private_dir(snapshots_dir)
    latest_path = data_dir / "watch_latest.json"
    history_path = data_dir / "watch_history.jsonl"

    write_lock = threading.Lock()
    rate_lock = threading.Lock()
    req_timestamps: deque[float] = deque()
    concurrency = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
    last_state: dict[str, str | None] = {}
    fp, fname = _load_last_fingerprint(latest_path)
    last_state["fp"] = fp
    last_state["saved"] = fname

    def _allow_rate() -> bool:
        now = time.monotonic()
        with rate_lock:
            while req_timestamps and (now - req_timestamps[0]) > RATE_LIMIT_WINDOW_SECS:
                req_timestamps.popleft()
            if len(req_timestamps) >= RATE_LIMIT_MAX:
                return False
            req_timestamps.append(now)
            return True

    class BiometricsHandler(BaseHTTPRequestHandler):
        def version_string(self) -> str:
            return "Bip6Sync"
        timeout = SOCKET_TIMEOUT_SECS

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _is_authorized(self) -> bool:
            header_tok = (self.headers.get("X-Sync-Token") or "").strip()
            if not header_tok:
                auth = (self.headers.get("Authorization") or "").strip()
                if auth.lower().startswith("bearer "):
                    header_tok = auth[7:].strip()
            if not header_tok:
                return False
            return hmac.compare_digest(header_tok.encode("utf-8"), token.encode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(200, {"ok": True, "service": "bip6-health-sync"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if not concurrency.acquire(blocking=False):
                self._send_json(503, {"ok": False, "error": "server_busy"})
                return
            try:
                self._handle_post()
            finally:
                concurrency.release()

        def _handle_post(self) -> None:
            if self.path != "/ingest":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            if not _allow_rate():
                self._send_json(429, {"ok": False, "error": "rate_limited"})
                return
            if not self._is_authorized():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return

            if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                self._send_json(411, {"ok": False, "error": "chunked_not_supported"})
                return

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(411, {"ok": False, "error": "length_required"})
                return
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                return
            if length <= 0:
                self._send_json(400, {"ok": False, "error": "empty_payload"})
                return
            if length > MAX_BODY_BYTES:
                self._send_json(413, {"ok": False, "error": "payload_too_large"})
                return

            try:
                body = _read_exact(self.rfile, length)
            except TimeoutError:
                self._send_json(408, {"ok": False, "error": "read_timeout"})
                return
            except OSError:
                self._send_json(400, {"ok": False, "error": "read_error"})
                return

            if len(body) != length:
                self._send_json(400, {"ok": False, "error": "incomplete_body"})
                return

            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return

            if not isinstance(payload, dict):
                self._send_json(400, {"ok": False, "error": "expected_json_object"})
                return

            try:
                clean = strip_gps(payload)
            except (ValueError, RecursionError):
                self._send_json(400, {"ok": False, "error": "json_too_deep"})
                return

            fp_now = _payload_fingerprint(clean)
            now = datetime.now(timezone.utc).astimezone()
            received_at = now.isoformat(timespec="seconds")

            with write_lock:
                if last_state["fp"] == fp_now and last_state["saved"]:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "deduplicated": True,
                            "saved": last_state["saved"],
                            "received_at": received_at,
                        },
                    )
                    return

                if _dir_size_bytes(data_dir) >= MAX_DATA_DIR_BYTES:
                    self._send_json(507, {"ok": False, "error": "storage_quota_exceeded"})
                    return

                stamp = now.strftime("%Y-%m-%d_%H%M%S")
                snap_file = snapshots_dir / f"{stamp}.json"
                idx = 1
                while snap_file.exists():
                    snap_file = snapshots_dir / f"{stamp}_{idx}.json"
                    idx += 1

                record = {
                    "received_at": received_at,
                    "saved": snap_file.name,
                    "gps_stripped": True,
                    "payload": clean,
                }
                compact = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
                atomic_write_text(snap_file, compact + "\n", mode=0o600)
                atomic_write_text(latest_path, compact + "\n", mode=0o600)
                _append_private_line(history_path, compact, MAX_HISTORY_BYTES)
                last_state["fp"] = fp_now
                last_state["saved"] = snap_file.name

            self._send_json(
                200,
                {
                    "ok": True,
                    "deduplicated": False,
                    "saved": snap_file.name,
                    "received_at": received_at,
                },
            )

        def log_message(self, fmt: str, *args: Any) -> None:
            ts = datetime.now().strftime("%H:%M:%S")
            print(f"[{ts}] {self.client_address[0]} - {fmt % args}", flush=True)

    return BiometricsHandler


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Receptor local de biometria Bip 6 (sin GPS)")
    parser.add_argument("--host", default=os.environ.get("SYNC_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SYNC_PORT", "8787")))
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()

    if args.host not in ("127.0.0.1", "::1", "localhost"):
        print(
            f"AVISO: escuchando en {args.host} sin TLS; usa 127.0.0.1 detras de `tailscale serve`.",
            file=sys.stderr,
        )

    token = (os.environ.get("SYNC_TOKEN") or "").strip()
    if len(token) < 16:
        print(
            "Error: define SYNC_TOKEN (>= 16 caracteres) en .env o variable de entorno.\n"
            "Ejemplo: openssl rand -hex 24",
            file=sys.stderr,
        )
        return 1

    handler = make_handler(token, args.data_dir)
    httpd = HardenedThreadingHTTPServer((args.host, args.port), handler)

    def _on_sigterm(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _on_sigterm)

    print(f"Escuchando en http://{args.host}:{args.port} (POST /ingest, GET /health)", flush=True)
    print(f"Guardando snapshots sin GPS (0600) en: {args.data_dir}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
