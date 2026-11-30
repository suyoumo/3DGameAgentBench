"""Prove the agentic loop on one real case.

    python scripts/run_agent_case.py --root <game dir> --goal "rally_state === 'Rally'" --out <dir>

The agent may only call the four host primitives; every observation is recorded in the ledger and
the submission must cite it. Nothing here judges the game.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from app.services.agentic_acquisition import (  # noqa: E402
    EvidenceContract, LoopBudget, PlaywrightPrimitives, run_loop_async)
from app.services.deepseek_judge import invoke_deepseek_json  # noqa: E402
from app.services.scene_harness import browser_launch_args  # noqa: E402

PROMPT = """You are finding a state in an existing browser game. You may only use these primitives,
one per reply, and you never see the game directly except through host observations.

  {"primitive":"step","frames":N}
  {"primitive":"keys","keys":["k"],"frames":N}
  {"primitive":"click","x":640,"y":450}
  {"primitive":"screenshot","label":"short-name"}
  {"primitive":"read","fields":["rally_state","serve_charge"]}
  {"primitive":"submit","submission":{"cites":["e1","e2"],"claim":"what you saw"}}

Rules: you cannot write observations, only cite ledger entries the host recorded; a cite is the
`id` value copied exactly (e.g. "e12"), never a decorated string. A submission
without cites is rejected as UNKNOWN. Stop when the goal is visible in a cited observation.
When an image is attached it is the screenshot you just requested; look at it before deciding.
`frames` is how long a key stays held, so a charge needs many frames, not one.

Goal: {goal}
Current observable state: {state}
Ledger ids so far: {ledger}
Reply with exactly one JSON object, no prose."""


class ModelAgent:
    def __init__(self, work: Path, model: str, goal: str, timeout: int = 180):
        self.work = Path(work)
        self.model = model
        self.goal = goal
        self.timeout = timeout

    def next_action(self, observation: dict) -> dict:
        ledger = [{"id": row["id"], "kind": row["kind"], "frame": row["frame"]}
                  for row in observation["ledger"]][-12:]
        state = {}
        if observation["ledger"]:
            state = observation["ledger"][-1]["payload"]
        prompt = (PROMPT.replace("{goal}", self.goal)
                  .replace("{state}", json.dumps(state, ensure_ascii=False)[:800])
                  .replace("{ledger}", str(ledger)))
        name = f"agent-{observation['round']:02d}"
        images = []
        for row in reversed(observation["ledger"]):
            if row["kind"] == "frame":
                path = Path(str((row.get("payload") or {}).get("path") or ""))
                if path.is_file():
                    images.append(path)
                break
        value = invoke_deepseek_json(self.work, prompt, name, self.model, self.timeout, images)
        return value if isinstance(value, dict) else {"primitive": "submit", "submission": {}}


async def main_async(args) -> dict:
    from playwright.async_api import async_playwright

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    root = Path(args.root)
    entry = args.entry
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 720})
            await page.goto((root / entry).resolve().as_uri())
            try:
                await page.wait_for_function(args.ready_js, timeout=20000)
            except Exception:
                await page.wait_for_timeout(2000)
            primitives = PlaywrightPrimitives(page, out / "shots", observe_js=args.observe_js,
                                              fields=[f for f in args.fields.split(",") if f])
            contract = EvidenceContract(atom_id=args.atom, property=args.goal, observable=args.goal,
                                        requires_image=args.requires_image,
                                        requires_state=args.requires_state)
            agent = ModelAgent(out / "calls", args.model, args.goal, timeout=args.model_timeout)
            result = await run_loop_async(agent, primitives, contract,
                                          budget=LoopBudget(max_rounds=args.max_rounds,
                                                            max_frames=args.max_frames),
                                          observe_each_turn=True)
            (out / "transcript.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
            return {"rounds": result["rounds"], "frames": result["frames_used"],
                    "verdict": result["result"], "ledger": len(result["ledger"])}
        finally:
            await browser.close()


def atom_case(shard: Path, atom_id: str) -> dict:
    """Derive the agent goal and evidence kinds from the frozen candidate atom."""
    import json as _json
    prepared_root = Path(shard)
    candidate = next(iter(sorted(prepared_root.glob("prepared*/cp*.candidate.json"))), None)
    if candidate is None:
        raise SystemExit(f"no candidate under {prepared_root}")
    prepared = candidate.parent
    doc = _json.loads(candidate.read_text())
    for row in doc["detailed_rubrics"]["rubrics"]:
        for atom in row.get("atoms") or []:
            if atom["id"] != atom_id:
                continue
            contract = atom.get("contract") or {}
            kinds = {entry.get("kind") for entry in contract.get("evidence") or []}
            template = atom.get("template") or {}
            goal = (f"{template.get('property', '')} | observable: {template.get('observable', '')}"
                    f" | expected: {contract.get('expected', '')}")
            trajectory = _json.loads((prepared / "trajectory.json").read_text())
            return {"goal": goal.strip(), "root": trajectory["root"],
                    "entry": trajectory["rounds"][-1].get("entry", "index.html"),
                    "requires_image": "image" in kinds, "requires_state": "state" in kinds}
    raise SystemExit(f"atom not found: {atom_id}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root")
    parser.add_argument("--shard")
    parser.add_argument("--atom-id")
    parser.add_argument("--entry", default="index.html")
    parser.add_argument("--observe-js", default="window.__arena_state || {}")
    parser.add_argument("--ready-js", default="() => !!window.__arena_state")
    parser.add_argument("--goal")
    parser.add_argument("--atom", default="AGENT")
    parser.add_argument("--requires-image", action="store_true")
    parser.add_argument("--requires-state", action="store_true")
    parser.add_argument("--fields", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--model", default="MiniMax-M3.1-Flash")
    parser.add_argument("--max-rounds", type=int, default=20)
    parser.add_argument("--max-frames", type=int, default=3000)
    parser.add_argument("--model-timeout", type=int, default=180)
    args = parser.parse_args()
    if args.shard:
        case = atom_case(Path(args.shard), args.atom_id)
        args.root = case["root"]
        args.entry = case["entry"]
        args.goal = args.goal or case["goal"]
        args.requires_image = case["requires_image"]
        args.requires_state = case["requires_state"]
    if not args.root or not args.goal:
        raise SystemExit("either --root/--goal or --shard/--atom-id is required")
    print(json.dumps(asyncio.run(main_async(args)), ensure_ascii=False))


if __name__ == "__main__":
    main()
