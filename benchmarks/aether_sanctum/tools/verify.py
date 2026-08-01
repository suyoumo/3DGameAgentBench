#!/usr/bin/env python3
"""Run the game in real Chromium, drive it with scripted input, and report hard facts.

Reports: console errors/warnings, page exceptions, failed network requests, WebGL renderer
info (draw calls / triangles / programs), measured FPS, the full window.__arena_state at each
probe point, and PNG screenshots.

Usage:
    .venv/bin/python benchmarks/aether_sanctum/tools/verify.py                    # default scenario
    .venv/bin/python benchmarks/aether_sanctum/tools/verify.py --scenario combat
    .venv/bin/python benchmarks/aether_sanctum/tools/verify.py --headful --scenario tour
    .venv/bin/python benchmarks/aether_sanctum/tools/verify.py --url http://127.0.0.1:8899/

Exit code 0 only when there were no page errors, no console errors and no failed requests.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time

from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent                      # benchmarks/aether_sanctum
SHOTS = ROOT / "shots"

# ── scenarios ────────────────────────────────────────────────────────────────
# step kinds: wait(s) | shot(name) | hold(key, s) | tap(key) | click(x%,y%) | mouse(dx,dy)
#             probe(name) | eval(js)
SCENARIOS: dict[str, list[tuple]] = {
    "boot": [
        ("wait", 3.0), ("probe", "after_boot"), ("shot", "01_boot"),
        ("wait", 2.0), ("probe", "settled"), ("shot", "02_settled"),
    ],
    "default": [
        ("wait", 3.5), ("probe", "boot"), ("shot", "01_boot"),
        ("hold", "KeyW", 2.0), ("probe", "walked"), ("shot", "02_walk"),
        ("tap", "Space"), ("wait", 0.4), ("shot", "03_jump"),
        ("hold", "KeyD", 1.2), ("wait", 0.3), ("shot", "04_strafe"),
        ("click", 50, 50), ("wait", 0.35), ("probe", "fired"), ("shot", "05_fire"),
        ("wait", 2.0), ("probe", "final"), ("shot", "06_final"),
    ],
    "combat": [
        ("wait", 3.5), ("probe", "boot"),
        ("hold", "KeyW", 3.0), ("probe", "approach"), ("shot", "10_approach"),
        # Spaced past the 0.17s beam cooldown. Three back-to-back mouse.click calls
        # land inside a few milliseconds, so the cooldown swallows two of them and the
        # scenario reports shots_fired=1 — which looks like dropped input and tests
        # nothing about repeated fire.
        ("click", 50, 50), ("wait", 0.3), ("click", 50, 50), ("wait", 0.3),
        ("click", 50, 50), ("wait", 0.3), ("probe", "shot3"), ("shot", "11_combat"),
        ("tap", "KeyJ"), ("wait", 0.3), ("tap", "KeyK"), ("wait", 0.4),
        ("probe", "abilities"), ("shot", "12_abilities"),
        ("wait", 4.0), ("probe", "post_combat"), ("shot", "13_post"),
        ("wait", 6.0), ("probe", "late"), ("shot", "14_late"),
    ],
    "tour": [
        ("wait", 4.0), ("shot", "t0_spawn"),
        ("mouse", 300, 0), ("wait", 0.6), ("shot", "t1_yaw_right"),
        ("mouse", -600, 0), ("wait", 0.6), ("shot", "t2_yaw_left"),
        ("mouse", 300, -140), ("wait", 0.6), ("shot", "t3_pitch_up"),
        ("hold", "KeyW", 3.0), ("shot", "t4_forward"),
        ("hold", "KeyW", 3.0), ("shot", "t5_forward2"),
        ("probe", "tour_end"),
    ],
    "long": [
        ("wait", 4.0), ("probe", "boot"), ("shot", "L0"),
        ("hold", "KeyW", 4.0), ("hold", "KeyA", 2.0), ("shot", "L1"),
        ("wait", 10.0), ("probe", "t15"), ("shot", "L2"),
        ("wait", 15.0), ("probe", "t30"), ("shot", "L3"),
        ("wait", 15.0), ("probe", "t45"), ("shot", "L4"),
    ],
}

FPS_JS = """
() => new Promise(res => {
  const t = []; let last = performance.now(); let n = 0;
  function tick(now) { t.push(now - last); last = now; if (++n < 100) requestAnimationFrame(tick);
    else { const s = t.slice(10).sort((a, b) => a - b);
      res({ frames: n, median_ms: +s[(s.length / 2) | 0].toFixed(2),
             p95_ms: +s[(s.length * 0.95) | 0].toFixed(2), max_ms: +s[s.length - 1].toFixed(2),
             fps: +(1000 / s[(s.length / 2) | 0]).toFixed(1) }); } }
  requestAnimationFrame(tick);
})
"""

INFO_JS = """
() => {
  const r = window.__arena_renderer, s = window.__arena_scene;
  let meshes = 0, lights = 0, points = 0, skinned = 0;
  if (s) s.traverse(o => { if (o.isMesh) meshes++; if (o.isLight) lights++;
                           if (o.isPoints) points++; if (o.isSkinnedMesh) skinned++; });
  return {
    draw_calls: r ? r.info.render.calls : null,
    triangles: r ? r.info.render.triangles : null,
    programs: r ? (r.info.programs ? r.info.programs.length : null) : null,
    geometries: r ? r.info.memory.geometries : null,
    textures: r ? r.info.memory.textures : null,
    meshes, lights, points, skinned,
    pixel_ratio: r ? r.getPixelRatio() : null,
    tone_mapping: r ? r.toneMapping : null,
    shadow_enabled: r ? r.shadowMap.enabled : null,
  };
}
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8899/")
    ap.add_argument("--scenario", default="default", choices=sorted(SCENARIOS))
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=800)
    ap.add_argument("--out", default=None, help="screenshot subdir (default: scenario name)")
    ap.add_argument("--keep", type=float, default=0.0, help="extra seconds to keep the page open")
    ap.add_argument("--eval", action="append", default=[], metavar="JS",
                    help="extra JS expression evaluated at the end and printed (repeatable)")
    args = ap.parse_args()

    outdir = SHOTS / (args.out or args.scenario)
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("*.png"):
        old.unlink()

    console_errors: list[str] = []
    console_warns: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    probes: dict[str, object] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=not args.headful,
            args=[
                "--use-angle=metal", "--enable-unsafe-swiftshader",
                "--enable-gpu-rasterization", "--ignore-gpu-blocklist",
                "--autoplay-policy=no-user-gesture-required",
                "--mute-audio",
            ],
        )
        page = browser.new_page(viewport={"width": args.width, "height": args.height},
                               device_scale_factor=1)

        def on_console(msg):
            text = f"{msg.type}: {msg.text}"
            loc = msg.location or {}
            where = f" @{loc.get('url','?').split('/')[-1]}:{loc.get('lineNumber','?')}"
            if msg.type == "error":
                console_errors.append(text + where)
            elif msg.type == "warning":
                console_warns.append(text + where)

        page.on("console", on_console)
        page.on("pageerror", lambda e: page_errors.append(str(e).split("\n")[0]))
        page.on("requestfailed",
                lambda r: failed_requests.append(f"{r.method} {r.url} :: {r.failure}"))
        page.on("response",
                lambda r: failed_requests.append(f"HTTP {r.status} {r.url}")
                if r.status >= 400 else None)

        t0 = time.time()
        page.goto(args.url, wait_until="domcontentloaded", timeout=30_000)

        held: set[str] = set()
        for step in SCENARIOS[args.scenario]:
            kind = step[0]
            try:
                if kind == "wait":
                    page.wait_for_timeout(int(step[1] * 1000))
                elif kind == "shot":
                    page.screenshot(path=str(outdir / f"{step[1]}.png"))
                elif kind == "hold":
                    key, secs = step[1], step[2]
                    page.keyboard.down(key)
                    held.add(key)
                    page.wait_for_timeout(int(secs * 1000))
                    page.keyboard.up(key)
                    held.discard(key)
                elif kind == "tap":
                    page.keyboard.press(step[1])
                elif kind == "click":
                    page.mouse.click(args.width * step[1] / 100, args.height * step[2] / 100)
                elif kind == "mouse":
                    page.mouse.move(args.width / 2, args.height / 2)
                    page.mouse.move(args.width / 2 + step[1], args.height / 2 + step[2], steps=12)
                elif kind == "probe":
                    probes[step[1]] = page.evaluate("() => window.__arena_state ?? null")
                elif kind == "eval":
                    page.evaluate(step[1])
            except Exception as exc:  # noqa: BLE001 — surface, do not abort the run
                page_errors.append(f"step {step!r} raised {type(exc).__name__}: {exc}")
        for key in held:
            page.keyboard.up(key)

        perf = page.evaluate(FPS_JS)
        info = page.evaluate(INFO_JS)
        final_state = page.evaluate("() => window.__arena_state ?? null")
        evals: list[tuple[str, object]] = []
        for expr in args.eval:
            try:
                evals.append((expr, page.evaluate(f"() => ({expr})")))
            except Exception as exc:  # noqa: BLE001
                evals.append((expr, f"<{type(exc).__name__}: {exc}>"))
        title = page.title()
        if args.keep:
            page.wait_for_timeout(int(args.keep * 1000))
        browser.close()

    # ── report ───────────────────────────────────────────────────────────────
    noisy = re.compile(r"THREE\.WebGLRenderer: (Context Lost|Texture marked)|"
                       r"Multiple instances of Three\.js|GPU stall")
    console_errors = [e for e in console_errors if not noisy.search(e)]
    failed_requests = [r for r in failed_requests if "favicon" not in r]

    print(f"── verify [{args.scenario}] {args.url}  ({time.time() - t0:.1f}s wall)")
    print(f"   title: {title!r}")
    print(f"   perf: {json.dumps(perf)}")
    print(f"   scene: {json.dumps(info)}")
    print(f"   shots: {outdir.relative_to(ROOT.parent.parent)}/ "
          f"({len(list(outdir.glob('*.png')))} png)")
    for name, st in probes.items():
        if st is None:
            print(f"   probe {name}: __arena_state is NULL")
        else:
            print(f"   probe {name}: {json.dumps(st, sort_keys=True)[:800]}")
    if final_state is not None and not probes:
        print(f"   final state: {json.dumps(final_state, sort_keys=True)[:800]}")
    for expr, val in evals:
        pretty = json.dumps(val, indent=1, default=str)
        print(f"   eval {expr[:70]}… →\n{pretty[:6000]}")

    ok = True
    if page_errors:
        ok = False
        print(f"\n   ✗ {len(page_errors)} PAGE ERROR(S):")
        for e in page_errors[:20]:
            print(f"     · {e}")
    if console_errors:
        ok = False
        print(f"\n   ✗ {len(console_errors)} CONSOLE ERROR(S):")
        for e in console_errors[:20]:
            print(f"     · {e}")
    if failed_requests:
        ok = False
        print(f"\n   ✗ {len(failed_requests)} FAILED REQUEST(S):")
        for r in failed_requests[:20]:
            print(f"     · {r}")
    if console_warns:
        print(f"\n   ⚠ {len(console_warns)} console warning(s):")
        for w in console_warns[:8]:
            print(f"     · {w}")
    if final_state is None:
        ok = False
        print("\n   ✗ window.__arena_state was never set")

    print(f"\n   => {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
