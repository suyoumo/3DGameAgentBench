"""Where does the lean channel's wall time actually go? Measure, don't guess.

Measures, on a real artifact, every cost the channel itself pays:
  1. browser boot / page load
  2. one full SNAPSHOT_JS call (all exported fields)
  3. one projected snapshot (only the fields a predicate reads)
  4. plain frame stepping with no sampling
  5. a realistic trace, full-snapshot vs projected

Usage: python tools/profile_lean_cost.py <game-dir-with-index.html>
"""
import asyncio
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


async def main():
    entry_dir = Path(sys.argv[1]).resolve()
    entry = entry_dir / "index.html"
    if not entry.is_file():
        raise SystemExit(f"no index.html under {entry_dir}")

    from playwright.async_api import async_playwright
    from app.config import browser_launch_args
    from app.services.lean_assertion import STEPPED_CLOCK_JS
    from app.services.lean_assertion.state_pass import SNAPSHOT_JS, _serve

    # The same projection this profiler is evaluating: snapshot only what a predicate reads.
    fields = sys.argv[2].split(",") if len(sys.argv) > 2 else ["phase", "nightNumber", "nightName"]
    keys = json.dumps(fields)
    projected_js = r"""
    (() => {
      const want = %s, o = {};
      let s; try { s = window.__arena_state; } catch (e) { return {__error: String(e)}; }
      if (!s || typeof s !== 'object') return null;
      for (const k of want) {
        const v = s[k];
        if (v === undefined) continue;
        if (v === null || typeof v !== 'object') o[k] = v;
        else if (Array.isArray(v)) o[k] = v.length + ' items';
        else o[k] = JSON.stringify(v).slice(0, 200);
      }
      return o;
    })()
    """ % keys

    server, url = _serve(entry)
    try:
        async with async_playwright() as pw:
            t0 = time.time()
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            context = await browser.new_context(viewport={"width": 1280, "height": 720})
            await context.add_init_script(STEPPED_CLOCK_JS)
            page = await context.new_page()
            t_launch = time.time() - t0
            t1 = time.time()
            await page.goto(url, wait_until="load", timeout=30000)
            await page.wait_for_timeout(700)
            t_boot = time.time() - t1
            await page.evaluate("window.__step(20)")

            full = await page.evaluate(SNAPSHOT_JS)
            full_bytes = len(json.dumps(full, ensure_ascii=False))
            small = await page.evaluate(projected_js)
            small_bytes = len(json.dumps(small, ensure_ascii=False))

            def timed(label, fn, n):
                return label, fn, n

            async def measure_snapshot(js, n=50):
                t = time.time()
                for _ in range(n):
                    await page.evaluate(js)
                return (time.time() - t) / n

            full_ms = await measure_snapshot(SNAPSHOT_JS) * 1000
            small_ms = await measure_snapshot(projected_js) * 1000

            async def measure_step(n=600):
                t = time.time()
                await page.evaluate(f"window.__step({n})")
                return (time.time() - t) / n
            step_ms = await measure_step() * 1000

            # Realistic trace: 700 samples over 4200 frames, both ways, in one page round-trip.
            async def measure_trace(snap_js, frames=4200, every=6):
                body = snap_js.strip()
                if body.endswith("()"): body = body[:-2]
                t = time.time()
                n = await page.evaluate(
                    """([n, every]) => { const snap = %s; const out = [];
                         for (let i = 0; i < n; i += every) { window.__step(every); out.push(snap()); }
                         return out.length; }""" % body, [frames, every])
                return time.time() - t, n
            full_trace_s, samples = await measure_trace(SNAPSHOT_JS)
            small_trace_s, _ = await measure_trace(projected_js)

            print(f"artifact            : {entry_dir}")
            print(f"browser launch      : {t_launch:.3f}s")
            print(f"page load + ready   : {t_boot:.3f}s")
            print()
            print(f"full snapshot       : {full_bytes:>8} bytes, {full_ms:7.2f} ms/call")
            print(f"projected snapshot  : {small_bytes:>8} bytes, {small_ms:7.2f} ms/call"
                  f"   ({full_ms / max(small_ms, 1e-9):.1f}x cheaper)")
            print(f"frame stepping      : {'':>8}         {step_ms:7.2f} ms/frame")
            print()
            print(f"trace(4200,every=6) full      : {full_trace_s:6.2f}s  ({samples} samples, "
                  f"{samples * full_bytes / 1e6:.1f} MB)")
            print(f"trace(4200,every=6) projected : {small_trace_s:6.2f}s  ({samples} samples, "
                  f"{samples * small_bytes / 1e6:.2f} MB)")
            print()
            pure_steps = 4200 * step_ms / 1000
            print(f"of which pure stepping: {pure_steps:.2f}s "
                  f"({100 * pure_steps / max(full_trace_s, 1e-9):.0f}% of the full trace)")
            print(f"sampling overhead we control: full {full_trace_s - pure_steps:.2f}s vs "
                  f"projected {small_trace_s - pure_steps:.2f}s")
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    asyncio.run(main())
