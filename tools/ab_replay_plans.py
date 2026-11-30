"""A/B on the SAME plans: old execution path vs the three optimisations.

Usage: python tools/ab_replay_plans.py <report-from-real_lean_run.json>

The model is free to write different plans each run, so comparing two model runs measures the
model, not the code. This replays the exact plans the optimised run produced, once with each
setting, and reports wall time per atom plus whether the verdict changed.
"""
import asyncio, json, sys, time
from pathlib import Path
sys.path.insert(0, ".")
import app.services.lean_assertion.state_pass as sp
from app.services.lean_assertion import STEPPED_CLOCK_JS

GAME = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/HardBench_54题_5模型/"
            "_local_eval_specs/T026/gpt6-astra/T026/hb5-T026-87d4145c9dab0638a2ac/game/cp07")
REPORT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/real_lean_T026_8_opt.json")


async def play(plans, *, projection: bool, settle_poll: bool, budget: bool):
    from playwright.async_api import async_playwright
    from app.config import browser_launch_args
    saved = (sp.projected_fields, sp.settle)
    if not projection:
        sp.projected_fields = lambda plan: None
    if not settle_poll:
        async def fixed(page, **kw):
            await page.wait_for_timeout(700)
            return "fixed_sleep"
        sp.settle = fixed
    if not budget:
        saved_consts = (sp.STEP_FRAME_BUDGET, sp.STEP_SAMPLE_BUDGET)
        sp.STEP_FRAME_BUDGET, sp.STEP_SAMPLE_BUDGET = 10**9, 10**9
    server, url = sp._serve(GAME / "index.html")
    out = []
    try:
        async with async_playwright() as pw:
            b = await pw.chromium.launch(headless=True, args=browser_launch_args())
            ctx = await b.new_context(viewport={"width": 1280, "height": 720})
            await ctx.add_init_script(STEPPED_CLOCK_JS)
            for plan in plans:
                page = await ctx.new_page()
                t = time.time()
                try:
                    rec = await sp._run_plan(page, url, sp.ensure_start_step(dict(plan)))
                    elapsed = time.time() - t
                    out.append((elapsed, rec.get("verdict"), rec.get("error")))
                except Exception as error:  # noqa: BLE001
                    out.append((time.time() - t, "RUNTIME_ERROR", f"{type(error).__name__}: {error}"))
                finally:
                    await page.close()
            await b.close()
    finally:
        server.shutdown(); server.server_close()
        sp.projected_fields, sp.settle = saved
        if not budget:
            sp.STEP_FRAME_BUDGET, sp.STEP_SAMPLE_BUDGET = saved_consts
    return out


async def main():
    data = json.loads(REPORT.read_text(encoding="utf-8"))
    plans = [p for p in data["plans"] if p.get("feasible")]
    print(f"replaying {len(plans)} real plans from the optimised run\n")
    await play(plans[:1], projection=True, settle_poll=True, budget=True)  # warm caches
    new = await play(plans, projection=True, settle_poll=True, budget=True)
    old = await play(plans, projection=False, settle_poll=False, budget=False)
    print(f"{'atom':34} {'old s':>7} {'new s':>7} {'verdict old':>12} {'verdict new':>12}")
    for plan, (ot, ov, oe), (nt, nv, ne) in zip(plans, old, new):
        flag = "" if ov == nv else "  <-- VERDICT CHANGED"
        print(f"{str(plan.get('atom_id'))[-33:]:34} {ot:7.2f} {nt:7.2f} {ov:>12} {nv:>12}{flag}")
    so, sn = sum(x[0] for x in old), sum(x[0] for x in new)
    print(f"\ntotal {so:.2f}s -> {sn:.2f}s  ({(1 - sn / so) * 100:+.0f}%)")
    changed = [(o[1], n[1]) for o, n in zip(old, new) if o[1] != n[1]]
    print(f"verdicts changed: {len(changed)}" + (f" {changed}" if changed else ""))

asyncio.run(main())
