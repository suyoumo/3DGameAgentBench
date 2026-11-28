"""The small experiment that decides whether an observing agent is worth building.

One real artifact, one reachable target the fixed pipeline could not hit, one agent with four
primitives and a hard budget. Success criterion is stated up front and is not a matter of taste:
does the agent reach a state the blind planner never did, and does its answer survive the host's
citation check?
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/"
                            "评估点类型分析与评估器优化_20261127/tools")))


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", type=Path, required=True)
    ap.add_argument("--provider", default="minimax")
    ap.add_argument("--target", default="S.rally_state === 'Rally'")
    ap.add_argument("--atom", default="serving a volleyball")
    ap.add_argument("--expect", default="the ball is in play: rally_state becomes Rally",
                    help="what must hold once the target is reached")
    ap.add_argument("--out", type=Path, default=Path("/tmp/agent_experiment.json"))
    ap.add_argument("--turns", type=int, default=20)
    args = ap.parse_args()

    from llm import chat
    from app.services.lean_assertion.agent_loop import run_agent

    calls = {"n": 0, "s": 0.0}

    async def model_call(messages, harness_id, timeout, images=None):
        calls["n"] += 1
        system = messages.get("system")
        user = messages["messages"][0]["content"]
        if images:
            # A caption request: the model must actually see the pixels.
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
        started = time.time()
        reply = await asyncio.to_thread(chat, args.provider, payload,
                                        max_tokens=16000, json_mode=json_mode)
        calls["s"] += time.time() - started
        return reply.get("text") or ""

    # A real atom carries a frozen contract; the experiment should exercise the strict path
    # rather than the "nothing declared" fallback.
    atom = {"atom_id": "experiment", "check": args.atom, "expect": args.expect,
            "contract": {"evidence": [{"kind": "state"}], "expected": args.expect}}
    print(f"game    : {args.game}")
    print(f"target  : {args.target}")
    print(f"provider: {args.provider}")
    started = time.time()
    result = await run_agent(entry=args.game / "index.html", atom=atom, target=args.target,
                             model_call=model_call, harness_id="agent-experiment",
                             budget={"max_turns": args.turns, "max_frames": 3000, "max_screenshots": 6},
                             required_kinds=None)  # the atom's contract decides
    elapsed = time.time() - started
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print()
    print(f"elapsed    : {elapsed:.1f}s ({calls['n']} model calls, {calls['s']:.0f}s in model)")
    print(f"turns      : {result['turns']}  budget used: {result['budget_used']}")
    print(f"status     : {result['status']}  substantiated: {result['substantiated']}")
    if not result["substantiated"]:
        print(f"  rejected : {result['unsubstantiated_because']}")
    print(f"claim      : {result['claim'][:200]}")
    print(f"cites      : {result['cites']}")
    if result.get("error"):
        print(f"error      : {result['error']}")
    print()
    print("actions taken:")
    for row in result["transcript"]:
        a = row["action"]
        detail = {k: v for k, v in a.items() if k != "tool"}
        print(f"  {row['turn']:2}. {a.get('tool'):11} {json.dumps(detail, ensure_ascii=False)[:110]}")
    print(f"\nreport -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
