#!/usr/bin/env python3
"""Play server for the Los Santos Drive benchmark package.

Serves the runnable reference package for a human to play in a normal browser:

    /assets/<path>  ->  <repo>/benchmarks/<path>      (vendored three.js, shared GLBs, textures)
    /<path>         ->  benchmarks/los_santos_drive/reference/<path>

Usage:
    .venv/bin/python benchmarks/los_santos_drive/tools/play.py            # http://127.0.0.1:8896/
    .venv/bin/python benchmarks/los_santos_drive/tools/play.py --port 9000
    .venv/bin/python benchmarks/los_santos_drive/tools/play.py --checkpoint 3   # play an earlier turn

--checkpoint N serves golden/cpN_index.html as the entry page instead of the final reference,
so you can feel each change turn (1=core driving, 2=+police, 3=+on-foot, 4=KeyM missions,
5=reputation economy). Default is the final reference build.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import mimetypes
import pathlib
import socketserver
import subprocess
import sys
import webbrowser

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
REPO = ROOT.parents[1]
REF = ROOT / "reference"
GOLDEN = ROOT / "golden"
BENCH = REPO / "benchmarks"

for ext, mime in {
    ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".hdr": "image/vnd.radiance",
    ".js": "text/javascript", ".mjs": "text/javascript", ".wasm": "application/wasm",
    ".ktx2": "image/ktx2",
}.items():
    mimetypes.add_type(mime, ext)


def make_handler(game_root: pathlib.Path, entry: str):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path: str) -> str:
            clean = path.split("?", 1)[0].split("#", 1)[0]
            if clean in ("", "/"):
                return str(game_root / entry)
            if clean.startswith("/assets/"):
                root, rel = BENCH, clean[len("/assets/"):]
            else:
                root, rel = game_root, clean.lstrip("/")
            target = (root / rel).resolve()
            if not target.is_relative_to(root.resolve()):
                return str(root)
            if target.is_dir():
                idx = target / "index.html"
                if idx.exists():
                    return str(idx)
            return str(target)

        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store, must-revalidate")
            super().end_headers()

        def log_message(self, fmt, *args) -> None:
            if args and isinstance(args[1], str) and args[1].startswith("2"):
                return
            super().log_message(fmt, *args)

    return Handler


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8896)
    ap.add_argument("--checkpoint", type=int, default=None, choices=[1, 2, 3, 4, 5],
                    help="play a specific change turn's golden build instead of the final reference")
    ap.add_argument("--no-open", action="store_true", help="do not auto-open the browser")
    args = ap.parse_args()

    if not (REF / "index.html").exists():
        print("[play] reference build missing — running tools/build.py first")
        subprocess.run([sys.executable, str(HERE / "build.py")], check=True)

    if args.checkpoint:
        game_root, entry = GOLDEN, f"cp{args.checkpoint}_index.html"
        label = f"checkpoint {args.checkpoint} golden"
    else:
        game_root, entry = REF, "index.html"
        label = "final reference"

    url = f"http://127.0.0.1:{args.port}/"
    handler = make_handler(game_root, entry)
    with Server(("127.0.0.1", args.port), functools.partial(handler)) as httpd:
        print(f"[play] Los Santos Drive ({label})  →  {url}")
        print("[play] WASD 开车 · Space 手刹 · F 上下车 · M 接任务 · R 复位 · Ctrl-C 停止")
        if not args.no_open:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[play] stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
