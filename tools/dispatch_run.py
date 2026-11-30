"""Run one task's dispatch plan end to end and report what it decided.

This is the batch entry point: give it a task and an artifact, it classifies every atom, runs the
channels the plan names, and prints per-channel outcomes plus the remaining gaps. It is what
"flow the evaluatable atoms through" means concretely.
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
sys.path.insert(0, str(REPO / "tools"))


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--package", type=Path, required=True, help="frozen package dir (has inputs/ and game/)")
    ap.add_argument("--checkpoint", default=None)
    ap.add_argument("--provider", default="minimax")
    ap.add_argument("--limits", default="", help="channel=n,... to cap atoms per channel")
    ap.add_argument("--call-timeout", type=int, default=180,
                    help="seconds per model call before it is abandoned")
    ap.add_argument("--repeats", type=int, default=1,
                    help="run each channel N times and fuse; >1 is the honest default")
    ap.add_argument("--out", type=Path, default=Path("/tmp/dispatch_run.json"))
    args = ap.parse_args()

    from llm import chat
    from app.services.lean_assertion import dispatch

    # 1. the frozen specification for this checkpoint
    inputs = args.package / "inputs"
    checkpoint = args.checkpoint
    if checkpoint is None:
        candidates = sorted(inputs.glob("cp*.candidate.json"))
        if not candidates:
            raise SystemExit(f"no candidate under {inputs}")
        checkpoint = candidates[-1].stem.split(".")[0]
    specification = json.loads((inputs / f"{checkpoint}.candidate.json").read_text(encoding="utf-8"))
    game = args.package / "game" / checkpoint
    if not (game / "index.html").is_file():
        raise SystemExit(f"no entry under {game}")

    # 2. classify every atom with the same triage the corpus report uses
    from triage_evaluable import classify_atom, field_names
    scan_path = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/评估器优化/instrumentation_scan_159.json")
    scan = {r["model"]: r for r in json.loads(scan_path.read_text(encoding="utf-8"))
            if r["task"] == args.task}
    if scan:
        best = max(scan.values(), key=lambda r: r.get("state_leaves") or 0)
        exported = field_names(best)
    else:
        exported = set()
    field_spec_path = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化/评估器优化/state_field_spec"
                           f"/{args.task}.fields.json")
    field_spec = (json.loads(field_spec_path.read_text(encoding="utf-8"))
                  if field_spec_path.is_file() else {})
    rows = []
    for parent in specification["detailed_rubrics"]["rubrics"]:
        for atom in parent.get("atoms") or []:
            rows.append(classify_atom(atom, exported, field_spec))
    plan = dispatch.classify({}, rows, task=args.task)

    # 3. seed the results with every atom UNKNOWN: the channels replace what they can decide
    criteria = [{"id": p["criterion_id"], "description": p.get("original_text") or "",
                 "weight": p.get("weight", 1)} for p in specification["detailed_rubrics"]["rubrics"]]
    results = [{"criterion_id": c["id"], "diagnostics": [
        {"atom_id": row["atom_id"], "case_id": "default", "criterion_id": c["id"],
         "status": "UNKNOWN", "judgment_completed": False,
         "unknown_reason": "unplannable_adapter_route",
         "reasoning": "seeded for dispatch; a channel may replace this",
         "dimension": "LOGIC", "category": "MECHANICS", "role": None, "case_text": row["why"]}
        for row in rows if row["atom_id"].startswith(c["id"] + ".") or True
        for _ in [0]][:0] or []} for c in criteria]
    # simpler: one row per criterion holding its own atoms
    by_parent = {}
    for parent in specification["detailed_rubrics"]["rubrics"]:
        by_parent[parent["criterion_id"]] = [a["id"] for a in parent.get("atoms") or []]
    results = []
    for c in criteria:
        diags = []
        for index, atom_id in enumerate(by_parent[c["id"]]):
            match = next((row for row in rows if row["atom_id"] == atom_id), None)
            diags.append({"id": f"{atom_id}/default", "atom_id": atom_id, "case_id": "default",
                          "criterion_id": c["id"],
                          "status": "UNKNOWN", "judgment_completed": False,
                          "unknown_reason": "unplannable_adapter_route",
                          "reasoning": (match or {}).get("why") or "seeded for dispatch",
                          "dimension": "LOGIC", "category": "MECHANICS", "role": None,
                          "case_text": (match or {}).get("why") or ""})
        results.append({"criterion_id": c["id"], "diagnostics": diags})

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
            # A per-call ceiling plus one retry. The client's own default is a 30-minute timeout
            # with six retries, which is fine for a batch job and wrong for an interactive
            # dispatch: measured, one run sat at 0% CPU for 38 minutes with no output.
            try:
                reply = await asyncio.wait_for(
                    asyncio.to_thread(chat, args.provider, payload, max_tokens=16000,
                                      json_mode=json_mode, timeout=int(args.call_timeout),
                                      retries=1),
                    timeout=float(args.call_timeout) + 30)
            except asyncio.TimeoutError:
                raise RuntimeError(f"model call exceeded {args.call_timeout}s")
            return reply.get("text") or ""
        return model_call

    limits = {}
    for piece in filter(None, (args.limits or "").split(",")):
        key, _, value = piece.partition("=")
        limits[key.strip()] = int(value)

    print(f"task        : {args.task} ({checkpoint})")
    print(f"package     : {args.package}")
    print(f"atoms       : {plan.atoms}")
    print(f"plan        : {plan.summary()['buckets']}")
    print(f"gaps        : {plan.summary()['gaps']}")
    print(f"limits      : {limits or 'none (all)'}\n")

    started = time.time()
    def progress(msg):
        print(f"[{time.time()-started:6.1f}s] {msg}", flush=True)
    progress(f"starting {args.repeats} repeat(s)")
    merged, report = await dispatch.run_plan(
        plan=plan, specification=specification, results=results, criteria=criteria,
        source=game, entry="index.html",
        task_prompt="\n".join(p.get("original_text") or ""
                              for p in specification["detailed_rubrics"]["rubrics"])[:10000],
        model_call=model_factory(), harness_id="dispatch-run", timeout=600,
        shot_root=Path("/tmp/dispatch-shots") / args.task, limits=limits,
        repeats=args.repeats)
    elapsed = time.time() - started
    report["task"] = args.task
    report["elapsed_seconds"] = round(elapsed, 1)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"{'channel':14} {'requested':>10} {'decided':>8}  note")
    for row in report["channels"]:
        note = row.get("note") or row.get("error") or json.dumps(row.get("detail") or {})[:60]
        print(f"{row['channel']:14} {row['requested']:10} {row['decided']:8}  {note}")
    print()
    print(f"decided total : {report['decided_total']}/{plan.atoms} "
          f"({100*report['decided_total']/max(plan.atoms,1):.1f}%)")
    print(f"elapsed       : {elapsed:.1f}s")
    print(f"report -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
