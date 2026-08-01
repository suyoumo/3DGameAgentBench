#!/usr/bin/env python3
"""Concatenate src/*.js chunks into the single-file deliverable reference/index.html.

The arena contract wants one self-contained HTML per submission, but a 5k-line file is
miserable to edit. So the game is authored as ordered plain-JS chunks that all share one
module scope; this script hoists a single import header above them and inlines the result.

Usage:  .venv/bin/python benchmarks/aether_sanctum/tools/build.py
"""
from __future__ import annotations

import datetime
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / "src"
OUT = ROOT / "reference" / "index.html"

# Order matters: later chunks may reference earlier declarations at call time.
CHUNKS = [
    "core.js",      # tuning table, math/rng helpers, palette
    "textures.js",  # procedural canvas textures + gradient ramps
    "look.js",      # renderer, colour grading, sky, env, time-of-day, post chain
    "world.js",     # procedural sanctum architecture
    "vfx.js",       # particles, beams, dissolve, decals, shields
    "audio.js",     # WebAudio synthesis: ambience + sfx
    "hud.js",       # DOM hud, minimap, banners, overlays
    "player.js",    # controller, camera rig, abilities, animation fsm
    "enemy.js",     # sentinels, rifts, boss
    "objectives.js",# relics, braziers, phase director
    "main.js",      # bootstrap + frame loop + __arena_state
]

IMPORT_HEADER = """import { THREE, Arena } from '/assets/_shared/arena-boot.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { GTAOPass } from 'three/addons/postprocessing/GTAOPass.js';
import { SMAAPass } from 'three/addons/postprocessing/SMAAPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { Sky } from 'three/addons/objects/Sky.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { clone as skeletonClone } from 'three/addons/utils/SkeletonUtils.js';
import { ImprovedNoise } from 'three/addons/math/ImprovedNoise.js';
"""

HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AETHER SANCTUM — 归墟圣殿</title>
<style>
{css}
</style>
</head>
<body>
<script type="importmap">
{{"imports": {{"three": "/assets/_shared/three/build/three.module.min.js",
             "three/addons/": "/assets/_shared/three/jsm/"}}}}
</script>
<script type="module">
{js}
</script>
</body>
</html>
"""


def strip_local_imports(text: str, name: str) -> str:
    """Chunks must not carry their own import statements — the header owns them."""
    bad = [ln for ln in text.splitlines() if re.match(r"\s*import\s", ln)]
    if bad:
        sys.stderr.write(f"[build] {name}: chunk-level imports are not allowed:\n")
        for ln in bad:
            sys.stderr.write(f"        {ln.strip()}\n")
        raise SystemExit(2)
    return text


def main() -> int:
    css = (SRC / "style.css").read_text(encoding="utf-8")
    parts = [IMPORT_HEADER]
    total_src = 0
    missing = [c for c in CHUNKS if not (SRC / c).is_file()]
    if missing:
        sys.stderr.write(f"[build] missing chunks (skipped): {', '.join(missing)}\n")
    for name in CHUNKS:
        path = SRC / name
        if not path.is_file():
            continue
        body = strip_local_imports(path.read_text(encoding="utf-8"), name)
        total_src += len(body)
        bar = "─" * max(4, 72 - len(name))
        parts.append(f"\n// ╔══ {name} {bar}╗\n{body}\n// ╚══ end {name} ══╝\n")

    stamp = datetime.date.today().isoformat()
    js = "".join(parts)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(HTML.format(css=css.strip(), js=js).replace(
        "<title>", f"<!-- built {stamp} from src/ by tools/build.py -->\n<title>", 1),
        encoding="utf-8")
    kb = OUT.stat().st_size / 1024
    print(f"[build] {OUT.relative_to(ROOT.parent.parent)}  {kb:.0f} KB  "
          f"({len(CHUNKS) - len(missing)} chunks, {total_src / 1024:.0f} KB js)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
