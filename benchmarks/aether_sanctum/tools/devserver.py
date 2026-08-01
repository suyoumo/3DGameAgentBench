#!/usr/bin/env python3
"""Minimal static server that mirrors the arena's URL contract for local iteration.

Route map (identical in shape to app/main.py):
    /assets/<path>  ->  <repo>/benchmarks/<path>      (GLBs, three.js, HDRIs, textures)
    /<path>         ->  <repo>/benchmarks/aether_sanctum/reference/<path>

Usage:  .venv/bin/python benchmarks/aether_sanctum/tools/devserver.py [--port 8899]
"""
from __future__ import annotations

import argparse
import functools
import http.server
import pathlib
import socketserver
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
BENCH = REPO / "benchmarks"
GAME = BENCH / "aether_sanctum" / "reference"

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".hdr": "application/octet-stream",
    ".exr": "application/octet-stream",
    ".ktx2": "application/octet-stream",
    ".wasm": "application/wasm",
    ".bin": "application/octet-stream",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "arena-dev/1.0"

    def _resolve(self, url_path: str) -> pathlib.Path | None:
        path = url_path.split("?", 1)[0].split("#", 1)[0]
        if path.startswith("/assets/"):
            base, rel = BENCH, path[len("/assets/"):]
        else:
            base, rel = GAME, path.lstrip("/") or "index.html"
        try:
            target = (base / rel).resolve()
        except (OSError, ValueError):
            return None
        if not target.is_relative_to(base.resolve()):
            return None
        if target.is_dir():
            target = target / "index.html"
        return target if target.is_file() else None

    def do_GET(self) -> None:  # noqa: N802
        target = self._resolve(self.path)
        if target is None:
            self.send_error(404, "Not Found")
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(target.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        target = self._resolve(self.path)
        if target is None:
            self.send_error(404, "Not Found")
            return
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(target.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(target.stat().st_size))
        self.end_headers()

    def log_message(self, fmt: str, *args) -> None:  # keep stdout quiet except errors
        msg = fmt % args
        if " 404 " in msg or " 500 " in msg:
            sys.stderr.write(f"[devserver] {msg}\n")


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128
    disable_nagle_algorithm = True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    args = ap.parse_args()
    with Server(("127.0.0.1", args.port), functools.partial(Handler)) as httpd:
        print(f"[devserver] http://127.0.0.1:{args.port}/  (game={GAME.relative_to(REPO)})", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
