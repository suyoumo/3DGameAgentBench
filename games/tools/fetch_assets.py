#!/usr/bin/env python3
"""Download the CC0 art pack the games need (Poly Haven HDRIs + PBR textures, three.js models).

Everything it fetches is CC0 (Poly Haven) or MIT (three.js examples), so the pack can be
committed and redistributed with the repo. Re-running is cheap: files already on disk with a
plausible size are skipped, so this doubles as a repair tool.

  python3 games/tools/fetch_assets.py            # fetch everything that is missing
  python3 games/tools/fetch_assets.py --list     # print the plan without downloading
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # games/
ASSETS = ROOT / "assets"
UA = {"User-Agent": "threejs-arena-asset-fetch/1.0"}

# ── What we want ─────────────────────────────────────────────────────────────────────────
# HDRIs drive both the sky dome and the image-based lighting, so they set the entire look of
# each game. 1k is plenty: it is only ever seen blurred as an environment map or far behind
# geometry, and it keeps the pack small.
HDRIS = [
    ("kloofendal_43d_clear_puresky", "1k", "clear midday sky — racing / daytime city"),
    ("venice_sunset", "1k", "golden hour — open world default"),
    ("dikhololo_night", "1k", "moonlit night with stars — night operations"),
    ("industrial_sunset_02_puresky", "1k", "hazy dusk — alternate city mood"),
]

# Texture slugs, each downloaded as diff + nor_gl + arm (AO/Rough/Metal packed in RGB, which
# maps straight onto three.js aoMap/roughnessMap/metalnessMap sharing one image).
TEXTURES = [
    ("aerial_asphalt_01", "roads, runways"),
    ("asphalt_02", "worn road surface"),
    ("concrete_wall_008", "building facades, bunker walls"),
    ("painted_plaster_wall", "painted walls, low-rise facades"),
    ("brick_wall_10", "brick buildings"),
    ("pavement_02", "sidewalks, plazas"),
    ("container_side", "shipping containers — cover props"),
    ("rusty_corrugated_iron", "sheds, warehouse roofs, shanty walls"),
    ("metal_plate", "catwalks, industrial floors"),
    ("concrete_floor_worn_001", "interiors, warehouse floors"),
    ("aerial_grass_rock", "terrain — grass"),
    ("dirt_floor", "terrain — dirt / compound ground"),
    ("gravel_floor", "terrain — gravel shoulders"),
    ("coast_sand_rocks_02", "terrain — sand / beach"),
]
TEX_MAPS = ["diff", "nor_gl", "arm"]

# Small MIT-licensed models from the three.js examples repo. Kept to a few tiny files because
# raw.githubusercontent is ~12 KB/s from here — anything multi-megabyte is reused from the
# repo's own benchmarks/ asset pool instead.
MODELS = [
    ("collision-world.glb",
     "https://raw.githubusercontent.com/mrdoob/three.js/dev/examples/models/gltf/collision-world.glb",
     "MIT (three.js examples)", "playable blockout level — Octree collision source geometry"),
]

PH_HDRI = "https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/{res}/{slug}_{res}.hdr"
PH_TEX = "https://dl.polyhaven.org/file/ph-assets/Textures/jpg/1k/{slug}/{slug}_{map}_1k.jpg"

MIN_BYTES = 4096  # anything smaller is an error page, not an asset


def plan() -> list[tuple[Path, str, str, str]]:
    """(dest, url, license, note) for every file in the pack."""
    items: list[tuple[Path, str, str, str]] = []
    for slug, res, note in HDRIS:
        items.append((ASSETS / "hdri" / f"{slug}_{res}.hdr",
                      PH_HDRI.format(slug=slug, res=res), "CC0 (Poly Haven)", note))
    for slug, note in TEXTURES:
        for m in TEX_MAPS:
            items.append((ASSETS / "textures" / slug / f"{m}.jpg",
                          PH_TEX.format(slug=slug, map=m), "CC0 (Poly Haven)", note))
    for name, url, lic, note in MODELS:
        items.append((ASSETS / "models" / name, url, lic, note))
    return items


def fetch(dest: Path, url: str, tries: int = 3) -> tuple[Path, str, int]:
    if dest.exists() and dest.stat().st_size > MIN_BYTES:
        return dest, "skip", dest.stat().st_size
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = ""
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=180) as r:
                body = r.read()
            if len(body) < MIN_BYTES:
                last = f"too small ({len(body)}B)"
                continue
            tmp = dest.with_suffix(dest.suffix + ".part")
            tmp.write_bytes(body)
            tmp.replace(dest)
            return dest, "ok", len(body)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
            last = f"{type(e).__name__}: {e}"
    return dest, f"FAIL {last}", 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="print the plan and exit")
    ap.add_argument("--jobs", type=int, default=6)
    args = ap.parse_args()

    items = plan()
    if args.list:
        for dest, url, lic, note in items:
            print(f"{dest.relative_to(ROOT)}\n  {url}\n  {lic} — {note}")
        print(f"\n{len(items)} files")
        return 0

    results: list[tuple[Path, str, int]] = []
    with futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {pool.submit(fetch, d, u): (d, u) for d, u, _l, _n in items}
        for i, fut in enumerate(futures.as_completed(pending), 1):
            dest, status, size = fut.result()
            results.append((dest, status, size))
            print(f"[{i}/{len(items)}] {status:>8}  {size/1024:8.0f}KB  {dest.relative_to(ROOT)}",
                  flush=True)

    failed = [r for r in results if r[1].startswith("FAIL")]
    manifest = {
        "generated_by": "games/tools/fetch_assets.py",
        "sources": {
            "Poly Haven": {"license": "CC0 1.0", "url": "https://polyhaven.com/"},
            "three.js examples": {"license": "MIT", "url": "https://github.com/mrdoob/three.js"},
        },
        "hdri": [{"slug": s, "res": r, "file": f"hdri/{s}_{r}.hdr", "use": n} for s, r, n in HDRIS],
        "textures": [{"slug": s, "maps": TEX_MAPS, "dir": f"textures/{s}/", "use": n}
                     for s, n in TEXTURES],
        "models": [{"file": f"models/{n}", "license": l, "use": u} for n, _u, l, u in MODELS],
        "missing": [str(d.relative_to(ROOT)) for d, _s, _z in failed],
    }
    ASSETS.mkdir(parents=True, exist_ok=True)
    (ASSETS / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    ok = sum(1 for r in results if r[1] == "ok")
    skip = sum(1 for r in results if r[1] == "skip")
    total = sum(r[2] for r in results)
    print(f"\ndownloaded {ok}, already present {skip}, failed {len(failed)} — {total/1e6:.1f} MB total")
    for d, s, _ in failed:
        print(f"  MISSING {d.relative_to(ROOT)}: {s}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
