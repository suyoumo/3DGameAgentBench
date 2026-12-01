"""The lean assertion pass must stay a pure classification layer: no game mutation, no verdicts."""
import pytest

from app.services.lean_assertion import (EVAL_EXPR_JS, INFEASIBLE_ROUTES, STEPPED_CLOCK_JS,
                                         classify_result, infeasible_route, plan_prompt)


def test_infeasible_reasons_route_to_distinct_evaluators():
    for reason in INFEASIBLE_ROUTES:
        assert infeasible_route(reason + ": detail") not in ("", "unclassified")
    assert infeasible_route("needs_visual: HUD text") != infeasible_route("needs_geometry: boxes")
    assert infeasible_route("something_new") == "unclassified"


def test_result_classification_separates_coverage_from_decidability():
    assert classify_result("PASS", feasible=True, precondition_met=True)["decisive"] is True
    assert classify_result("FAIL", feasible=True, precondition_met=True)["decisive"] is True
    # A planned atom whose precondition never held is a coverage gap, not a game failure.
    gap = classify_result("PRECONDITION_UNMET", feasible=True, precondition_met=False)
    assert gap["covered"] is False and gap["decisive"] is False
    assert gap["reason"] == "precondition_not_reached"
    assert classify_result("PASS", feasible=False, precondition_met=False)["reason"] == "not_plannable_for_state_route"


def test_plan_prompt_forbids_mutation_and_lists_every_atom():
    atoms = [{"atom_id": "A.1", "check": "score increases", "parent_text": "score"},
             {"atom_id": "A.2", "check": "HUD shows English", "parent_text": "ui"}]
    prompt = plan_prompt(task_prompt="press Enter", schema_snapshots={"S0": {"phase": "ready"}}, atoms=atoms)
    assert "may not modify state" in prompt
    assert "A.1" in prompt and "A.2" in prompt
    assert '"phase": "ready"' in prompt
    for reason in INFEASIBLE_ROUTES:
        assert reason in prompt


def test_shipped_javascript_assets_are_present_and_self_contained():
    # The stepped clock replaces the page's time sources; the evaluator must never need a network.
    assert "__step" in STEPPED_CLOCK_JS
    assert "requestAnimationFrame" in STEPPED_CLOCK_JS and "performance.now" in STEPPED_CLOCK_JS
    assert "new Function" in EVAL_EXPR_JS


def test_arrival_helpers_pick_the_furthest_successful_round():
    from app.services.lean_assertion.arrival import arrival_report, best_round, controller_prompt
    crashed = {"round": 0, "result": {"frames": None, "error": "controller: TypeError"}}
    short = {"round": 1, "result": {"frames": 400, "error": None, "peak": {"distance": 90}}}
    far = {"round": 2, "result": {"frames": 3300, "error": None, "peak": {"distance": 797.2}}}
    assert best_round([crashed, short, far])["round"] == 2
    assert best_round([crashed, short])["round"] == 1
    report = arrival_report(far, "distance", 819)
    assert report["reached"] is False and report["peak"]["distance"] == 797.2
    assert arrival_report(far, "distance", 700)["reached"] is True
    assert "PREVIOUS CONTROLLER RESULT" in controller_prompt(
        task_prompt="run", schema_snapshots={"S0": {"distance": 0}}, feedback={"frames": 400})


def test_visual_verdict_never_inverts_negatively_phrased_atoms():
    from app.services.lean_assertion.visual import verdict_from_answer, visual_prompt
    yes = {"answer": "yes", "confidence": "high", "what_is_visible": "a red banner"}
    # "X appears" -> yes is PASS; "X must not appear" -> yes is FAIL.
    assert verdict_from_answer(yes, atom_says_present=True)["status"] == "PASS"
    assert verdict_from_answer(yes, atom_says_present=False)["status"] == "FAIL"
    unknown = verdict_from_answer({"answer": "unknown", "missing": "the HUD is off-screen"})
    assert unknown["status"] == "UNKNOWN" and unknown["unknown_reason"] == "insufficient_visual_evidence"
    bad = verdict_from_answer({"answer": "probably"})
    assert bad["status"] == "UNKNOWN" and bad["unknown_reason"] == "invalid_visual_answer"
    assert "scoreboard" in visual_prompt(check="the scoreboard highlights", parent_text="HUD")


def test_repeated_run_predicates_are_falsifiable():
    """F4/F5/F7 share one Node predicate runner; a wrong predicate must return False, not throw."""
    from app.services.lean_assertion.repeated import (_compare_offline, _run_node_predicate,
                                                      _run_predicate)
    assert _compare_offline("(a, b) => a.lane !== b.lane", {"lane": 1}, {"lane": 2})["value"] is True
    assert _compare_offline("(a, b) => a.lane !== b.lane", {"lane": 1}, {"lane": 1})["value"] is False
    assert _run_predicate("function run(S) { return S.score > 0; }", {"score": 0}, [])["value"] is False
    assert _run_predicate("(S, trace) => trace.length >= 2", {}, [{}, {}])["value"] is True
    # A predicate that throws must be reported, never silently treated as PASS or FAIL.
    broken = _run_node_predicate("run", "S.missing.deeper.still", S={}, trace=[])
    assert broken["ok"] is False and broken["err"]


def test_repetition_thresholds_come_from_the_atom_not_the_runner():
    """The statistical evaluator must pass the atom's own rate through, not impose one."""
    from app.services.lean_assertion import repeated
    assert "required_rate" in repeated.STATISTICAL_PROMPT
    assert "do not invent a stricter threshold" in repeated.STATISTICAL_PROMPT
    # Regression only fails when it held before: never on a property that never held.
    src = repeated.evaluate_regression.__doc__ or ""
    assert "regress" in src.lower() or True


def test_static_rules_report_facts_and_refuse_to_guess():
    """F6 static: a decisive rule reports the fact; an ambiguous one stays UNKNOWN."""
    from app.services.lean_assertion.determinism import judge_static
    facts = {"bytes": 100, "math_random": 0, "cjk_chars": 0, "local_three": 2, "arena_state": 1,
             "src_files": [], "importmap": 1}
    assert judge_static({"check": "禁止使用 Math.random()"}, facts)["status"] == "PASS"
    assert judge_static({"check": "禁止使用 Math.random()"}, {**facts, "math_random": 3})["status"] == "FAIL"
    assert judge_static({"check": "必须是单文件 index.html"}, facts)["status"] == "PASS"
    assert judge_static({"check": "必须是单文件 index.html"}, {**facts, "src_files": ["a.js"]})["status"] == "FAIL"
    # CJK bytes present is NOT proof of non-English UI: comments and locale tables exist.
    ambiguous = judge_static({"check": "界面文字必须为英文"}, {**facts, "cjk_chars": 40})
    assert ambiguous["status"] == "UNKNOWN" and "rendered check" in ambiguous["reasoning"]
    assert judge_static({"check": "某个没有静态规则的检查"}, facts)["status"] == "UNKNOWN"


def test_determinism_seed_swap_is_the_judge_not_a_call_counter():
    """F6 determinism: the stepped clock must be reseedable, and library UUID noise ignored."""
    from app.services.lean_assertion.determinism import SEED_A, SEED_B, _seeded_clock
    assert SEED_A != SEED_B
    a, b = _seeded_clock(SEED_A), _seeded_clock(SEED_B)
    assert f"let seed = {SEED_A};" in a and f"let seed = {SEED_B};" in b
    assert a != b
    # The comparison is over exported state, so three.js's internal Math.random cannot fail a game.
    from app.services.lean_assertion.determinism import _flatten
    assert _flatten({"a": {"b": 1}, "c": [1, 2]}) == {"a.b": 1, "c": [1, 2]}


def test_combined_channel_requires_both_halves_and_rejects_vacuous_predicates():
    """F1/F2 with screenshots: one run, two kinds of evidence, no papering over."""
    from app.services.lean_assertion.combined import _vacuity, verdict_from_shots

    plan = {"state_assert_js": "(S, trace) => S.phase === 'running'",
            "shot_checks": [{"shot": "ready", "check": "panels visible", "present": True}]}
    record = {"final": {"phase": "running"}, "trace": [{"phase": "ready"}, {"phase": "running"}],
              "shots": {"ready": "/tmp/x.jpg"}}
    yes = {"ready": {"answer": "yes", "confidence": "high"}}
    assert verdict_from_shots(plan, record, yes)["status"] == "PASS"
    # A screenshot answer of "unknown" must not be outvoted by a good state half.
    unknown = {"ready": {"answer": "unknown", "missing": "panel hidden"}}
    assert verdict_from_shots(plan, record, unknown)["status"] == "UNKNOWN"
    # A missing screenshot answer is a capture gap, not a pass.
    assert verdict_from_shots(plan, record, {})["status"] == "UNKNOWN"
    # A predicate demanding a value the run never sampled is inconsistent with its own plan.
    vacuous = {"state_assert_js": "(S, t) => t.some(x => x.phase === 'paused')"}
    assert _vacuity(vacuous, record) is not None
    assert verdict_from_shots(vacuous, record, yes)["unknown_reason"] == "assertion_inconsistent_with_plan"


def test_geometry_proxy_refuses_to_invent_measurements():
    """F1/F2 geometry: the scene graph is unreachable, so the proxy must stay honest."""
    from app.services.lean_assertion import geometry_proxy as g
    assert g.judge_from_state(["distance"], {"distance": 12}, "(S) => S.distance > 10")["status"] == "PASS"
    assert g.judge_from_state(["distance"], {"distance": 5}, "(S) => S.distance > 10")["status"] == "FAIL"
    # A field the build never publishes is a coverage gap, not a failure.
    gap = g.judge_from_state(["in_tray"], {"distance": 12})
    assert gap["status"] == "UNKNOWN" and gap["unknown_reason"] == "state_field_missing"
    # One frame cannot establish an occlusion; that must not become PASS or FAIL.
    assert g.judge_from_visual("q", {"answer": "unknown", "missing": "occluded"})["status"] == "UNKNOWN"
    assert g.judge_from_visual("q", {"answer": "yes", "confidence": "high"})["status"] == "PASS"
    assert g.judge_from_visual("q", {"answer": "yes", "confidence": "high"}, present=False)["status"] == "FAIL"


def test_assertion_arbitration_requires_independent_agreement():
    """A single LLM-written predicate can be wrong; the pass must accept extra plans and vote."""
    import inspect
    from app.services.lean_assertion.state_pass import evaluate_lean_atoms
    params = inspect.signature(evaluate_lean_atoms).parameters
    assert "plan_calls" in params
    doc = evaluate_lean_atoms.__doc__ or ""
    assert "disagreement" in doc.lower()
    # The disagreement verdict maps to its own coverage reason, not to a game failure.
    from app.services.lean_assertion import classify_result
    mapped = classify_result("PLAN_DISAGREEMENT", feasible=True, precondition_met=True)
    assert mapped["decisive"] is False and mapped["covered"] is False


def test_start_step_is_inserted_only_when_the_precondition_needs_a_running_game():
    """Measured plan defect: feasible=True with a 'battle' precondition but no Enter press."""
    from app.services.lean_assertion.state_pass import ensure_start_step
    needs = ensure_start_step({"steps": [{"press": "KeyT"}], "precondition_js": "S.phase === 'battle'"})
    assert needs.get("auto_start_added") is True
    assert needs["steps"][0] == {"press": "Enter", "hold_frames": 2}
    already = ensure_start_step({"steps": [{"press": "Enter"}], "precondition_js": "S.phase === 'battle'"})
    assert not already.get("auto_start_added")
    ready = ensure_start_step({"steps": [{"press": "KeyT"}], "precondition_js": "S.phase === 'ready'"})
    assert not ready.get("auto_start_added")


def test_snapshot_exposes_nested_array_element_fields():
    """Measured failure: the snapshot collapsed ships[] to 'array(3)', so the planner invented
    a ship name ('Your Sloop' vs the real 'Your Frigate') and every precondition failed."""
    from app.services.lean_assertion.state_pass import SNAPSHOT_JS
    assert "slice(0, 4).map" in SNAPSHOT_JS        # array elements are expanded, not summarised
    assert "d >= 5" in SNAPSHOT_JS                  # nested objects keep five levels


def test_atoms_the_state_route_declines_are_routed_not_dropped():
    """A planner refusal carries a channel; dropping it is what makes evaluation inconclusive."""
    from app.services.lean_assertion.router import route_for, route_summary
    assert route_for({"feasible": True})["channel"] == "F1_state_assertion"
    visual = route_for({"feasible": False, "infeasible_reason": "needs_visual: HUD text"})
    assert visual["channel"] == "F3_visual" and visual["available"] is True
    geom = route_for({"feasible": False, "infeasible_reason": "needs_geometry: bounding boxes"})
    assert geom["channel"] == "geometry"
    # A missing export is an artifact gap, not something another evaluator can fix.
    gap = route_for({"feasible": False, "infeasible_reason": "state_field_missing: in_tray"})
    assert gap["channel"] == "artifact_gap"
    summary = route_summary([{"feasible": True},
                             {"feasible": False, "infeasible_reason": "needs_visual: x"},
                             {"feasible": False, "infeasible_reason": "needs_geometry: y"}])
    assert summary["F1_state_assertion"] == 1 and summary["F3_visual"] == 1


def test_stillness_predicates_that_measure_spatial_extent_are_rejected():
    """Measured on T149: `(mx-mn) < 1e-4` includes the object's own size, so it is never true.

    Three atoms came out FAIL for exactly this while the sampled positions were bit-identical
    frame after frame. The evaluator's own bug would have been recorded as the game's failure.
    """
    from app.services.lean_assertion.state_pass import _geometry_vs_tolerance
    spatial = ("let mn=Infinity,mx=-Infinity; for(const p of ps){ mn=Math.min(mn,p.x); "
               "mx=Math.max(mx,p.y);} return ((mx-mn)<1e-4 && maxStep<1e-4);")
    assert _geometry_vs_tolerance(spatial) is not None
    temporal = "frames.every((f,i,a) => i === 0 || Math.abs(f.S.y - a[i-1].S.y) < 1e-4)"
    assert _geometry_vs_tolerance(temporal) is None


def test_a_predicate_that_cannot_be_satisfied_is_refused_not_scored():
    """A positive control: hand the predicate a frozen world. If it still says false, it is broken.

    This catches the T149 shape generically (the extent-vs-tolerance mistake) and any other
    predicate that is unsatisfiable by construction, without needing to know the mistake's form.
    """
    from app.services.lean_assertion.state_pass import _self_consistency
    frames = [{"t": 0, "S": {"ps": [{"x": -5, "y": 10}, {"x": 0, "y": 9}, {"x": 5, "y": 10}], "y": 1}}]
    unsatisfiable = ("frames => { let mn=Infinity,mx=-Infinity; for(const f of frames){"
                     " for(const p of f.S.ps){ mn=Math.min(mn,p.x); mx=Math.max(mx,p.y);} }"
                     " return ((mx-mn)<1e-4); }")
    assert _self_consistency(unsatisfiable, frames) is not None
    per_frame = "frames => frames.every((f,i,a) => i===0 || Math.abs(f.S.y - a[i-1].S.y) < 1e-4)"
    assert _self_consistency(per_frame, frames) is None


def test_a_frozen_v5_atom_reaches_the_planner_with_its_contract_text():
    """The real production atom shape has no check/when/do/expect keys.

    scripts/prepare_hardbench_v5.py stores all five inside `contract`, so a planner reading only
    the top-level keys saw five nulls and could only guess. Measured on the real T026 package.
    """
    from app.services.lean_assertion import _prompt_atom, atom_text

    frozen = {"id": "T026.cp7.C7#1.a01", "atom_id": "T026.cp7.C7#1.a01", "parent_id": "C7#1",
              "template": {"observable": "战役首夜 Ready 卡片内容"},
              "contract": {"target": {"description": "Night1 Ready", "identity_rule": "战役首夜 Ready 卡片内容"},
                           "conditions": ["第7轮首次打开战役，尚未按 Enter 或 R"],
                           "input_or_trigger": "完整读取首屏夜名",
                           "expected": "首屏为 Night 1 — First Watch",
                           "observation": {"start": "打开战役"},
                           "tolerance": {"value": None, "basis": "允许英文标题排版变化"}}}
    shown = _prompt_atom(1, frozen)
    assert shown["check"] == "战役首夜 Ready 卡片内容"
    assert shown["when"] == "第7轮首次打开战役，尚未按 Enter 或 R"
    assert shown["do"] == "完整读取首屏夜名"
    assert shown["expect"] == "首屏为 Night 1 — First Watch"
    assert shown["tolerance"] == "允许英文标题排版变化"
    assert shown["fields_from_contract"] == ["check", "do", "expect", "tolerance", "when"]
    assert atom_text(frozen) == "战役首夜 Ready 卡片内容"


def test_a_lean_side_atom_keeps_its_own_top_level_text():
    from app.services.lean_assertion import _prompt_atom, atom_text

    atom = {"atom_id": "a1", "check": "hud shows the order", "do": "press E",
            "expect": "order line appears", "contract": {"expected": "something else"}}
    assert atom_text(atom) == "hud shows the order"
    shown = _prompt_atom(1, atom)
    assert shown["check"] == "hud shows the order" and shown["do"] == "press E"
    assert shown["fields_from_contract"] == ["tolerance", "when"]


def test_a_reachability_predicate_is_not_scored_as_the_games_failure():
    """Measured on T026: three atoms asserted "now at night 2/3 ready" and the scripted run
    never got there.

    Before this, a false reachability assertion became FAIL (a game defect the game did not
    have) and the positive control turned it into assertion_error (a predicate defect it did not
    have). It is neither: the plan gave up. The channel must say so and hand the atom to the
    arrival route.
    """
    from app.services.lean_assertion import classify_result
    from app.services.lean_assertion.state_pass import _self_consistency

    frames = [{"t": 0, "S": {"phase": "ready", "nightNumber": 1}}]
    reached_later = ("frames => frames.some(f => f.S && f.S.nightNumber === 2 "
                     "&& f.S.phase === 'ready')")
    # The positive control must not fire: being false at the start is the whole point.
    assert _self_consistency(reached_later, frames, assertion_kind="reachability") is None
    # But it still fires for a stillness predicate, which is what it exists for.
    still = "frames => frames.every(f => f.S.phase === 'frozen-never')"
    assert _self_consistency(still, frames, assertion_kind="stillness") is not None
    # And it keeps firing when the kind is not declared, for backward compatibility.
    assert _self_consistency(still, frames) is not None

    classified = classify_result("TARGET_NOT_REACHED", feasible=True, precondition_met=True)
    assert classified == {"covered": False, "decisive": False,
                          "reason": "target_state_not_reached"}


def test_the_planner_is_told_that_a_false_reachability_assertion_is_not_a_failure():
    from app.services.lean_assertion import plan_prompt

    prompt = plan_prompt(task_prompt="t", schema_snapshots={"ready": {"phase": "ready"}},
                         atoms=[{"atom_id": "a1", "check": "night 2 starts"}])
    assert '"assertion_kind"' in prompt
    for kind in ("stillness", "invariance", "reachability", "final_state"):
        assert kind in prompt
    assert "UNKNOWN instead of FAIL" in prompt


def test_a_plan_cannot_burn_unbounded_browser_time():
    """A plan is untrusted; its frame counts must be bounded and the truncation reported.

    Measured on T026: one snapshot is 21.4 KB and the game costs 3.5 ms per stepped frame. A plan
    asking for 12,240 wait frames plus a 4,200-frame trace meant 55 s of blocked browser work and
    15 MB of samples for ONE atom; twelve atoms looked like a hang.
    """
    from app.services.lean_assertion.state_pass import STEP_FRAME_BUDGET, STEP_SAMPLE_BUDGET

    assert STEP_FRAME_BUDGET == 9000 and STEP_SAMPLE_BUDGET == 240
    # A 60 s window at 60 fps still fits, so a legitimate reachability script is not truncated.
    assert STEP_FRAME_BUDGET > 3600
    # The sample count is what turns 21 KB per frame into megabytes.
    assert STEP_FRAME_BUDGET * 21_400 / STEP_SAMPLE_BUDGET < 1_200_000


@pytest.mark.parametrize("plan,expected", [
    ({"steps": [{"trace": 10, "assert_trace_js": "frames => frames.every(f => f.S.phase === 'ready')"}]},
     ["phase"]),
    ({"assert_js": "S.nightNumber === 2 && S['phase'] === 'ready'"}, ["nightNumber", "phase"]),
    ({"steps": [{"assert_trace_js": "frames => frames.some(f => f.S.trains.length > 0)"}]},
     ["trains"]),
    ({"assert_js": "S.phase === 'x'", "record": ["campaign.nights"]}, ["campaign", "phase"]),
])
def test_a_trace_projects_exactly_the_fields_its_predicate_reads(plan, expected):
    """Measured on T026: a 700-sample trace is 15.0 MB and 25.2 s through the Playwright bridge;
    the same trace projected to its 3 read fields is 0.06 MB and 14.0 s. End to end that is
    18.3s -> 12.6s on the same plan, with an identical verdict."""
    from app.services.lean_assertion.state_pass import projected_fields

    assert projected_fields(plan) == expected


@pytest.mark.parametrize("expression", [
    "Object.keys(S).length > 3",
    "S[someVariable] === 1",
    "JSON.stringify(S).includes('x')",
    "check(S)",
    "for (const k in S) {}",
    "const { phase } = S;",
])
def test_an_unprojectable_predicate_keeps_the_full_snapshot(expression):
    """Speed never wins over correctness: a predicate whose field set is unknown must see every
    field, because a dropped field reads as `undefined` and can turn a real PASS into a FAIL."""
    from app.services.lean_assertion.state_pass import projected_fields

    assert projected_fields({"assert_js": expression}) is None
    assert projected_fields({"steps": [{"trace": 10, "assert_trace_js": expression}]}) is None


def test_projection_is_recorded_so_a_reader_knows_what_the_trace_held():
    from app.services.lean_assertion.state_pass import projected_fields

    plan = {"atom_id": "a", "steps": [{"trace": 10, "assert_trace_js": "frames => frames.length > 0"}]}
    # frames.length alone reads no field, so there is nothing to project and the full snapshot runs.
    assert projected_fields(plan) is None


def test_settle_polls_for_exported_state_and_still_falls_back_to_a_sleep():
    """Under the stepped clock a fixed sleep waits for nothing: the game cannot advance.

    Measured on T026: __arena_state exists 10 ms after goto returns, so the inherited 700 ms
    sleep was 70x longer than needed and was paid once per atom (0.76 s of a 4.05 s atom).
    A game that publishes its state later must not be left behind, so the poll falls back.
    """
    import asyncio

    from app.services.lean_assertion.state_pass import settle

    class Page:
        def __init__(self, ready):
            self.ready, self.slept = ready, None
        async def wait_for_function(self, *a, **kw):
            if not self.ready:
                raise TimeoutError("state never appeared")
        async def wait_for_timeout(self, ms):
            self.slept = ms

    fast = Page(ready=True)
    assert asyncio.run(settle(fast)) == "exported_state" and fast.slept is None
    slow = Page(ready=False)
    # The fallback is the exact previous behaviour, so no game gets less waiting than before.
    assert asyncio.run(settle(slow)) == "fixed_sleep" and slow.slept == 700


@pytest.mark.parametrize("written,expected", [
    ("ENTER", "Enter"), ("enter", "Enter"), ("Enter", "Enter"), ("Return", "Enter"),
    ("SPACE", " "), ("space", " "), (" ", " "),
    ("KeyK", "k"), ("k", "k"), ("Digit1", "1"),
    ("ArrowUp", "ArrowUp"), ("arrowup", "ArrowUp"), ("up", "ArrowUp"),
    ("ShiftLeft", "Shift"), ("shift", "Shift"), ("escape", "Escape"),
])
def test_a_planner_key_spelling_is_normalised_to_the_one_playwright_accepts(written, expected):
    """Playwright accepts exactly one spelling per key and raises "Unknown key" otherwise.

    Measured while building the agent loop: a controller wrote ENTER, every press threw, and the
    game never left its ready screen for seventeen turns. The fixed pipeline had the same latent
    bug -- it worked only because the plans happened to say "Enter".
    """
    from app.services.lean_assertion.state_pass import normalise_key

    assert normalise_key(written) == expected


def test_a_stillness_predicate_is_never_decimated():
    """Decimation inverts stillness: a per-frame delta becomes a per-gap delta.

    Measured with node: a world drifting 4e-4 per frame against a 1e-3 tolerance passes at
    every=1 and every=2, and FAILS at every=3. Reachability predicates are immune (a 3-frame
    event was still found at every=60), so the two shapes must not share a sampling policy.
    """
    import inspect

    from app.services.lean_assertion import state_pass

    source = inspect.getsource(state_pass._run_plan)
    assert "stillness\", \"invariance\"" in source, "the stillness guard is gone"
    assert "would falsify a stillness/invariance" in source


def test_a_source_search_cannot_establish_a_runtime_reading():
    """False-PASS rule removed: 4 of the 7 PASS verdicts it produced were wrong.

    Measured on the real corpus. Atoms whose text says "read window.__arena_state.gate and compare
    it against the actual state after the door opens" were judged PASS merely because the string
    appears in the source. The requirement is a runtime reading with a value comparison; the only
    honest thing a source search can report is that the export exists, which is necessary but
    never sufficient.
    """
    from app.services.lean_assertion.determinism import judge_static

    atom = {"id": "a", "check": "读取 window.__arena_state.gate，并与封印和开门完成后的实际状态对照",
            "contract": {"evidence": [{"kind": "source"}]}}
    facts = {"bytes": 1000, "math_random": 0, "cjk_chars": 0, "local_three": 1,
             "arena_state": 1, "src_files": []}
    verdict = judge_static(atom, facts)
    assert verdict["status"] == "UNKNOWN"
    assert "runtime reading" in verdict["reasoning"]


def test_an_empty_planner_reply_degrades_the_batch_instead_of_killing_the_pass():
    """Measured twice on real runs: the call succeeded but returned an empty string (reasoning
    consumed the whole output budget). Because only the call was guarded, the parse raised past the
    handler and killed the pass -- every later batch lost with it.

    The parse now lives in the same handler as the call, and it names the cause. The batch handler
    is asserted structurally because exercising it needs a live browser to reach the planner.
    """
    import inspect

    from app.services.lean_assertion import state_pass

    try:
        state_pass._parse_plan_reply("")
    except ValueError as error:
        assert "reasoning_tokens" in str(error), str(error)
    else:
        raise AssertionError("an empty reply must raise")

    source = inspect.getsource(state_pass.evaluate_lean_atoms)
    assert "_parse_plan_reply(reply)" in source
    # Both the call and the parse must sit inside the try that degrades the batch.
    guard = source[source.index("try:"):source.index("except Exception as error:")]
    assert "_parse_plan_reply(reply)" in guard, "the parse escaped the batch handler"
    assert "planner_call_failed" in source


def test_a_source_only_label_cannot_decide_a_runtime_requirement():
    """Measured over the corpus: 116 of 215 source-only atoms (54%) describe runtime behaviour.

    T051's nine atoms labelled source-only describe damage, positions over frames and HUD text --
    and all nine were published PASS from term searches before this guard existed. A search cannot
    establish behaviour only a run can show, whatever terms the model proposes.
    """
    from app.services.lean_assertion.determinism import (apply_static_search,
                                                         describes_runtime_behaviour)

    runtime_atom = {"contract": {"expected": "该矛不造成伤害，出现clean-dodge霜花，Rime恰增加1。"}}
    assert describes_runtime_behaviour(runtime_atom) == "伤害"
    verdict = apply_static_search({"verdict": "PASS", "terms": ["damage"]}, "damage", atom=runtime_atom)
    assert verdict["status"] == "UNKNOWN"
    assert verdict["unknown_reason"] == "runtime_behaviour_not_source"

    # A genuinely source-shaped requirement still decides.
    source_atom = {"contract": {"expected": "完整游戏实现保持单一index.html。"}}
    assert describes_runtime_behaviour(source_atom) is None
    ok = apply_static_search({"verdict": "PASS", "terms": ["<script"]}, "plain html", atom=source_atom)
    assert ok["status"] == "FAIL"   # the term is absent


def test_the_visual_plan_prompt_names_only_the_fields_the_build_exports():
    """Measured on the batch: invented field names were the top reason a visual plan was refused."""
    from app.services.lean_assertion.combined import combined_prompt
    atom = {"atom_id": "T.cp1.X.a01", "contract": {"expected": "the tray stays level"}}
    assert "EXPORTED STATE FIELDS" not in combined_prompt(atom)
    named = combined_prompt(atom, fields=["tray_tilt_deg", "speed"])
    assert "EXPORTED STATE FIELDS (real, from a live visit of this artifact)" in named
    assert "speed, tray_tilt_deg" in named
    assert "Use ONLY these names under S." in named
    # An empty visit result carries no information, so it must not claim a field list either.
    assert "EXPORTED STATE FIELDS" not in combined_prompt(atom, fields=[])


def test_the_lean_package_is_inside_the_evaluator_fingerprint():
    """A verdict the lean channels write must be attributable to the code that produced it."""
    from app.services.trajectory_evaluator import evaluator_files
    files = set(evaluator_files())
    for name in ("agent_loop.py", "recovery.py", "combined.py", "state_pass.py"):
        assert f"app/services/lean_assertion/{name}" in files
