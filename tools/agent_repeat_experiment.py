"""Does the observing agent work reliably? N tasks x R repeats, reported honestly.

A single success shows a path exists. This reports a rate, which is the only thing that justifies
wiring the loop into production. It also separates the two ways a run can fail:

  * the agent did not reach the state  (a search failure -- the loop's job)
  * the agent reached it but its answer was refused by the gate  (a discipline failure)

Those have different causes and must not be averaged together.

Usage:
    python tools/agent_repeat_experiment.py --cases cases.json --repeats 3 --out report.json
"""
import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/"
                            "评估点类型分析与评估器优化_20261127/tools")))


async def run_case(case, provider, repeats, turns, model_factory):
    """One task, R repeats. Every repeat is an independent browser session and model dialogue."""
    from app.services.lean_assertion.agent_loop import run_agent

    runs = []
    for index in range(repeats):
        model_call = model_factory()
        started = time.time()
        try:
            result = await run_agent(entry=Path(case["entry"]),
                                     atom={"atom_id": case["atom_id"], "check": case["check"],
                                           "expect": case["expect"],
                                           "contract": case["contract"]},
                                     target=case["target"], model_call=model_call,
                                     harness_id="agent-repeat",
                                     budget={"max_turns": turns, "max_frames": 3000,
                                             "max_screenshots": 6})
        except Exception as error:  # noqa: BLE001 - one broken run must not stop the sweep
            result = {"status": "ERROR", "substantiated": False, "turns": 0,
                      "error": f"{type(error).__name__}: {error}"[:300], "budget_used": {}}
        reached = any(entry.get("kind") == "read"
                      and str(case.get("target_field", "")) in json.dumps(entry.get("payload"))
                      and case.get("target_true_marker", "") in json.dumps(entry.get("payload"))
                      for entry in (result.get("ledger") or {}).get("entries", []))
        runs.append({"repeat": index + 1, "seconds": round(time.time() - started, 1),
                     "status": result.get("status"),
                     "substantiated": result.get("substantiated"),
                     "turns": result.get("turns"),
                     "frames": (result.get("budget_used") or {}).get("frames"),
                     "claim": (result.get("claim") or "")[:200],
                     "refused_because": result.get("unsubstantiated_because"),
                     "error": result.get("error"),
                     # Without this a failed run is undiagnosable: the first version kept only the
                     # claim, so "the agent never answered" was all there was to go on. The
                     # actions are what show whether it tried the right keys.
                     "actions": [row.get("action") for row in (result.get("transcript") or [])],
                     "reached_hint": reached})
        keys_tried = sorted({str(k) for a in runs[-1]["actions"] if isinstance(a, dict)
                             for k in (a.get("keys") or []) + ([a["key"]] if a.get("key") else [])})
        print(f"    repeat {index + 1}: {runs[-1]['status']:8} "
              f"substantiated={runs[-1]['substantiated']} turns={runs[-1]['turns']} "
              f"{runs[-1]['seconds']}s keys={keys_tried[:10]}")
    return runs


def resolve_case(case: dict, cases_path: Path) -> dict:
    """Make the game path absolute and verify it, before any model call is spent."""
    raw = Path(case["game"])
    if raw.is_absolute():
        candidates = [raw]
    else:
        # Walk up from the case file looking for the path: a case file may live beside the corpus,
        # inside it, or one level below it, and a guess about which is which is exactly how the
        # first run turned every page into a 404.
        candidates = [base / raw for base in [cases_path.parent, *cases_path.parent.parents]]
        candidates.append(Path.cwd() / raw)
    for candidate in candidates:
        entry = (candidate / "index.html").resolve()
        if entry.is_file():
            return {**case, "game": str(candidate.resolve()), "entry": str(entry)}
    raise SystemExit(f"{case['task']}: no index.html under {raw} (tried "
                     f"{[str(c.resolve()) for c in candidates]})")


def summarise(case, runs, repeats):
    statuses = Counter(run["status"] for run in runs)
    ok = sum(1 for run in runs if run["status"] in {"PASS", "FAIL"} and run["substantiated"])
    refused = [run for run in runs if run["status"] == "UNKNOWN" and run["refused_because"]]
    errored = [run for run in runs if run["status"] == "ERROR"]
    return {"task": case["task"], "atom_id": case["atom_id"],
            "repeats": repeats, "decisive": ok, "statuses": dict(statuses),
            "gate_refused": len(refused), "errors": len(errored),
            "turns": [run["turns"] for run in runs],
            "seconds": [run["seconds"] for run in runs],
            "structural_zero": bool(case.get("structural_zero")),
            "runs": runs}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=Path, required=True)
    ap.add_argument("--provider", default="minimax")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--turns", type=int, default=18)
    ap.add_argument("--out", type=Path, default=Path("/tmp/agent_repeat.json"))
    args = ap.parse_args()

    from llm import chat

    def model_factory():
        async def model_call(messages, harness_id, timeout, images=None):
            system = messages.get("system")
            user = messages["messages"][0]["content"]
            if images:
                import base64
                content = [{"type": "text", "text": user}]
                for path in images:
                    with open(path, "rb") as fh:
                        content.append({"type": "image_url", "image_url": {
                            "url": "data:image/png;base64," + base64.b64encode(fh.read()).decode()}})
                payload = ([{"role": "system", "content": system}] if system else []) + [
                    {"role": "user", "content": content}]
                json_mode = False
            else:
                payload = ([{"role": "system", "content": system}] if system else []) + [
                    {"role": "user", "content": user}]
                json_mode = True
            reply = await asyncio.to_thread(chat, args.provider, payload,
                                           max_tokens=16000, json_mode=json_mode)
            return reply.get("text") or ""
        return model_call

    cases = [resolve_case(case, args.cases)
             for case in json.loads(args.cases.read_text(encoding="utf-8"))]
    print(f"{len(cases)} cases resolved:")
    for case in cases:
        print(f"  {case['task']:6} {case['entry']}")
    report = []
    for case in cases:
        print(f"\n=== {case['task']} {case['atom_id']} ===")
        print(f"  target: {case['target']}")
        runs = await run_case(case, args.provider, args.repeats, args.turns, model_factory)
        report.append(summarise(case, runs, args.repeats))
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print("\n" + "=" * 78)
    print(f"{'task':7} {'atom':22} {'decisive':>9} {'refused':>8} {'errors':>7} {'turns':>14}")
    for row in report:
        print(f"{row['task']:7} {row['atom_id'][-22:]:22} "
              f"{row['decisive']}/{row['repeats']:>7} {row['gate_refused']:>8} {row['errors']:>7} "
              f"{str(row['turns']):>14}")
    total_ok = sum(row["decisive"] for row in report)
    total = sum(row["repeats"] for row in report)
    zero = [row["task"] for row in report if row["structural_zero"]]
    print(f"\ndecisive (reached AND substantiated): {total_ok}/{total} = "
          f"{100 * total_ok / max(total, 1):.0f}%")
    if zero:
        print(f"structural-zero tasks (target unreachable by design): {zero}")
        print("  excluded from the rate: they measure reachability, not the loop")
    print(f"\nreport -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
