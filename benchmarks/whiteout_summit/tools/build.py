#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import datetime
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
REF = ROOT / 'reference'
GOLDEN = ROOT / 'golden'

CHUNKS = [
    'core.js',
    'world.js',
    'player.js',
    'weather.js',
    'objectives.js',
    'hud.js',
    'state.js',
    'main.js',
]

IMPORT_HEADER = """import * as THREE from 'three';
"""

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang=\"en\">
<head>
  <meta charset=\"UTF-8\">
  <meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">
  <title>Whiteout Summit</title>
  <style>
{css}
  </style>
  <script type=\"importmap\">
  {{"imports": {{"three": "/assets/_shared/three/build/three.module.min.js",
               "three/addons/": "/assets/_shared/three/jsm/"}}}}
  </script>
</head>
<body>
  <script type=\"module\">
{js}
  </script>
</body>
</html>
"""


def render_js(checkpoint: int | None) -> str:
    pieces = [IMPORT_HEADER]
    if checkpoint is not None:
        pieces.append(f"globalThis.__WHITEOUT_CHECKPOINT = {checkpoint};\n")
    for name in CHUNKS:
        path = SRC / name
        if not path.exists():
            raise SystemExit(f'[build] missing source chunk: {path.relative_to(ROOT)}')
        pieces.append(f"\n// ---- {name} ----\n")
        pieces.append(path.read_text(encoding='utf-8'))
        pieces.append("\n")
    return ''.join(pieces)


def render_html(checkpoint: int | None) -> str:
    css_path = SRC / 'style.css'
    if not css_path.exists():
        raise SystemExit('[build] missing src/style.css')
    return HTML_TEMPLATE.format(css=css_path.read_text(encoding='utf-8').rstrip(), js=render_js(checkpoint).rstrip())


def main() -> int:
    REF.mkdir(parents=True, exist_ok=True)
    GOLDEN.mkdir(parents=True, exist_ok=True)

    stamp = datetime.date.today().isoformat()
    reference_html = f"<!-- built {stamp} from src by tools/build.py -->\n" + render_html(None)
    (REF / 'index.html').write_text(reference_html, encoding='utf-8')

    for checkpoint in range(1, 6):
        html = f"<!-- built {stamp} checkpoint cp{checkpoint} -->\n" + render_html(checkpoint)
        (GOLDEN / f'cp{checkpoint}_index.html').write_text(html, encoding='utf-8')

    print('[build] wrote reference/index.html and golden/cp1..cp5_index.html')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
