"""Freeze one successful agent run, then replay it N times and check the verdicts agree.

This is the measurement the user's requirement turns on: "accuracy from repeated scoring, with
consistency achieved". A single agent success is not repeatable by construction, so the loop's
transcript is frozen into a deterministic plan and the plan is replayed without any model.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def make_check(target: str):
    """The verdict for one replay: does the last observation satisfy the goal predicate?

    Evaluated with node so the predicate is the same JavaScript the agent was given, not a Python
    re-implementation that could drift from it.
    """
    import shutil
    import subprocess

    node = shutil.which("node")

    def check(observed):
        reads = observed.get("reads") or []
        if not reads:
            return {"status": "UNKNOWN", "reason": "no observation was taken"}
        last = reads[-1]["values"]
        program = ("let s='';process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>{"
                   "const {S,expr}=JSON.parse(s);"
                   "try{const f=new Function('S','return ('+expr+')');"
                   "process.stdout.write(JSON.stringify({ok:true,value:f(S)===true}))}"
                   "catch(e){process.stdout.write(JSON.stringify({ok:false,err:String(e).slice(0,150)}))}});")
        done = subprocess.run([node, "-e", program],
                              input=json.dumps({"S": last, "expr": target}),
                              text=True, capture_output=True, timeout=30)
        try:
            out = json.loads(done.stdout)
        except ValueError:
            return {"status": "ERROR", "reason": (done.stderr or done.stdout)[-200:]}
        if not out.get("ok"):
            return {"status": "ERROR", "reason": out.get("err")}
        return {"status": "PASS" if out.get("value") else "FAIL"}
    return check


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--transcript", type=Path, required=True, help="a run_agent / experiment report")
    ap.add_argument("--game", type=Path, required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--fields", default="", help="comma-separated state fields to read each step")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--out", type=Path, default=Path("/tmp/replay_consistency.json"))
    args = ap.parse_args()

    from app.services.lean_assertion.agent_loop import freeze, replay

    report = json.loads(args.transcript.read_text(encoding="utf-8"))
    plan = freeze(report.get("transcript") or [], meta={"target": args.target,
                                                       "atom_id": report.get("atom_id")})
    print(f"frozen plan  : {len(plan['steps'])} steps")
    for step in plan["steps"]:
        print("   ", json.dumps(step, ensure_ascii=False))
    fields = [f for f in args.fields.split(",") if f] or ["phase"]
    print(f"reading      : {fields}")

    result = await replay(entry=args.game / "index.html", plan=plan,
                          check=make_check(args.target), repeats=args.repeats,
                          fields=fields)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

    print()
    for run in result["runs"]:
        print(f"  replay {run['attempt']}: {run['verdict'].get('status'):6} "
              f"frames={run['frames']:<5} final={json.dumps(run['final_read'], ensure_ascii=False)[:110]}")
    print()
    print(f"verdicts            : {result['verdicts']}")
    print(f"verdict agreement   : {result['verdict_agreement']}")
    print(f"final state agreement: {result['final_state_agreement']}")
    print(f"report -> {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
