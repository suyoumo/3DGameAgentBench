"""Replay captured plans N times and measure whether the observations agree.

This is the consistency measurement the user's requirement turns on, run against the corpus that
already exists rather than against freshly generated plans: 857 captured scene attempts on disk
carry both their plan.json and the game that plan drove, so a replay needs no model and no new
planning.

Determinism here is not assumed. Two runs of the same plan either observe the same exported state
at the same frames or they do not, and the tool reports which. A disagreement is a finding, not
noise: it means either the artifact reads something external (network, wall clock, Math.random) or
the plan's timing is not pinned to frames.

Usage:
    python tools/replay_corpus.py --root <run-dir> [--plans 20] [--repeats 3]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

# The state reader used for comparison. Deliberately the same projected snapshot the lean channels
# use, so a replay measures what an evaluation would actually have seen.
SNAPSHOT = r"""
(() => {
  const clip = (v, d) => {
    if (v === null) return null; const t = typeof v;
    if (t === 'string') return v.slice(0, 60);
    if (t === 'number') return Number.isFinite(v) ? Math.round(v * 1e6) / 1e6 : String(v);
    if (t === 'boolean') return v;
    if (t !== 'object') return undefined;
    if (d >= 3) return Array.isArray(v) ? 'array(' + v.length + ')' : 'object(' + Object.keys(v).length + ')';
    if (Array.isArray(v)) return v.slice(0, 3).map(x => clip(x, d + 1));
    const o = {};
    for (const k of Object.keys(v).slice(0, 60)) {
      try { const c = clip(v[k], d + 1); if (c !== undefined) o[k] = c; } catch (e) { o[k] = 'threw'; }
    }
    return o;
  };
  try { return clip(window.__arena_state || window.game || null, 0); } catch (e) { return {__error: String(e)}; }
})()
"""


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def plan_steps(plan: dict) -> list[dict]:
    """Flatten a captured plan into a replayable step list: one entry per action, in order.

    A captured plan is a list of scenarios with their own action lists and observation hooks. The
    replay keeps the actions of every scenario in document order and drops the hooks: the replay
    takes its own observations, and a captured observe_js or frame_state_paths is part of the plan
    under test rather than of the measurement.
    """
    steps = []
    for scenario in plan.get("scenarios") or []:
        for action in scenario.get("actions") or []:
            kind = action.get("kind")
            if kind == "press":
                steps.append({"tool": "press", "key": action.get("key") or "",
                              "ms": int(action.get("ms") or 2)})
            elif kind == "key_down":
                steps.append({"tool": "hold", "key": action.get("key") or ""})
            elif kind == "key_up":
                steps.append({"tool": "unhold", "key": action.get("key") or ""})
            elif kind == "hold":
                # A captured "hold" is press, wait, release. Dropping it silently removed the only
                # input a plan had: measured on judge_203b6f7b, two `hold A 700/1000 ms` actions
                # vanished and the replay then observed a state that never moved, which read as
                # "this artifact is static" when in fact the replay never pressed anything.
                steps.append({"tool": "press", "key": action.get("key") or "",
                              "ms": int(action.get("ms") or 100)})
            elif kind == "wait":
                steps.append({"tool": "wait", "ms": int(action.get("ms") or 100)})
            elif kind in {"click", "mouse"}:
                steps.append({"tool": "click", "x": int(action.get("x") or 0),
                              "y": int(action.get("y") or 0)})
            elif kind:
                # Unknown kinds are counted, not ignored: a silently dropped action is how the
                # first version reported "the world never moved" for a plan that did press keys.
                steps.append({"tool": "unsupported", "kind": kind})
    return steps


def ms_to_frames(ms: int) -> int:
    """The host steps 1/60 s frames, so a captured millisecond budget becomes frames."""
    return max(1, int(round(int(ms) / (1000 / 60))))


async def run_once(entry: Path, steps: list[dict], *, max_frames: int) -> dict:
    """One replay: drive the artifact and record the exported state after every step."""
    from playwright.async_api import async_playwright

    from app.config import browser_launch_args
    from app.services.lean_assertion import STEPPED_CLOCK_JS
    from app.services.lean_assertion.state_pass import _serve, normalise_key, settle

    server, url = _serve(entry)
    observations, frames_used, error = [], 0, None
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            context = await browser.new_context(viewport={"width": 1280, "height": 720})
            await context.add_init_script(STEPPED_CLOCK_JS)
            page = await context.new_page()
            await page.goto(url, wait_until="load", timeout=30000)
            await settle(page)
            await page.evaluate("window.__step(20)")
            held: set[str] = set()
            for step in steps:
                if frames_used >= max_frames:
                    error = "frame budget exhausted before the plan finished"
                    break
                tool = step["tool"]
                if tool == "press":
                    key = normalise_key(step["key"])
                    n = min(ms_to_frames(step["ms"]), max_frames - frames_used)
                    await page.keyboard.down(key)
                    await page.evaluate(f"window.__step({n})")
                    await page.keyboard.up(key)
                    frames_used += n
                elif tool == "hold":
                    key = normalise_key(step["key"])
                    if key not in held:
                        await page.keyboard.down(key)
                        held.add(key)
                elif tool == "unhold":
                    key = normalise_key(step["key"])
                    if key in held:
                        await page.keyboard.up(key)
                        held.discard(key)
                elif tool == "wait":
                    n = min(ms_to_frames(step["ms"]), max_frames - frames_used)
                    await page.evaluate(f"window.__step({n})")
                    frames_used += n
                elif tool == "click":
                    await page.mouse.click(step["x"], step["y"])
                    n = min(2, max_frames - frames_used)
                    await page.evaluate(f"window.__step({n})")
                    frames_used += n
                observations.append({"step": len(observations), "frame": frames_used,
                                     "digest": digest(await page.evaluate(SNAPSHOT))})
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()
    return {"observations": observations, "frames": frames_used, "error": error}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--plans", type=int, default=20)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-frames", type=int, default=6000)
    ap.add_argument("--out", type=Path, default=Path("/tmp/replay_corpus.json"))
    args = ap.parse_args()

    candidates = []
    for plan_path in sorted(args.root.rglob("scene-attempts/*/plan.json")):
        work = plan_path.parent
        games = list((work / "game").rglob("index.html")) if (work / "game").is_dir() else []
        if not games or not games[0].is_file():
            continue
        # Guard against an entry that exists but serves 404: such a page has no state, replays
        # identically every time, and would be counted as agreement.
        if (work / "game" / "404.html").is_file() and not (work / "game" / "index.html").is_file():
            continue
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        steps = plan_steps(plan)
        unsupported = [s["kind"] for s in steps if s["tool"] == "unsupported"]
        steps = [s for s in steps if s["tool"] != "unsupported"]
        if steps:
            candidates.append({"plan_path": str(plan_path), "entry": str(games[0]),
                               "steps": steps, "actions": len(steps),
                               "unsupported": unsupported})
    print(f"replayable plans found: {len(candidates)}")
    unknown_kinds = Counter(k for c in candidates for k in c.get("unsupported") or [])
    if unknown_kinds:
        print(f"  unsupported action kinds (dropped, reported): {dict(unknown_kinds)}")
    # Prefer plans with some substance but not the longest: a short plan isolates determinism from
    # timing drift, and the goal is to measure consistency rather than to stress the artifact.
    candidates.sort(key=lambda c: abs(c["actions"] - 12))
    chosen = candidates[: args.plans]
    print(f"replaying {len(chosen)} plans x {args.repeats} repeats\n")

    report = []
    for index, case in enumerate(chosen, 1):
        runs = []
        for _ in range(args.repeats):
            try:
                runs.append(await run_once(Path(case["entry"]), case["steps"],
                                           max_frames=args.max_frames))
            except Exception as error:  # noqa: BLE001 - one broken plan must not stop the sweep
                runs.append({"observations": [], "frames": 0,
                             "error": f"{type(error).__name__}: {error}"[:200]})
        sequences = [[obs["digest"] for obs in run["observations"]] for run in runs]
        agree = len({json.dumps(seq) for seq in sequences}) == 1
        # An agreement is VACUOUS when the state never moved: "two runs both observed nothing"
        # says nothing about determinism. Measured: 2 of the first 6 plans were static, so the
        # headline 20/20 would have overstated the result by a third.
        moves = any(len(set(seq)) > 1 for seq in sequences)
        errors = [run["error"] for run in runs if run.get("error")]
        report.append({"plan": case["plan_path"], "actions": case["actions"],
                       "repeats": args.repeats, "agree": agree,
                       "state_moved": moves,
                       "substantive": bool(agree and moves),
                       "observation_counts": [len(seq) for seq in sequences],
                       "frames": [run["frames"] for run in runs],
                       "errors": errors,
                       # First step index where the runs diverge, which is where to look.
                       "first_divergence": next(
                           (i for i in range(min((len(s) for s in sequences), default=0))
                            if len({s[i] for s in sequences}) > 1), None)})
        mark = ("agree  " if agree and moves else
                "STATIC " if agree else "DIFFER ")
        print(f"  {index:2}/{len(chosen)} {mark} actions={case['actions']:3} "
              f"obs={report[-1]['observation_counts']} "
              f"diverge@{report[-1]['first_divergence']} "
              f"errors={len(errors)}")

    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    total = len(report)
    agreeing = sum(1 for row in report if row["agree"])
    static = sum(1 for row in report if row["agree"] and not row["state_moved"])
    substantive = sum(1 for row in report if row["substantive"])
    clean = [row for row in report if not row["errors"]]
    clean_substantive = sum(1 for row in clean if row["substantive"])
    print()
    print(f"plans replayed                    : {total}")
    print(f"complete replays (no step errors) : {len(clean)}/{total}")
    print(f"sequences agree                   : {agreeing}/{total}")
    print(f"  of which the state never moved  : {static}   <- vacuous, not determinism")
    print(f"SUBSTANTIVE agreement             : {substantive}/{total}")
    print(f"  on complete replays only        : {clean_substantive}/{len(clean) if clean else 0}")
    counts = Counter(row["first_divergence"] for row in report if not row["agree"])
    if counts:
        print(f"first divergence by step     : {dict(sorted(counts.items(), key=lambda x: (x[0] is None, x[0])))}")
    print(f"\nreport -> {args.out}")


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
