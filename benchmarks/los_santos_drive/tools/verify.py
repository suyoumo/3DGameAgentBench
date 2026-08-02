#!/usr/bin/env python3
"""Serve and verify the Los Santos Drive benchmark package in a real browser.

Same pattern as benchmarks/apex_circuit/tools/verify.py: build if needed, serve the
reference package at / and benchmarks/ at /assets/, then probe boot + driving input
with Playwright and report console/liveness/state facts.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import pathlib
import socketserver
import subprocess
import sys
import threading

from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
REPO = ROOT.parents[1]
REF = ROOT / 'reference'
BENCH = REPO / 'benchmarks'
SHOTS = ROOT / 'shots'

MIME = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.glb': 'model/gltf-binary',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.hdr': 'application/octet-stream',
    '.wasm': 'application/wasm',
}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def _resolve(self, url_path: str) -> pathlib.Path | None:
        path = url_path.split('?', 1)[0].split('#', 1)[0]
        if path.startswith('/assets/'):
            base, rel = BENCH, path[len('/assets/'):]
        else:
            base, rel = REF, path.lstrip('/') or 'index.html'
        try:
            target = (base / rel).resolve()
        except (OSError, ValueError):
            return None
        if not target.is_relative_to(base.resolve()):
            return None
        if target.is_dir():
            target = target / 'index.html'
        return target if target.is_file() else None

    def do_GET(self) -> None:  # noqa: N802
        target = self._resolve(self.path)
        if target is None:
            self.send_error(404, 'Not Found')
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', MIME.get(target.suffix.lower(), 'application/octet-stream'))
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        msg = fmt % args
        if ' 404 ' in msg or ' 500 ' in msg:
            sys.stderr.write(f'[verify-server] {msg}\n')


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8897)
    ap.add_argument('--headful', action='store_true')
    args = ap.parse_args()

    if not (REF / 'index.html').exists() or not (REF / 'engine').exists():
        subprocess.run([sys.executable, str(ROOT / 'tools' / 'build.py')], check=True)
    SHOTS.mkdir(parents=True, exist_ok=True)

    server = Server(('127.0.0.1', args.port), functools.partial(Handler))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{args.port}/'
    console_errors, page_errors, failed = [], [], []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=not args.headful, args=[
                '--use-angle=metal', '--enable-unsafe-swiftshader',
                '--enable-gpu-rasterization', '--ignore-gpu-blocklist',
                '--autoplay-policy=no-user-gesture-required',
            ])
            page = browser.new_page(viewport={'width': 1600, 'height': 900})
            page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)
            page.on('pageerror', lambda e: page_errors.append(str(e).split('\n')[0]))
            page.on('response', lambda r: failed.append(f'HTTP {r.status} {r.url}') if r.status >= 400 else None)

            page.goto(url, wait_until='load', timeout=90000)
            page.wait_for_timeout(6000)
            page.screenshot(path=str(SHOTS / 'ls_boot.png'))
            before = page.evaluate('() => window.__arena_state ?? null')
            page.keyboard.down('KeyW')
            page.wait_for_timeout(3000)
            page.keyboard.up('KeyW')
            page.wait_for_timeout(500)
            page.screenshot(path=str(SHOTS / 'ls_after_w.png'))
            after = page.evaluate('() => window.__arena_state ?? null')
            browser.close()

        print(json.dumps({
            'url': url, 'console_errors': console_errors[:10], 'page_errors': page_errors[:10],
            'failed_requests': failed[:10], 'state_before': before, 'state_after': after,
        }, indent=2, ensure_ascii=False))
        moved = (before and after and
                 abs(after.get('player_x', 0) - before.get('player_x', 0)) +
                 abs(after.get('player_z', 0) - before.get('player_z', 0)) > 1)
        return 0 if not console_errors and not page_errors and not failed and moved else 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


if __name__ == '__main__':
    raise SystemExit(main())
