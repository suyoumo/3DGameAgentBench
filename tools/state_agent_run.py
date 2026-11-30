"""Run the state-agent channel on real state atoms and report what it actually decided.

Why this tool exists
--------------------
The state channel had two measured problems and no numbers behind either fix:

  1. the scripted route produced 0 decisive verdicts on 12 atoms across four providers, with a
     valid 2-3 KB plan returned every time -- so it was the architecture, not the model;
  2. the agent route accepted the MODEL's status after checking only that a state reading had
     been cited, so every state verdict was an opinion with a hash attached.

This runs the repaired channel -- model writes a predicate, the HOST evaluates it, a vacuity probe
on a fresh page refuses a predicate that already held before any action -- and prints, per atom,
which of those actually happened. Nothing here is a proxy for a verdict: `mechanized` is the flag
that separates a host-evaluated PASS/FAIL from a narrative.

Usage:
  python tools/state_agent_run.py --spec <candidate.json> --game <dir> --provider glmflash \
      --atoms 6 --turns 14 --out /tmp/state_agent_T021.json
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


def state_atoms(spec, *, limit=None):
    """The atoms whose frozen contract asks for exported state and that a read can satisfy."""
    out = []
    for parent in spec["detailed_rubrics"]["rubrics"]:
        for atom in parent.get("atoms") or []:
            contract = atom.get("contract") or {}
            kinds = {e.get("kind") for e in (contract.get("evidence") or [])
                     if isinstance(e, dict) and e.get("kind")}
            if not (kinds & {"state", "event", "geometry"}):
                continue
            if kinds - {"state", "event", "geometry", "image", "video", "hud"}:
                continue
            if "audio" in kinds:
                continue
            from app.services.lean_assertion import atom_text
            out.append({"atom_id": atom["id"], "parent_id": parent["criterion_id"],
                        "check": atom_text(atom),
                        "expect": contract.get("expected") or "",
                        "input_or_trigger": contract.get("input_or_trigger") or "",
                        "contract": contract})
    return out[:limit] if limit else out


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--game", type=Path, required=True, help="directory holding index.html")
    ap.add_argument("--provider", default="glmflash")
    ap.add_argument("--atoms", type=int, default=6)
    ap.add_argument("--turns", type=int, default=14)
    ap.add_argument("--timeout", type=float, default=240)
    ap.add_argument("--out", type=Path, default=Path("/tmp/state_agent_run.json"))
    args = ap.parse_args()

    from llm import chat
    from app.services.lean_assertion.agent_loop import run_agent

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    atoms = state_atoms(spec, limit=args.atoms)
    print(f"spec    : {args.spec}")
    print(f"game    : {args.game}")
    print(f"provider: {args.provider}")
    print(f"atoms   : {len(atoms)}", flush=True)

    calls = {"n": 0, "s": 0.0}

    async def model_call(messages, harness_id, timeout, images=None):
        calls["n"] += 1
        system = messages.get("system")
        user = messages["messages"][0]["content"]
        if images:
            # A caption/audit request: the model must actually see the pixels.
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
        # retries=1 on purpose: a hanging provider multiplied by the client's default 6 retries
        # turns one slow call into a half-hour stall. Measured: a caption request sat on an
        # established connection for 3+ minutes while nothing else advanced.
        reply = await asyncio.to_thread(chat, args.provider, payload, max_tokens=24000,
                                        json_mode=json_mode, timeout=args.timeout, retries=1)
        calls["s"] += time.time() - started
        return reply.get("text") or ""

    rows = []
    started = time.time()
    for atom in atoms:
        turn_started = time.time()
        print(f"  -- {atom['atom_id']} starting: {atom['check'][:70]}", flush=True)
        try:
            outcome = await run_agent(
                entry=args.game / "index.html",
                atom={"atom_id": atom["atom_id"], "check": atom["check"],
                      "expect": atom["expect"], "input_or_trigger": atom["input_or_trigger"],
                      "contract": atom["contract"]},
                target="", model_call=model_call, harness_id="state-agent-run",
                timeout=args.timeout,
                budget={"max_turns": args.turns, "max_frames": 3000, "max_screenshots": 4},
                log=lambda msg: print(f"     {msg}", flush=True))
        except Exception as error:  # noqa: BLE001 - one atom must not stop the pass
            rows.append({"atom_id": atom["atom_id"], "status": "RUN_ERROR",
                         "error": f"{type(error).__name__}: {error}"[:300]})
            print(f"  {atom['atom_id'][-18:]:19} RUN_ERROR {type(error).__name__}", flush=True)
            continue
        predicate = outcome.get("predicate") or {}
        row = {"atom_id": atom["atom_id"], "check": atom["check"][:200],
               "status": outcome["status"], "mechanized": outcome.get("mechanized"),
               "substantiated": outcome["substantiated"],
               "reason": outcome.get("unsubstantiated_because"),
               "turns": outcome["turns"], "claim": outcome["claim"][:300],
               "predicate": predicate,
               "seconds": round(time.time() - turn_started, 1),
               "transcript": [t["action"] for t in outcome.get("transcript") or []]}
        rows.append(row)
        print(f"  {atom['atom_id'][-18:]:19} {outcome['status']:8} "
              f"mech={str(outcome.get('mechanized')):5} turns={outcome['turns']:2} "
              f"{(predicate.get('unknown_reason') or predicate.get('predicate') or '')!s:.70}",
              flush=True)

    report = {"spec": str(args.spec), "game": str(args.game), "provider": args.provider,
              "elapsed_seconds": round(time.time() - started, 1),
              "calls": calls["n"], "model_seconds": round(calls["s"], 1), "rows": rows}
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    decided = [r for r in rows if r["status"] in {"PASS", "FAIL"}]
    mechanized = [r for r in rows if r.get("mechanized")]
    print(f"\nelapsed: {report['elapsed_seconds']}s ({calls['n']} calls, {calls['s']:.0f}s model)")
    print(f"decided : {len(decided)}/{len(rows)}   mechanized: {len(mechanized)}")
    print(f"statuses: " + ", ".join(f"{r['atom_id'][-14:]}={r['status']}" for r in rows))
    print(f"report  -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
