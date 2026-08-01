"""Pre-commit liveness gate for a long-horizon checkpoint.

Answers ONE question before the expensive judge session runs: is this artifact alive enough
that a `passed=False` would mean "built it and broke it" rather than "never built it"?

Why this has to exist (all three observed for real on 2026-07-27, see the probe log):

  1. `judge.py:509` discards `page.goto`'s return value, so a 404 (body: 9 bytes, `Not found`)
     is judged as 8 earned FAILs with `evidence_type=agent_judgment`. In a one-shot bench that
     is one bad row; in a chain it fabricates a catastrophic regression out of a fetch failure.
  2. A page that throws before first paint fails every criterion with `runtime_crash`. That is
     NOT a regression -- nothing was ever standing -- but it wears the same `passed=False`.
  3. The agent loop has `run_shell_command` but no browser, so it cannot observe a runtime
     TypeError. A crash therefore survives every later round while code piles on top of it
     (cp1:863 -> cp4:966, four rounds, 461 lines added over a corpse). More time cannot fix
     what the agent cannot see, so the correct handling is to LABEL, not to retry.

Instrumentation is imported from judge.py rather than reimplemented, so `frames` / `draw_calls`
here are the same counters the judge reports and the two are directly comparable.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.judge import (      # noqa: E402
    DOM_DIAG_JS,
    PROBE_INIT_SCRIPT,
    PROBE_READ_JS,
)

# A scene that renders issues draw calls (WebGL draw* for 3D, Canvas 2D rasterization calls for
# 2D suites). `frames > 0` alone is not enough: a rAF loop that ticks while the renderer never
# draws is exactly the black-viewport failure we keep hitting.
MIN_FRAMES = 1
MIN_DRAW_CALLS = 1
SETTLE_MS = 2500          # asset loading + first frames; the judge uses a ~1.5s idle window


async def smoke_check(url: str, *, settle_ms: int = SETTLE_MS,
                      timeout_ms: int = 30000, require_draw: bool = True) -> dict:
    """Load `url` and report whether it came alive. Never raises on a dead page.

    Returns {alive, reason, http_status, http_ok, frames, draw_calls, errors,
             blocking_overlay, console_errors}. `reason` is empty iff alive.
    """
    from playwright.async_api import async_playwright

    out: dict = {"alive": False, "reason": "unknown", "http_status": None, "http_ok": None,
                 "frames": None, "draw_calls": None, "errors": [], "console_errors": [],
                 "blocking_overlay": None}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=["--use-gl=angle", "--enable-unsafe-swiftshader"])
        try:
            page = await (await browser.new_context(viewport={"width": 1280, "height": 720})).new_page()
            await page.add_init_script(PROBE_INIT_SCRIPT)
            page.on("console", lambda m: m.type == "error"
                    and out["console_errors"].append(m.text[:300]))
            page.on("pageerror", lambda e: out["errors"].append(f"[pageerror] {str(e)[:300]}"))

            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as e:                       # nav timeout / connection refused
                out["reason"] = f"navigation failed: {type(e).__name__}: {e}"[:300]
                return out

            # THE check that judge.py is missing. Without it every later signal is meaningless:
            # a 404 body has no frames and no draw calls, which looks identical to a crash.
            if resp is not None:
                out["http_status"], out["http_ok"] = resp.status, resp.ok
                if not resp.ok:
                    out["reason"] = f"HTTP {resp.status} -- artifact not served, nothing to judge"
                    return out

            await page.wait_for_timeout(settle_ms)
            probe = await page.evaluate(PROBE_READ_JS) or {}
            dom = await page.evaluate(DOM_DIAG_JS) or {}
            out["frames"] = probe.get("frames")
            out["draw_calls"] = probe.get("draw_calls")
            out["errors"] += (probe.get("errors") or [])
            out["blocking_overlay"] = dom.get("blocking_overlay")

            reasons = []
            if (out["frames"] or 0) < MIN_FRAMES:
                reasons.append(f"no rAF ticks (frames={out['frames']}) -- game loop never ran")
            if require_draw and (out["draw_calls"] or 0) < MIN_DRAW_CALLS:
                reasons.append(f"no draw calls (draw_calls={out['draw_calls']}) "
                               f"-- renderer never drew a frame")
            if out["blocking_overlay"]:
                bo = out["blocking_overlay"]
                reasons.append(f"blocking overlay covers {bo.get('coverage_pct')}% "
                               f"({str(bo.get('text'))[:60]!r})")
            out["reason"] = "; ".join(reasons)
            out["alive"] = not reasons
            return out
        finally:
            await browser.close()


def label_chain(checkpoints: list[dict]) -> list[dict]:
    """Annotate each checkpoint with `dead_from_here` / `inherited_dead`.

    `dead_from_here` marks the FIRST dead checkpoint -- the round where the chain stopped being
    a chain. `inherited_dead` marks later dead ones. The distinction matters because it separates
    "the model broke it at round k" from "round k was already building on a corpse", and only the
    former is a regression. A later checkpoint that comes back alive clears the inheritance:
    the model recovered, and its subsequent zeros ARE regressions again.
    """
    dead_since = None
    for cp in checkpoints:
        sm = cp.get("smoke") or {}
        if sm.get("alive"):
            dead_since = None
            cp["dead_from_here"] = cp["inherited_dead"] = False
            continue
        if not sm:                                  # never smoke-checked -> assert nothing
            cp["dead_from_here"] = cp["inherited_dead"] = None
            continue
        if dead_since is None:
            dead_since = cp["checkpoint"]
            cp["dead_from_here"], cp["inherited_dead"] = True, False
        else:
            cp["dead_from_here"], cp["inherited_dead"] = False, True
        cp["dead_since_checkpoint"] = dead_since
    return checkpoints


if __name__ == "__main__":
    # Self-test against the two artifacts whose verdicts are already known from the real run:
    #   cp4 (the probe's final artifact) must come back DEAD -- two independent pre-paint bugs.
    from app.config import settings

    async def main():
        for target in sys.argv[1:] or [
            f"http://127.0.0.1:{settings.server_port}/sandbox/lh_probe_racing/ws/index.html",
            f"http://127.0.0.1:{settings.server_port}/sandbox/lh_probe_racing/ws/nope_404.html",
        ]:
            r = await smoke_check(target)
            print(f"{'ALIVE' if r['alive'] else 'DEAD ':5s}  http={r['http_status']}  "
                  f"frames={r['frames']}  draws={r['draw_calls']}  {target.split('/')[-2:]}")
            if not r["alive"]:
                print(f"         reason: {r['reason']}")
            for e in (r["errors"] + r["console_errors"])[:3]:
                print(f"         {e}")

    asyncio.run(main())
