"""Real run of the lean state channel on a real frozen artifact.

This is not a unit test: it loads the actual T026 game, the actual frozen rubric, and the actual
atom texts prepared by scripts/prepare_hardbench_v5.py, then plans and executes the state channel
with a real model. Its purpose is to measure what the channel actually delivers, not what it
should deliver.

Usage:
    python tools/real_lean_run.py <frozen-package-dir> <provider> [--atoms N] [--out FILE]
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


def load_package(directory: Path, limit: int | None):
    """The frozen candidate plus its game, flattened into the atoms the planner expects."""
    candidate = json.loads((directory / "inputs" / "cp07.candidate.json").read_text(encoding="utf-8"))
    specification = candidate
    game = directory / "game" / "cp07"
    if not (game / "index.html").is_file():
        raise SystemExit(f"no game entry under {game}")
    atoms = []
    for parent in specification["detailed_rubrics"]["rubrics"]:
        for atom in parent.get("atoms") or []:
            atoms.append({**atom, "atom_id": atom["id"], "parent_id": parent["criterion_id"],
                          "parent_text": parent.get("original_text") or ""})
    return specification, game, atoms[:limit] if limit else atoms


def task_prompt_for(directory: Path, specification: dict) -> str:
    """The task text if the package kept it; otherwise the parent texts, which name the mechanics."""
    for name in ("trajectory.json", "request.json"):
        path = directory / "inputs" / name
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            for key in ("task_prompt", "prompt"):
                if isinstance(data.get(key), str) and data[key].strip():
                    return data[key]
            rounds = data.get("rounds") or []
            if rounds and isinstance(rounds[0], dict) and rounds[0].get("prompt"):
                return rounds[0]["prompt"]
    parents = "\n".join(p.get("original_text") or ""
                        for p in specification["detailed_rubrics"]["rubrics"])
    return ("This is a browser game. Its scored requirements follow; read them for the real "
            "controls and goal.\n" + parents)[:12000]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("package", type=Path)
    parser.add_argument("provider", default="glmflash")
    parser.add_argument("--atoms", type=int, default=6)
    parser.add_argument("--out", type=Path, default=Path("/tmp/real_lean_run.json"))
    parser.add_argument("--batch-size", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()

    from llm import chat  # the shared OpenAI-compatible client
    from app.services.lean_assertion.state_pass import evaluate_lean_atoms

    specification, game, atoms = load_package(args.package, args.atoms)
    task_prompt = task_prompt_for(args.package, specification)
    print(f"package      : {args.package}")
    print(f"game         : {game}")
    print(f"atoms        : {len(atoms)}")
    print(f"task prompt  : {len(task_prompt)} chars")

    calls = {"n": 0, "seconds": 0.0, "tokens": 0}

    async def model_call(messages, harness_id, timeout):
        calls["n"] += 1
        started = time.time()
        reply = await asyncio.to_thread(chat, args.provider, messages,
                                        max_tokens=40000, effort=None)
        calls["seconds"] += time.time() - started
        usage = reply.get("usage") or {}
        calls["tokens"] += (usage.get("total_tokens") or 0)
        text = reply.get("text") or ""
        print(f"  plan call {calls['n']}: {len(text)} chars, "
              f"{reply.get('seconds')}s, finish={reply.get('finish_reason')}")
        return text

    started = time.time()
    outcome = await evaluate_lean_atoms(
        source=game, entry="index.html", atoms=atoms, task_prompt=task_prompt,
        model_call=model_call, harness_id=f"lean-real-{args.provider}",
        timeout=args.timeout, batch_size=args.batch_size)
    elapsed = time.time() - started

    report = {"package": str(args.package), "provider": args.provider,
              "atoms": len(atoms), "elapsed_seconds": round(elapsed, 1),
              "plan_calls": calls["n"], "plan_seconds": round(calls["seconds"], 1),
              "plan_tokens": calls["tokens"],
              "stats": outcome["stats"],
              "diagnostics": [{k: row.get(k) for k in
                               ("atom_id", "status", "unknown_reason", "judgment_completed", "reasoning",
                                "evaluator_route", "coverage")} for row in outcome["diagnostics"]],
              "plans": outcome["plans"]}
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print()
    print(f"elapsed      : {elapsed:.1f}s ({calls['n']} plan calls, {calls['seconds']:.1f}s in model)")
    print(f"stats        : {outcome['stats']}")
    decisive = [row for row in outcome["diagnostics"] if row["status"] in ("PASS", "FAIL")]
    print(f"decisive     : {len(decisive)}/{len(outcome['diagnostics'])}")
    for row in outcome["diagnostics"]:
        print(f"  {row['atom_id'][:34]:34} {row['status']:12} {str(row.get('unknown_reason'))[:40]:40} "
              f"{str(row.get('reasoning'))[:60]}")
    print(f"\nreport -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
