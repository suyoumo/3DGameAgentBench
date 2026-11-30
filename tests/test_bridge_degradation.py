"""补丁被判不安全时的降级：去掉补丁、用原游戏跑不依赖补丁的场景。

改动前：只要共享补丁被判 unsafe，整轮所有场景连坐、覆盖率归零。
改动后：补丁被移除，引用补丁的场景照旧按条记阻塞，其余场景照原游戏真实执行。
"""
import copy
import runpy
from pathlib import Path

from app.services.scene_advisory import degrade_unsafe_bridge, safe_subplan, validate_scene_audit
from app.services.scene_harness import Plan

fixtures = runpy.run_path(str(Path(__file__).with_name('test_atomic_scene.py')))

INSERTION = {"path": "index.html", "before": "<body>",
             "code": "window.__evalHarness={read:function(){return 1}};",
             "rationale": "Expose original read-only state"}


def plan_with_bridge(*, bridge_scene="second", insertions=(INSERTION,)):
    """`bridge_scene` names __evalHarness in its observe; the other scene stays bridge-free."""
    spec = fixtures['specification'](cases=['first input', 'second input'])
    raw = copy.deepcopy(fixtures['candidate'](spec))
    scene = raw['scenarios'][0]
    first = copy.deepcopy(scene)
    first.update(id='first', atomic_checks=[first['atomic_checks'][0]])
    second = copy.deepcopy(scene)
    second.update(id='second', atomic_checks=[second['atomic_checks'][1]])
    if bridge_scene == 'second':
        second['observe_js'] = "JSON.stringify({v: window.__evalHarness.read()})"
    elif bridge_scene == 'first':
        first['observe_js'] = "JSON.stringify({v: window.__evalHarness.read()})"
    raw['scenarios'] = [first, second]
    raw['insertions'] = [dict(edit) for edit in insertions]
    return Plan.model_validate(raw)


def refused(plan, *issues, bridge="unsafe"):
    return validate_scene_audit({
        "checked_scenario_ids": [s.id for s in plan.scenarios], "bridge_safety": bridge,
        "bridge_reason": "Insertion returns fabricated observations",
        "issues": [dict(issue) for issue in issues]}, plan)


def test_refused_bridge_runs_independent_scenes_on_the_original_game():
    """改动前失败（没有降级入口）；改动后补丁被去掉，不引用补丁的场景可以跑。"""
    plan = plan_with_bridge()
    audit = refused(plan)
    degraded, new_audit, record = degrade_unsafe_bridge(plan, audit)
    assert degraded.insertions == [] and new_audit.bridge_safety == "inert"
    assert record["bridge_dependent_scenarios"] == ["second"]
    assert record["dropped_insertions"] == [INSERTION]
    safe, blocked = safe_subplan(degraded, new_audit)
    assert [s.id for s in safe.scenarios] == ["first"]
    assert {row["scenario_id"] for row in blocked} == {"second"}
    assert all(row["cause"] == "evaluator_error" for row in blocked)


def test_bridge_free_plan_keeps_every_scene():
    plan = plan_with_bridge(bridge_scene=None)
    degraded, new_audit, record = degrade_unsafe_bridge(plan, refused(plan))
    safe, blocked = safe_subplan(degraded, new_audit)
    assert record["bridge_dependent_scenarios"] == [] and blocked == []
    assert [s.id for s in safe.scenarios] == ["first", "second"]


def test_scene_flagged_for_its_own_defect_keeps_the_shared_reason_too():
    plan = plan_with_bridge()
    audit = refused(plan, {"kind": "adapter", "scenario_ids": ["second"], "reason": "wrong binding"})
    degraded, new_audit, record = degrade_unsafe_bridge(plan, audit)
    assert record["bridge_dependent_scenarios"] == ["second"]
    safe, blocked = safe_subplan(degraded, new_audit)
    assert [s.id for s in safe.scenarios] == ["first"]
    assert blocked[0]["reason"].startswith("wrong binding")
    assert "Shared bridge was refused" in blocked[0]["reason"]


def test_atom_level_finding_on_a_bridge_scene_still_withholds_every_check():
    """一次评审只点名某一条检查项的缺陷时，其余检查项本会执行；但场景读补丁就必须整场拦。

    改动前失败：依赖判定排除了已被点名的场景，场景带着读补丁的 boot_js 去执行、必然超时。
    """
    plan = plan_with_bridge()
    audit = validate_scene_audit({
        "checked_scenario_ids": ["first", "second"], "bridge_safety": "uncertain",
        "bridge_reason": "Cannot certify the insertion inert",
        "issues": [{"kind": "adapter", "scenario_ids": ["second"],
                    "reason": "Only this check reads an exported field",
                    "affected_checks": [{"atom_id": plan.scenarios[1].atomic_checks[0].atom_id,
                                         "case_id": plan.scenarios[1].atomic_checks[0].case_id}]}]},
        plan, scope="atom")
    degraded, new_audit, record = degrade_unsafe_bridge(plan, audit, scope="atom")
    assert record["bridge_dependent_scenarios"] == ["second"]
    safe, blocked = safe_subplan(degraded, new_audit, scope="atom")
    assert [s.id for s in safe.scenarios] == ["first"]
    assert {row["scenario_id"] for row in blocked} == {"second"}
    assert len(blocked) == len(plan.scenarios[1].atomic_checks)


def test_global_adapter_finding_is_recorded_with_the_refused_bridge():
    plan = plan_with_bridge()
    audit = refused(plan, {"kind": "adapter", "scenario_ids": [], "reason": "insertion fakes state"})
    degraded, new_audit, record = degrade_unsafe_bridge(plan, audit)
    assert not degraded.insertions
    assert record["assumed_insertion_findings"] == [
        {"kind": "adapter", "scenario_ids": [], "reason": "insertion fakes state"}]
    safe, blocked = safe_subplan(degraded, new_audit)
    assert [s.id for s in safe.scenarios] == ["first"]


def test_inert_bridge_is_untouched():
    plan = plan_with_bridge()
    audit = refused(plan, bridge="inert")
    assert degrade_unsafe_bridge(plan, audit) == (plan, audit, None)


def test_plan_without_insertions_is_untouched():
    plan = plan_with_bridge(insertions=())
    audit = refused(plan)
    assert degrade_unsafe_bridge(plan, audit) == (plan, audit, None)


def test_uncertain_bridge_degrades_too():
    plan = plan_with_bridge()
    degraded, new_audit, record = degrade_unsafe_bridge(plan, refused(plan, bridge="uncertain"))
    assert record["cause"] == "bridge_safety=uncertain" and not degraded.insertions


def test_dependent_scene_still_withholds_its_dependents():
    plan = plan_with_bridge()
    raw = plan.model_dump()
    raw['scenarios'][0]['depends_on'] = ['second']
    raw['scenarios'] = raw['scenarios'][::-1]   # second runs first, first depends on it
    plan = Plan.model_validate(raw)
    degraded, new_audit, _ = degrade_unsafe_bridge(plan, refused(plan))
    safe, blocked = safe_subplan(degraded, new_audit)
    assert safe.scenarios == [] and {row["scenario_id"] for row in blocked} == {"first", "second"}


def test_degraded_audit_keeps_full_scenario_coverage_under_atom_scope():
    plan = plan_with_bridge()
    audit = refused(plan)
    _, new_audit, _ = degrade_unsafe_bridge(plan, audit, scope="atom")
    validate_scene_audit(new_audit.model_dump(mode="json"), plan, scope="atom")


def test_advisory_run_executes_the_bridge_free_scene_on_the_original_game(tmp_path, monkeypatch):
    """改动前失败：补丁被判不安全时整轮不执行。改动后：补丁去掉，不依赖补丁的场景真跑。"""
    import asyncio
    import json

    from test_scene_advisory import two_scene_spec

    spec, plan = two_scene_spec()
    raw = plan.model_dump()
    raw["insertions"] = [dict(INSERTION)]
    raw["scenarios"][1]["observe_js"] = "JSON.stringify({v: window.__evalHarness.read()})"
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original <body> page")
    calls, executed = [], []

    async def model(work, prompt, name, *args):
        calls.append(name)
        if name == "build":
            return raw
        if name == "review":
            return {"checked_scenario_ids": ["first", "second"], "bridge_safety": "unsafe",
                    "bridge_reason": "Insertion fabricates observations", "issues": []}
        answer = fixtures["verdict"](spec)
        answer["scenarios"][0].update(id="first", checks=[answer["scenarios"][0]["checks"][0]])
        return answer

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        executed.append([s.id for s in safe.scenarios])
        runtime = fixtures["records"]()
        runtime[0]["id"] = "first"
        return runtime

    monkeypatch.setattr("app.services.scene_harness.execute_plan", execute)
    asyncio.run(__import__("app.services.scene_harness", fromlist=["evaluate_scenes"]).evaluate_scenes(
        source=source, entry="index.html", criteria=fixtures["criteria"](spec),
        prompt=spec["input"]["task_prompt"], destination=tmp_path / "attempts",
        rubric_specification=spec, model_call=model, harness_id="mock", max_attempts=8))
    assert executed == [["first"]]
    # Two model rounds, then the host-granted rebuild after the bridge is refused for good.
    assert calls.count("build") == 3 and calls.count("review") == 3
    work = next(p for p in (tmp_path / "attempts").glob("attempt-*") if (p / "bridge-degradation.json").is_file())
    record = json.loads((work / "bridge-degradation.json").read_text())
    assert record["bridge_dependent_scenarios"] == ["second"]
    assert json.loads((work / "candidate-plan.json").read_text())["insertions"] == [INSERTION]
    assert json.loads((work / "plan.json").read_text())["insertions"] == []
    assert [row["scenario_id"] for row in json.loads((work / "blocked-adapter.json").read_text())["cases"]] == ["second"]


def test_refused_bridge_gets_one_rebuild_covering_the_withheld_cases(tmp_path, monkeypatch):
    """补丁被拒后还剩模型轮次：应当把被拦的场景重写成不依赖补丁的版本再跑。

    改动前失败：降级发生后直接执行，剩下的轮次没用，被拦的场景永远记未测。
    """
    import asyncio
    import json

    from test_scene_advisory import two_scene_spec

    spec, plan = two_scene_spec()
    raw = plan.model_dump()
    raw["insertions"] = [dict(INSERTION)]
    raw["scenarios"][1]["observe_js"] = "JSON.stringify({v: window.__evalHarness.read()})"
    clean = copy.deepcopy(raw)
    clean["insertions"] = []
    clean["scenarios"][1]["observe_js"] = "JSON.stringify({v: 1})"
    source = tmp_path / "game"
    source.mkdir()
    (source / "index.html").write_text("original <body> page")
    requests, reviews, executed = [], [], []

    async def model(work, prompt, name, *args):
        if name == "build":
            requests.append(json.loads((work / "request.json").read_text()))
            return clean if len(requests) == 3 else raw
        if name == "review":
            reviews.append(1)
            if len(reviews) < 3:
                return {"checked_scenario_ids": ["first", "second"], "bridge_safety": "unsafe",
                        "bridge_reason": "Insertion fabricates observations", "issues": []}
            return {"checked_scenario_ids": ["first", "second"], "bridge_safety": "inert",
                    "bridge_reason": "No insertions", "issues": []}
        answer = fixtures["verdict"](spec)
        checks = answer["scenarios"][0]["checks"]
        answer["scenarios"] = [{"id": "first", "checks": [checks[0]]},
                               {"id": "second", "checks": [checks[1]]}]
        return answer

    async def execute(source, entry, safe, work, record_video, *, judge_harness):
        executed.append([s.id for s in safe.scenarios])
        first = copy.deepcopy(fixtures["records"]()[0])
        first["id"] = "first"
        second = copy.deepcopy(first)
        second["id"] = "second"
        return [first, second]

    monkeypatch.setattr("app.services.scene_harness.execute_plan", execute)
    asyncio.run(__import__("app.services.scene_harness", fromlist=["evaluate_scenes"]).evaluate_scenes(
        source=source, entry="index.html", criteria=fixtures["criteria"](spec),
        prompt=spec["input"]["task_prompt"], destination=tmp_path / "attempts",
        rubric_specification=spec, model_call=model, harness_id="mock", max_attempts=8))
    # Both configured rounds lean on the bridge; the host grants one more without it.
    assert len(requests) == 3 and len(reviews) == 3
    assert executed == [["first", "second"]]
    rebuild = requests[2]   # the host-granted round, after the bridge was refused for good
    assert rebuild["previous_candidate"]["insertions"] == []
    assert "refused the shared bridge" in rebuild["repair_feedback"][-1]["error"]
    assert "second" in rebuild["repair_feedback"][-1]["error"]
    # The rebuild succeeded, so nothing ran degraded: the refusal is recorded only as the
    # reason the extra round was granted.
    refused = [p for p in (tmp_path / "attempts").glob("attempt-*") if (p / "invalid.json").is_file()]
    records = [json.loads((p / "invalid.json").read_text()) for p in refused]
    replan = [r for r in records if r.get("error") == "bridge_refused_replan"]
    assert len(replan) == 1
    assert replan[0]["bridge_degradation"]["bridge_dependent_scenarios"] == ["second"]
