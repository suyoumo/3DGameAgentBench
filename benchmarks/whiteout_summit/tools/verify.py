#!/usr/bin/env python3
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

ROOT = pathlib.Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
REF = ROOT / 'reference'
GOLDEN = ROOT / 'golden'
SHOTS = ROOT / 'shots'
BENCH = REPO / 'benchmarks'

MIME = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.png': 'image/png',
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
        except Exception:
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
        self.send_header('Access-Control-Allow-Origin', '*')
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


def ensure_build() -> None:
    build_py = ROOT / 'tools' / 'build.py'
    subprocess.run([str((REPO / '.venv' / 'bin' / 'python3')), str(build_py)], check=True)


def run_server(port: int):
    httpd = Server(('127.0.0.1', port), functools.partial(Handler))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8897)
    ap.add_argument('--headful', action='store_true')
    args = ap.parse_args()

    ensure_build()
    SHOTS.mkdir(parents=True, exist_ok=True)
    server, thread = run_server(args.port)
    url = f'http://127.0.0.1:{args.port}/'

    page_errors: list[str] = []
    console_errors: list[str] = []
    failed_requests: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=not args.headful,
                args=['--use-angle=metal', '--enable-unsafe-swiftshader', '--enable-gpu-rasterization', '--ignore-gpu-blocklist'],
            )
            page = browser.new_page(viewport={'width': 1440, 'height': 900}, device_scale_factor=1)
            page.on('console', lambda m: console_errors.append(f'{m.type}: {m.text}') if m.type == 'error' else None)
            page.on('pageerror', lambda e: page_errors.append(str(e).split('\n')[0]))
            page.on('requestfailed', lambda r: failed_requests.append(f'{r.method} {r.url} :: {r.failure}'))
            page.on('response', lambda r: failed_requests.append(f'HTTP {r.status} {r.url}') if r.status >= 400 else None)

            page.goto(url, wait_until='load', timeout=60000)
            page.wait_for_timeout(1000)
            boot = page.evaluate('() => window.__arena_state ?? null')
            page.keyboard.press('Enter')
            page.wait_for_timeout(2500)
            page.keyboard.down('KeyW')
            page.wait_for_timeout(2500)
            page.keyboard.up('KeyW')
            page.keyboard.down('Space')
            page.wait_for_timeout(1200)
            page.keyboard.up('Space')
            page.wait_for_timeout(800)
            after = page.evaluate('() => window.__arena_state ?? null')
            page.screenshot(path=str(SHOTS / 'whiteout_verify.png'))
            browser.close()

        report = {
            'url': url,
            'console_errors': console_errors,
            'page_errors': page_errors,
            'failed_requests': failed_requests,
            'state_boot': boot,
            'state_after': after,
            'shot': str((SHOTS / 'whiteout_verify.png').relative_to(REPO)),
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if not console_errors and not page_errors and not failed_requests and after else 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


if __name__ == '__main__':
    raise SystemExit(main())
