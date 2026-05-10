"""HTTP server that combines static viewer hosting with the commute proxy.

Run via the CLI:

    py -3 -m nyc_housing.cli serve --port 8000

The same process serves:

- ``GET /<anything>`` from ``outputs/`` (and ``web/`` as a fallback so the
  source viewer works pre-build).
- ``GET /api/routing-info`` so the client knows which provider is configured.
- ``POST /api/commute-matrix`` to batch travel-time lookups behind the
  server-held API key.

We deliberately stick to ``http.server`` from the stdlib so the only new
runtime dependency is ``requests`` (already in ``requirements.txt``).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable

from . import config, routing_proxy


logger = logging.getLogger(__name__)

# Reasonable per-IP throughput cap; protects API quota even if the client has
# a bug. 30 requests / 10 s easily covers a normal page load with batching.
_RATE_WINDOW_S = 10.0
_RATE_LIMIT = 30
_MAX_BODY_BYTES = 256 * 1024
_MAX_ORIGINS_PER_CALL = 200


def _safe_static_root() -> Path:
    """Pick the right directory to serve static files from.

    Prefer ``outputs/`` (where ``unified.geojson`` lives) so a fresh checkout
    serves the same files Docker's nginx would. If a file is missing there,
    fall back to ``web/`` so editing the source dashboard still works in dev.
    """

    if config.OUTPUT_DIR.is_dir():
        return config.OUTPUT_DIR
    return config.WEB_SRC_DIR


class _RateLimiter:
    """Tiny in-process sliding-window rate limiter, keyed by client IP."""

    def __init__(self, window_s: float, limit: int) -> None:
        self._window = window_s
        self._limit = limit
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            cutoff = now - self._window
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self._limit:
                return False
            bucket.append(now)
            return True


class CommuteHandler(SimpleHTTPRequestHandler):
    """File server with two small JSON API routes bolted on."""

    rate_limiter = _RateLimiter(_RATE_WINDOW_S, _RATE_LIMIT)
    static_root = str(_safe_static_root())
    fallback_root = str(config.WEB_SRC_DIR)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=self.static_root, **kwargs)

    # The default access log spams stdout; route through ``logging`` instead.
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        logger.info("%s - %s", self.address_string(), format % args)

    # ---- helpers --------------------------------------------------------

    def _send_json(self, status: HTTPStatus, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _client_key(self) -> str:
        return self.client_address[0] if self.client_address else "?"

    def _read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None
        if length <= 0 or length > _MAX_BODY_BYTES:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    # ---- routes ---------------------------------------------------------

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/routing-info":
            self._send_json(HTTPStatus.OK, routing_proxy.provider_info())
            return
        if self.path.startswith("/api/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown api route"})
            return
        # Static file: try outputs/, then web/ as a fallback for files the
        # build hasn't produced yet (e.g. running before `cli build`).
        served = self._serve_static(self.static_root)
        if not served:
            self._serve_static(self.fallback_root, send_404=True)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/commute-matrix":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown api route"})
            return
        if not self.rate_limiter.allow(self._client_key()):
            self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate limit"})
            return
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid json body"})
            return
        try:
            origins = _coerce_origins(body.get("origins"))
            dest = _coerce_pair(body.get("destination"))
            mode = routing_proxy._normalize_mode(body.get("mode") or "transit")
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        if not origins:
            self._send_json(HTTPStatus.OK, {"minutes": [], "distance_m": [], "approximate": True, "provider": routing_proxy.get_provider().name})
            return
        departure = body.get("departure_iso") or body.get("departure_time")
        if departure is not None and not isinstance(departure, str):
            departure = None

        try:
            results = routing_proxy.get_provider().commute_matrix(
                origins=origins, destination=dest, mode=mode, departure_iso=departure,
            )
        except Exception as exc:
            logger.exception("Routing provider raised")
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": f"provider error: {exc}"})
            return

        provider = routing_proxy.get_provider()
        self._send_json(HTTPStatus.OK, {
            "minutes": [r.minutes for r in results],
            "distance_m": [r.distance_m for r in results],
            "approximate": provider.approximate,
            "provider": provider.name,
        })

    # ---- static helpers ------------------------------------------------

    def _serve_static(self, root: str, send_404: bool = False) -> bool:
        path = self.translate_path(self.path)
        # translate_path uses self.directory; re-resolve relative to root.
        rel = self.path.lstrip("/").split("?", 1)[0].split("#", 1)[0]
        candidate = (Path(root) / rel) if rel else Path(root) / "index.html"
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            if send_404:
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return False
        try:
            data = candidate.read_bytes()
        except OSError as exc:
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
            return True
        self.send_response(HTTPStatus.OK)
        ctype = self.guess_type(str(candidate))
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)
        return True


def _coerce_pair(value) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("expected [lat, lon] pair")
    lat, lon = value
    if not (isinstance(lat, (int, float)) and isinstance(lon, (int, float))):
        raise ValueError("coordinates must be numeric")
    return float(lat), float(lon)


def _coerce_origins(value) -> list[tuple[float, float]]:
    if not isinstance(value, list):
        raise ValueError("origins must be a list of [lat, lon] pairs")
    if len(value) > _MAX_ORIGINS_PER_CALL:
        raise ValueError(f"too many origins (max {_MAX_ORIGINS_PER_CALL})")
    out: list[tuple[float, float]] = []
    for v in value:
        out.append(_coerce_pair(v))
    return out


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Block forever serving requests. Returns on Ctrl+C."""

    # Configure logging for ad-hoc CLI use; library callers can override.
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="[serve] %(asctime)s %(levelname)s %(message)s",
        )

    routing_proxy.get_provider()  # surface key / config issues at startup
    static_root = _safe_static_root()
    CommuteHandler.static_root = str(static_root)
    server = ThreadingHTTPServer((host, port), CommuteHandler)
    info = routing_proxy.provider_info()
    logger.info(
        "Serving %s on http://%s:%d (routing provider: %s, approximate=%s)",
        static_root, host, port, info["provider"], info["approximate"],
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down.")
    finally:
        server.server_close()
