#!/usr/bin/env python3
"""Zero-dependency static server for the games in this folder.

The games reference two absolute prefixes:

  /games/...    this directory  (engine, game code, downloaded art pack)
  /assets/...   ../benchmarks/  (vendored three.js r185 + the repo's GLB pool)

which is exactly what the FastAPI app already serves, so a game file works unchanged under
either server. This one exists so you can play them with nothing installed:

  python3 games/serve.py            # http://localhost:8800
  python3 games/serve.py --port 9000 --open
"""
from __future__ import annotations

import argparse
import http.server
import mimetypes
import socketserver
import sys
import webbrowser
from functools import partial
from pathlib import Path

GAMES = Path(__file__).resolve().parent
BENCHMARKS = GAMES.parent / "benchmarks"

# .glb/.hdr are not in the stdlib table, and a wrong type on .js/.mjs breaks module loading.
EXTRA_TYPES = {
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".hdr": "image/vnd.radiance",
    ".exr": "image/x-exr",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".wasm": "application/wasm",
    ".ktx2": "image/ktx2",
}
for ext, mime in EXTRA_TYPES.items():
    mimetypes.add_type(mime, ext)


class Handler(http.server.SimpleHTTPRequestHandler):
    """Routes /games and /assets onto two roots; everything else falls back to games/."""

    def translate_path(self, path: str) -> str:
        clean = path.split("?", 1)[0].split("#", 1)[0]
        if clean in ("", "/"):
            return str(GAMES / "index.html")

        if clean.startswith("/assets/"):
            root, rel = BENCHMARKS, clean[len("/assets/"):]
        elif clean.startswith("/games/"):
            root, rel = GAMES, clean[len("/games/"):]
        else:
            root, rel = GAMES, clean.lstrip("/")

        # Resolve then confirm containment — the usual guard against ../ escapes.
        target = (root / rel).resolve()
        if not target.is_relative_to(root.resolve()):
            return str(root)
        if target.is_dir():
            index = target / "index.html"
            if index.exists():
                return str(index)
        return str(target)

    def end_headers(self) -> None:
        # Dev server: never cache, or you spend an afternoon debugging a stale module.
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:
        # 404s are worth seeing; the 200 firehose from a 40-file game is not.
        if args and isinstance(args[1], str) and args[1].startswith("2"):
            return
        super().log_message(fmt, *args)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8800)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--open", action="store_true", help="open the arcade in a browser")
    args = ap.parse_args()

    if not (BENCHMARKS / "_shared" / "three" / "build" / "three.module.min.js").exists():
        print(f"error: vendored three.js not found under {BENCHMARKS}/_shared/three/", file=sys.stderr)
        return 1

    url = f"http://{args.host}:{args.port}/"
    with Server((args.host, args.port), partial(Handler, directory=str(GAMES))) as httpd:
        print(f"arcade    {url}\ngames     {GAMES}\nassets    {BENCHMARKS}\n\nCtrl-C to stop")
        if args.open:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
