"""Real run of the arrival channel on a real artifact.

Takes a frozen package plus the atoms to attempt, asks the real model for a controller per atom,
drives the game with it, and reports whether it arrived and what the assertion said. This is the
only way to know whether the arrival channel actually closes the gap it was built for.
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


def load_atoms(directory: Path, wanted: list[str] | None, limit: int, checkpoint: str = "cp07"):
    candidate = json.loads((directory / "inputs" / f"{checkpoint}.candidate.json").read_text(encoding="utf-8"))
    parents = candidate["detailed_rubrics"]["rubrics"]
    atoms = []
    for parent in parents:
        for atom in parent.get("atoms") or []:
            item = {**atom, "atom_id": atom["id"], "parent_id": parent["criterion_id"],
                    "parent_text": parent.get("original_text") or ""}
            if wanted and not any(w in atom["id"] for w in wanted):
                continue
            atoms.append(item)
    return candidate, directory / "game" / checkpoint, atoms[:limit] if limit else atoms


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("package", type=Path)
    ap.add_argument("provider", default="glmflash")
    ap.add_argument("--atoms", default="", help="substrings of atom ids to attempt")
    ap.add_argument("--limit", type=int, default=4)
    ap.add_argument("--out", type=Path, default=Path("/tmp/real_arrival.json"))
    ap.add_argument("--checkpoint", default="cp07")
    args = ap.parse_args()

    from llm import chat
    from app.services.lean_assertion import recovery

    specification, game, atoms = load_atoms(args.package, args.atoms.split(",") if args.atoms else None,
                                            args.limit, args.checkpoint)
    prompt_file = args.package / "inputs" / "trajectory.json"
    task_prompt = ""
    if prompt_file.is_file():
        data = json.loads(prompt_file.read_text(encoding="utf-8"))
        task_prompt = data.get("task_prompt") or data.get("prompt") or ""
    if not task_prompt:
        task_prompt = "\n".join(p.get("original_text") or ""
                                for p in specification["detailed_rubrics"]["rubrics"])[:10000]

    calls = {"n": 0, "s": 0.0}

    async def model_call(messages, harness_id, timeout):
        calls["n"] += 1
        t = time.time()
        # 8000 was not enough: on T021 the model spent 7998 of them on reasoning and returned an
        # empty string with finish_reason=length, which looked like "the model has no answer".
        # state_pass has always used 40000 for the same class of call.
        reply = await asyncio.to_thread(chat, args.provider, messages, max_tokens=40000)
        calls["s"] += time.time() - t
        text = reply.get("text") or ""
        finish = reply.get("finish_reason")
        used = (reply.get("usage") or {}).get("completion_tokens")
        print(f"  plan call {calls['n']}: {len(text)} chars, {reply.get('seconds')}s, "
              f"finish={finish}, completion_tokens={used}")
        if not text.strip():
            raise RuntimeError(f"the model returned nothing (finish_reason={finish}, "
                               f"completion_tokens={used}); a truncated reasoning budget is the "
                               f"usual cause")
        return text

    print(f"package : {args.package}")
    print(f"game    : {game}")
    print(f"atoms   : {[a['atom_id'] for a in atoms]}")

    snapshots = None
    try:
        snapshot = await recovery.probe_state(game / "index.html")
        if isinstance(snapshot, dict) and snapshot:
            snapshots = {"initial": snapshot}
            print(f"state probe : {len(snapshot)} top-level fields, e.g. "
                  f"{list(snapshot)[:8]}")
    except Exception as error:  # noqa: BLE001
        print(f"state probe failed: {type(error).__name__}: {error}")

    results = []
    started = time.time()
    for atom in atoms:
        t0 = time.time()
        try:
            plan = await recovery._plan_arrival(atom, task_prompt, model_call, "lean-arrival", 900,
                                                snapshots=snapshots)
        except Exception as error:  # noqa: BLE001
            # The message is the whole value of this report: a PLAN_ERROR with error=None told me
            # nothing on the first T021 run and cost a debugging round.
            results.append({"atom_id": atom["atom_id"], "status": "PLAN_ERROR",
                            "error": f"{type(error).__name__}: {error}"[:500]})
            print(f"  -> PLAN_ERROR {type(error).__name__}: {str(error)[:200]}")
            continue
        from app.services.lean_assertion.combined import arrival_usable, run_combined, verdict_from_shots
        if not arrival_usable(plan):
            results.append({"atom_id": atom["atom_id"], "status": "NOT_FEASIBLE",
                            "reason": plan.get("infeasible_reason"),
                            "seconds": round(time.time() - t0, 1)})
            continue
        record = await run_combined(entry=game / "index.html", plan=plan,
                                    shot_dir=Path("/tmp/arrival-shots") / atom["atom_id"].replace("/", "_"),
                                    arrival=plan)
        arrival = record.get("arrival") or {}
        verdict = verdict_from_shots(plan, record, {}) if arrival.get("reached") else None
        results.append({"atom_id": atom["atom_id"],
                        "status": (verdict or {}).get("status", "NOT_REACHED"),
                        "reached": arrival.get("reached"),
                        "frames_used": arrival.get("frames_used"),
                        "end_phase": arrival.get("end_phase"),
                        "stalled_frames": arrival.get("stalled_frames"),
                        "fields_missing": arrival.get("fields_missing"),
                        "controller_error": arrival.get("error"),
                        "reasoning": str((verdict or {}).get("reasoning"))[:300],
                        "seconds": round(time.time() - t0, 1)})
        print(f"  -> {results[-1]['status']} reached={arrival.get('reached')} "
              f"frames={arrival.get('frames_used')} {results[-1]['seconds']}s")

    report = {"package": str(args.package), "provider": args.provider,
              "elapsed_seconds": round(time.time() - started, 1),
              "plan_calls": calls["n"], "plan_seconds": round(calls["s"], 1),
              "results": results}
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print()
    print(f"elapsed {report['elapsed_seconds']}s ({calls['n']} plan calls, {calls['s']:.0f}s in model)")
    arrived = sum(1 for r in results if r.get("reached"))
    decisive = sum(1 for r in results if r.get("status") in ("PASS", "FAIL"))
    print(f"arrived {arrived}/{len(results)}  decisive {decisive}/{len(results)}")
    print(f"report -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
