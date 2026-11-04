"""Use the repository native Plan executor with a pinned advisory-reviewed plan."""
import asyncio
import hashlib
import json
import os
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO), str(REPO/"runtime_module"), str(REPO/"authoring_module")]
from app.services.scene_harness import Plan, execute_plan, validate_captured_runtime, digest_files
from app.services.scene_advisory import validate_scene_audit, adapter_findings

source = pathlib.Path(os.environ["GAME_JUDGE_SOURCE"])
work = pathlib.Path(os.environ["GAME_JUDGE_WORK"])
entry = os.environ["GAME_JUDGE_ENTRY"]


async def main():
    plan_path = pathlib.Path(os.environ["GAME_JUDGE_CAPTURE_PLAN"])
    audit_path = pathlib.Path(os.environ["GAME_JUDGE_CAPTURE_REVIEW"])
    plan = Plan.model_validate(json.loads(plan_path.read_text()))
    if plan.insertions or any(s.prepare_js.strip() != "null" for s in plan.scenarios):
        raise ValueError("Shared plan capture does not permit code insertions/result preparation")
    audit = validate_scene_audit(json.loads(audit_path.read_text()), plan)
    if adapter_findings(audit):
        raise ValueError("Native capture adapter has unresolved findings")
    before = digest_files(source)
    try:
        runtime = await execute_plan(source, entry, plan, work, False)
        validate_captured_runtime(plan, runtime, work, False)
        if digest_files(source) != before:
            raise ValueError("Original Source changed during capture")
        if any(row.get("errors") or row.get("console_errors") for row in runtime):
            raise ValueError("Native execution errors require attribution, not automatic scoring")
        value = {"schema":"functional-native-plan-capture/v1","status":"completed",
                 "source_sha256":before,"plan_sha256":hashlib.sha256(plan_path.read_bytes()).hexdigest(),
                 "audit_sha256":hashlib.sha256(audit_path.read_bytes()).hexdigest(),
                 "events":[e for row in runtime for e in row["events"]],
                 "page_errors":[],"scenarios":runtime,
                 "browser_calls":sum(bool(r.get("navigation")) for r in runtime),
                 "model_calls":0,"model_tokens":0}
    except BaseException as error:
        value = {"schema":"functional-native-plan-capture/v1","status":"failed",
                 "events":[],"page_errors":[],"failure":str(error),"not_game_failure":True}
        (work/"native-state.json").write_text(json.dumps(value,ensure_ascii=False,indent=2))
        raise
    (work/"native-state.json").write_text(json.dumps(value,ensure_ascii=False,indent=2))


asyncio.run(main())
