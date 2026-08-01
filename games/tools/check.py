#!/usr/bin/env python3
"""Headless smoke check for a game page: console errors, liveness, input response, screenshots.

This is the gate every game in games/ has to pass. It is deliberately strict about the two
failure modes that a human glancing at a screenshot misses:

  * a page that "looks fine" but logged a module-resolution error and is rendering a stale frame
  * a page that renders but does not respond to keys, because everything is gated behind
    pointer lock or a mouse-only menu

Usage (server must already be running — python3 games/serve.py):

    .venv/bin/python games/tools/check.py /games/operation-nightfall/
    .venv/bin/python games/tools/check.py /games/ --all --keys KeyW,Space,KeyR
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
SHOTS = ROOT / "games" / "artifacts" / "shots"

# Noise that is not a defect: extensions, favicon, and the AudioContext gesture warning every
# WebAudio page emits before the first click.
IGNORE = (
    "favicon",
    "AudioContext was not allowed to start",
    "The AudioContext was not allowed",
    "was preloaded using link preload",
    "Unrecognized feature",
)


def interesting(text: str) -> bool:
    return not any(pat in text for pat in IGNORE)


def liveness_probe(page) -> dict:
    """Is the page visibly alive, and is it drawing a real scene rather than one flat colour?

    The obvious implementation — `drawImage(webglCanvas)` inside the page — does not work, and fails
    in the most misleading direction available: it reports a single flat colour for a page that is
    rendering perfectly. three.js creates its context with `preserveDrawingBuffer: false` (the right
    default; keeping the buffer around costs bandwidth), so once the render turn ends the drawing
    buffer is undefined, and by the time an `evaluate` callback runs it has been cleared. Nothing is
    wrong with the game; the probe is reading the wrong side of the swap.

    So take the picture the way a player takes it: `page.screenshot` goes through the compositor and
    always sees composited output. Then hand both frames back to the page and let the browser's own
    image decoder turn them into pixels — cheaper and more portable than depending on Pillow, which
    this venv does not have.

    Two caveats worth stating, because they bound what a pass here means. The screenshot includes DOM
    overlays, so a game with a live HUD over a frozen canvas would still show changed pixels; that is
    what the `drawCalls` assertion below is for. And JPEG is used for the diff because a 1600x900 PNG
    round-trip is several megabytes per frame — its ringing slightly inflates the colour count, which
    matters not at all for the question being asked ("is this one flat colour?").
    """
    def frame() -> str:
        return base64.b64encode(page.screenshot(type="jpeg", quality=70)).decode()

    a = frame()
    page.wait_for_timeout(900)
    b = frame()

    result = page.evaluate("""async ([a, b]) => {
      const W = 160, H = 90;
      const load = async (b64) => {
        const blob = await (await fetch('data:image/jpeg;base64,' + b64)).blob();
        const bmp = await createImageBitmap(blob);
        const c = document.createElement('canvas');
        c.width = W; c.height = H;
        const ctx = c.getContext('2d', {willReadFrequently: true});
        ctx.drawImage(bmp, 0, 0, W, H);
        bmp.close();
        return ctx.getImageData(0, 0, W, H).data;
      };
      const A = await load(a), B = await load(b);
      let diff = 0; const uniq = new Set();
      for (let i = 0; i < A.length; i += 4) {
        const d = Math.abs(A[i] - B[i]) + Math.abs(A[i+1] - B[i+1]) + Math.abs(A[i+2] - B[i+2]);
        if (d > 12) diff++;                      // 12/765: past JPEG noise, well under real motion
        uniq.add((A[i] >> 4) + ',' + (A[i+1] >> 4) + ',' + (A[i+2] >> 4));
      }
      const cv = document.querySelector('canvas');
      return {pixels: A.length / 4, changed: diff, distinctColors: uniq.size,
              size: cv ? [cv.width, cv.height] : null};
    }""", [a, b])

    # Did the renderer actually render? A drawing buffer cannot be read back after the fact, but the
    # engine publishes its draw-call count, which no amount of compositor trickery can fake.
    counters = page.evaluate("""() => {
      const st = window.__arena_state;
      return st ? {drawCalls: st.drawCalls ?? null, renderFrame: st.renderFrame ?? null} : null;
    }""")
    if isinstance(result, dict) and isinstance(counters, dict):
        result.update(counters)
    return result


def check(page, url: str, keys: list[str], name: str, settle_ms: int, verbose: bool) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    failed_requests: list[str] = []

    page.on("console", lambda m: (
        errors if m.type == "error" else warnings if m.type == "warning" else []
    ).append(f"{m.type}: {m.text}") if interesting(m.text) else None)
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    # net::ERR_ABORTED means "the client cancelled", not "the load failed": three.js r185's
    # FileLoader streams large GLBs through a ReadableStream reader and Chromium flags the request
    # canceled at the end even though every byte arrived (reproduced with a bare single
    # GLTFLoader.loadAsync of xbot.glb: the model parses, the log still says ERR_ABORTED). A load
    # that genuinely failed still surfaces as a console error or a dead scene, both checked below.
    page.on("requestfailed", lambda r: failed_requests.append(
        f"{r.method} {r.url} — {r.failure}")
        if interesting(r.url) and "ERR_ABORTED" not in str(r.failure) else None)
    page.on("response", lambda r: failed_requests.append(
        f"HTTP {r.status} {r.url}") if r.status >= 400 and interesting(r.url) else None)

    page.goto(url, wait_until="load", timeout=60_000)
    page.wait_for_timeout(settle_ms)

    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}_loaded.png"))

    liveness = liveness_probe(page)

    state_before = page.evaluate("() => window.__arena_state ? JSON.parse(JSON.stringify(window.__arena_state)) : null")

    # Drive keys the way the repo's harness does: real key events on the window, no pointer lock.
    canvas = page.query_selector("canvas")
    if canvas:
        try:
            canvas.click(position={"x": 400, "y": 300}, timeout=3000)
        except Exception:
            pass
    for k in keys:
        page.keyboard.down(k)
    page.wait_for_timeout(1500)
    page.mouse.move(700, 400)
    page.mouse.move(900, 430)
    page.wait_for_timeout(700)
    for k in keys:
        page.keyboard.up(k)
    page.wait_for_timeout(600)

    state_after = page.evaluate("() => window.__arena_state ? JSON.parse(JSON.stringify(window.__arena_state)) : null")
    page.screenshot(path=str(SHOTS / f"{name}_after_input.png"))

    changed_fields: list[str] = []
    if isinstance(state_before, dict) and isinstance(state_after, dict):
        for k in state_before:
            if json.dumps(state_before[k], sort_keys=True, default=str) != \
               json.dumps(state_after.get(k), sort_keys=True, default=str):
                changed_fields.append(k)

    fps = None
    if isinstance(state_after, dict):
        fps = state_after.get("fps")

    ok = (
        not errors
        and not failed_requests
        and isinstance(liveness, dict)
        and liveness.get("changed", 0) > 50
        and liveness.get("distinctColors", 0) > 8
        # A page may only claim to be rendering if the renderer issued draw calls. Pages that do not
        # publish the counter at all (a plain three.js demo, not an Engine game) are not held to it.
        and (liveness.get("drawCalls") is None or liveness["drawCalls"] > 0)
        and bool(changed_fields)
    )
    return {
        "url": url, "ok": ok,
        "console_errors": errors[:20], "console_warnings": warnings[:10],
        "failed_requests": failed_requests[:20],
        "liveness": liveness, "fps": fps,
        "state_keys": sorted(state_after) if isinstance(state_after, dict) else None,
        "state_changed_fields": changed_fields,
        "state_after": state_after if verbose else None,
        "shots": [str((SHOTS / f"{name}_loaded.png").relative_to(ROOT)),
                  str((SHOTS / f"{name}_after_input.png").relative_to(ROOT))],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+", help="paths or full URLs, e.g. /games/apex-circuit/")
    ap.add_argument("--base", default="http://127.0.0.1:8800")
    ap.add_argument("--keys", default="KeyW,Space", help="comma-separated KeyboardEvent.code list")
    ap.add_argument("--settle", type=int, default=6000, help="ms to wait after load")
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=900)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="include full __arena_state")
    args = ap.parse_args()

    keys = [k for k in args.keys.split(",") if k]
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed, args=[
            "--use-gl=angle", "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required",
        ])
        ctx = browser.new_context(viewport={"width": args.width, "height": args.height},
                                  device_scale_factor=1)
        for path in args.paths:
            url = path if path.startswith("http") else args.base.rstrip("/") + path
            name = (path.strip("/").replace("/", "_") or "root")
            page = ctx.new_page()
            try:
                results.append(check(page, url, keys, name, args.settle, args.verbose))
            except Exception as e:
                results.append({"url": url, "ok": False, "error": f"{type(e).__name__}: {e}"})
            finally:
                page.close()
        browser.close()

    print(json.dumps(results, indent=2, default=str))
    failed = [r for r in results if not r.get("ok")]
    for r in failed:
        print(f"\nFAIL {r['url']}", file=sys.stderr)
        for e in r.get("console_errors", [])[:6]:
            print(f"  {e}", file=sys.stderr)
        for e in r.get("failed_requests", [])[:6]:
            print(f"  {e}", file=sys.stderr)
        if r.get("error"):
            print(f"  {r['error']}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
