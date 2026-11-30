"""merge_evidence: per-parent scene evidence read downstream as one round-level record."""
import asyncio
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import runpy

import pytest

from app.services.evidence_contract import CONTRACT_VERSION, PROTOCOL_VERSION, canonical_hash, evaluator_fingerprint
from app.services.judge_repeat_metrics import summarize_atoms, summarize_repeats
from app.services.rubric_design.direct_authoring import author_atomic_rubrics
from app.services.rubric_design.direct_calibration import select_parents
from app.services.rubric_specification import specification_hash
from app.services.scene_parent_merge import merge_evidence

HARNESS = "codex+gpt-6.1-terra@xhigh"
PROGRESS = "codex+gpt-6.1-terra"
POLICY = {"schema": "hardbench-evaluation-policy/v1", "name": "default",
          "settings": {"advisory_model_rounds": 3, "withhold_scope": "atom", "freeze_clock": "preparation",
                       "shared_trigger_scope": False, "evidence_unit": "parent"}}
SOURCE = {"index.html": "a" * 64, "vendor/three.min.js": "b" * 64}
CODE = {"app/services/scene_harness.py": "c" * 64, "app/services/scene_parent_merge.py": "d" * 64}
# The keys evaluate_scenes returned for the accepted T149 round (result.json of attempt-3, 2026-11-25),
# minus evaluation_record, which the decorator adds afterwards.
ROUND_KEYS = {
    "directory", "attempt", "progress_harness", "judge_harness", "judge_prompt_hash",
    "rubric_specification_sha256", "evaluation_policy", "plan_sha256", "independent_judgments",
    "judgment_attempts", "repeatability_verified", "repeat_summary", "repeat_slots",
    "base_judge_prompt_sha256", "score_use", "formal_ranking", "judgment_archive_sha256",
    "evidence_contract_version", "protocol_version", "judge_model", "judge_transport", "reasoning_effort",
    "spec_sha256", "source_fingerprint_sha256", "runtime_sha256", "evaluator_code_sha256",
    "evaluator_code_hashes", "reviewed_at", "execution_status", "admission_status", "evaluation_mode_counts"}
# Every judged case of that round: parent, scenario, atom suffix, the two independent verdicts.
# Both slots were accepted on their second attempt (first attempts invalid), as in the real run.
T149_CASES = """
C5#R01 unloaded_rope_and_wind a02 PP
C5#R05 midpoint_load_and_break a01 PU
C5#R05 midpoint_load_and_break a02 UU
C5#R05 midpoint_load_and_break a03 PP
C5#R06 unloaded_rope_and_wind a01 PP
C5#R07 unloaded_rope_and_wind a01 FF
C5#R07 unloaded_rope_and_wind a02 UU
C5#R08 player_bridge2_sway_and_hud a01 PP
C5#R08 player_bridge2_sway_and_hud a02 UU
C5#R10 camera_sway_fall a01 UU
C5#R10 camera_sway_fall a02 UU
C5#N02 player_on_breaking_bridge a01 UU
C5#N02 player_on_breaking_bridge a02 UU
C5#R12 aggressive_run a01 UU
C5#R12 aggressive_run a02 UU
C5#R12 aggressive_run a03 UU
C5#R12 aggressive_run a04 UU
H01 unloaded_rope_and_wind a03 FF
H02 unloaded_rope_and_wind a01 PP
H03 push_crate_twice a01 PP
H04 straight_run a01 PP
H04 straight_run a02 UU
H05 crate_spawn_and_history a01 FF
H05 crate_spawn_and_history a02 UU
H06 rope_mesh_dimensions a01 FF
H06 rope_mesh_dimensions a02 FF
H07 midpoint_load_and_break a01 PP
H07 midpoint_load_and_break a02 PP
H07 midpoint_load_and_break a03 PU
H08 player_bridge2_sway_and_hud a01 UU
H10 midpoint_load_and_break a02 FF
H10 player_bridge2_sway_and_hud a01 PP
H11 tension_color_source a01 UF
H11 tension_color_source a02 UF
H11 tension_color_source a03 UF
"""
T149_PARENTS = ["C5#R01", "C5#R05", "C5#R06", "C5#R07", "C5#R08", "C5#R10", "C5#N02", "C5#R11", "C5#R12",
                "H01", "H02", "H03", "H04", "H05", "H06", "H07", "H08", "H09", "H10", "H11"]
# repeat_summary of that round without its cases, as saved.
T149_SUMMARY = {
    "atom_count": 35, "expected_judgments": 70, "successful_judgments": 70, "missing_judgments": 0,
    "missing_judgment_rate": 0.0, "fully_judged_atoms": 35, "stable_atom_count": 30,
    "stability": 0.8571428571428571, "final_stability": 0.8571428571428571, "all_state_agreement": False,
    "all_planned_stable_rate": 0.8571428571428571, "definitive_repeat_atoms": 16, "definitive_stability": 1.0,
    "first_attempt_recorded_judgments": 70, "first_attempt_valid_judgments": 0, "first_attempt_validity_rate": 0.0,
    "first_attempt_fully_judged_atoms": 0, "first_attempt_stable_atoms": 0, "first_attempt_stability": None,
    "first_attempt_pair_completion_rate": 0.0, "repair_assisted_repeats": 70, "repair_assisted_atoms": 35,
    "unit": "atom_case", "independent_judgments": 2}
T149_RUN = Path("/private/tmp/hb5/arena/sandbox/a03b9362-1f5f-40d3-b880-5e76192f8d56")
T149_SPEC = Path("/private/tmp/hb5/out/T149/hb5-T149-05cce139aff1103d6774/hb5-T149-05cce139aff1103d6774.specifications"
                 "/cp5/attempt-001/detailed_rubrics.json")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def t149_cases():
    verdicts = {"P": "PASS", "F": "FAIL", "U": "UNKNOWN"}
    cases = []
    for line in T149_CASES.strip().splitlines():
        criterion_id, scenario_id, atom, pair = line.split()
        rows = [{"verdict": verdicts[v], "judgment_completed": True, "accepted_attempt": 2,
                 "first_attempt": {"valid": False}} for v in pair]
        cases.append({"criterion_id": criterion_id, "scenario_id": scenario_id,
                      "atom_id": f"T149.cp5.{criterion_id}.{atom}", "case_id": "default",
                      **summarize_repeats(rows, expected_repeats=2)})
    return cases


def stub_specification(parent_ids):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": cid} for cid in parent_ids]}}


def round_summary(cases, independent=2):
    """fusion_repeat_judgments' repeat_summary of one round, or summarize_atoms([]) for an empty plan."""
    return {**summarize_atoms(cases), "unit": "atom_case", "independent_judgments": independent,
            "cases": cases} if cases else summarize_atoms([])


def part_evidence(criterion_id, cases, *, view_sha=None, number=2, **changes):
    """What evaluate_scenes returns for a one-parent view, in _judge_scene_attempt's shape."""
    judged = bool(cases)
    slots = [{"repeat_index": index, "accepted_attempt": 2, "first_valid": False,
              "attempts": [f"judgment-attempts/{2 * index - 1:03d}", f"judgment-attempts/{2 * index:03d}"],
              "archive": f"judgment-attempts/{2 * index:03d}",
              "judge_identity": {"judge_model": "gpt-6.1-terra", "judge_harness": HARNESS},
              "prompt_sha256": sha(f"{criterion_id} prompt {index}"),
              "artifact_sha256": {"host-request.json": sha(f"{criterion_id} {index}")}}
             for index in (1, 2)] if judged else []
    summary = round_summary(deepcopy(cases))
    view_sha = view_sha or sha(f"view {criterion_id}")
    evidence = {
        "directory": f"attempt-{number}-0123abcd", "attempt": number, "progress_harness": PROGRESS,
        "judge_harness": HARNESS,
        "judge_prompt_hash": hashlib.sha1(json.dumps([s["prompt_sha256"] for s in slots]).encode()).hexdigest()[:12],
        "rubric_specification_sha256": view_sha, "evaluation_policy": deepcopy(POLICY),
        "plan_sha256": sha(f"{criterion_id} plan"), "independent_judgments": 2 if judged else 0,
        "judgment_attempts": 4 if judged else 0,
        "repeatability_verified": bool(summary["all_state_agreement"]), "repeat_summary": summary,
        "repeat_slots": slots, "base_judge_prompt_sha256": sha("atomic judge prompt"),
        "score_use": "diagnostic", "formal_ranking": False,
        "judgment_archive_sha256": {f"judgment-attempts/00{n}/host-request.json": sha(f"{criterion_id} {n}")
                                    for n in range(1, 5)} if judged else {},
        "evidence_contract_version": CONTRACT_VERSION, "protocol_version": PROTOCOL_VERSION,
        "judge_model": "gpt-6.1-terra" if judged else "unspecified",
        "judge_transport": "codex-cli" if judged else None,
        "reasoning_effort": "xhigh" if judged else "unspecified",
        "spec_sha256": view_sha, "source_fingerprint_sha256": canonical_hash(SOURCE),
        "runtime_sha256": sha(f"{criterion_id} runtime"),
        "evaluator_code_sha256": canonical_hash(CODE), "evaluator_code_hashes": deepcopy(CODE),
        "reviewed_at": f"2026-11-25T14:{len(criterion_id):02d}:00.000000+00:00",
        "execution_status": "completed", "admission_status": "accepted",
        "evaluation_mode_counts": {"scene": len(cases)} if judged else {},
        "evaluation_record": {"schema": "evaluation-record/v1", "report": "evaluation-record.json"},
    }
    return {**evidence, **changes}


def part(number, criterion_id, status="completed", evidence=None, error=None, reused=False):
    row = {"criterion_id": criterion_id, "directory": f"parents/{number:03d}", "status": status,
           "error": error, "evidence": evidence}
    if status == "completed":
        row["reused"] = reused
    return row


def split_t149(cases):
    """Per-parent parts of the T149 round; parents with no judged case had no atomic case."""
    parts = []
    for number, criterion_id in enumerate(T149_PARENTS, 1):
        own = [case for case in cases if case["criterion_id"] == criterion_id]
        parts.append(part(number, criterion_id, evidence=part_evidence(criterion_id, own)) if own
                     else part(number, criterion_id, "no_cases"))
    return parts


def merge(specification, parts, **changes):
    return merge_evidence(specification, parts, **{"source_hashes": SOURCE, "harness_id": HARNESS,
                                                   "progress_harness": None, "evaluation_policy": POLICY, **changes})


@pytest.fixture(scope="module")
def authored(tmp_path_factory):
    fixtures = runpy.run_path(str(Path(__file__).with_name("test_direct_rubric_authoring.py")))
    folder = tmp_path_factory.mktemp("authoring") / "authored"
    asyncio.run(author_atomic_rubrics(fixtures["request"](), folder, task_id="T001",
                                      model_call=fixtures["worker"](), max_attempts=1))
    return json.loads((folder / "detailed_rubrics.json").read_text())


def test_t149_table_reproduces_the_saved_round_summary():
    cases = t149_cases()
    assert {key: value for key, value in round_summary(cases).items() if key != "cases"} == T149_SUMMARY


def test_splitting_a_round_by_parent_and_merging_reproduces_its_repeat_metrics():
    cases = t149_cases()
    parts = split_t149(cases)
    merged = merge(stub_specification(T149_PARENTS), parts)
    assert merged["repeat_summary"] == round_summary(cases)
    assert merged["repeat_summary"]["cases"] == cases                      # same order as the round
    assert merged["repeatability_verified"] is False
    assert merged["independent_judgments"] == 2
    judged = [p for p in parts if p["status"] == "completed"]
    assert merged["judgment_attempts"] == sum(p["evidence"]["judgment_attempts"] for p in judged) == 4 * 18
    # The judge prompt hash is the round formula over the parents' slots, in parent order.
    slots = [slot for p in judged for slot in p["evidence"]["repeat_slots"]]
    assert [{k: v for k, v in s.items() if k not in {"criterion_id", "directory"}} for s in merged["repeat_slots"]] == slots
    assert merged["judge_prompt_hash"] == hashlib.sha1(
        json.dumps([s["prompt_sha256"] for s in slots]).encode()).hexdigest()[:12]
    assert [s["directory"] for s in merged["repeat_slots"][:2]] == ["parents/001/attempt-2-0123abcd"] * 2
    assert merged["evaluation_mode_counts"] == {"scene": 35}
    # Two parents only had unresolved requirements; a round with them is never completed.
    assert (merged["execution_status"], merged["admission_status"]) == ("partial", "diagnostic")


def test_merged_repeatability_follows_the_merged_cases():
    cases = [case for case in t149_cases() if case["all_state_agreement"]]
    ids = list(dict.fromkeys(case["criterion_id"] for case in cases))
    parts = [part(n, cid, evidence=part_evidence(cid, [c for c in cases if c["criterion_id"] == cid]))
             for n, cid in enumerate(ids, 1)]
    merged = merge(stub_specification(ids), parts)
    assert merged["repeat_summary"] == round_summary(cases)
    assert merged["repeatability_verified"] is True
    assert (merged["execution_status"], merged["admission_status"]) == ("completed", "accepted")


@pytest.mark.skipif(not (T149_SPEC.is_file() and T149_RUN.is_dir()), reason="T149 run is not on this machine")
def test_real_t149_round_split_and_merged_field_for_field():
    result = json.loads(next(T149_RUN.glob("judge_*/scene-attempts/attempt-3-*/result.json")).read_text())
    specification = json.loads(T149_SPEC.read_text())
    assert specification_hash(specification) == result["rubric_specification_sha256"]
    assert [r["criterion_id"] for r in specification["detailed_rubrics"]["rubrics"]] == T149_PARENTS
    assert result["repeat_summary"]["cases"] == t149_cases()
    merged = merge(specification, split_t149(result["repeat_summary"]["cases"]))
    assert merged["repeat_summary"] == result["repeat_summary"]
    assert merged["repeatability_verified"] is result["repeatability_verified"]
    assert merged["independent_judgments"] == result["independent_judgments"]
    assert merged["spec_sha256"] == merged["rubric_specification_sha256"] == result["spec_sha256"]
    # result.json omits the three keys evaluate_scenes adds only to its return value.
    assert (set(result) - {"results", "source_sha256", "game_sha256", "evaluation_record"}
            | {"directory", "progress_harness", "judge_prompt_hash"}) == ROUND_KEYS


def test_top_level_specification_hash_is_the_full_specification_not_a_view(authored):
    ids = [row["criterion_id"] for row in authored["detailed_rubrics"]["rubrics"]]
    views = {cid: specification_hash(select_parents(authored, [cid])) for cid in ids}
    parts = [part(n, cid, evidence=part_evidence(cid, [], view_sha=views[cid])) for n, cid in enumerate(ids, 1)]
    merged = merge(authored, parts)
    full = specification_hash(authored)
    assert merged["spec_sha256"] == merged["rubric_specification_sha256"] == full
    assert full not in views.values()
    assert [entry["spec_sha256"] for entry in merged["parents"]] == [views[cid] for cid in ids]


def test_failed_and_skipped_parents_are_listed_and_contribute_nothing():
    cases = t149_cases()
    ids = ["C5#R01", "C5#R05", "C5#R06", "C5#R07"]
    own = {cid: [c for c in cases if c["criterion_id"] == cid] for cid in ids}
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", own["C5#R01"]), reused=True),
             part(2, "C5#R05", "failed", error="worker exited 1 without a readable outcome"),
             part(3, "C5#R06", "skipped", error="not started: the 9900s wall budget of this evaluation was exhausted"),
             part(4, "C5#R07", evidence=part_evidence("C5#R07", own["C5#R07"], number=1))]
    merged = merge(stub_specification(ids), parts)
    assert (merged["execution_status"], merged["admission_status"]) == ("partial", "diagnostic")
    entries = {entry["criterion_id"]: entry for entry in merged["parents"]}
    assert [entry["criterion_id"] for entry in merged["parents"]] == ids
    assert entries["C5#R05"] == {"criterion_id": "C5#R05", "directory": "parents/002", "status": "failed",
                                 "error": "worker exited 1 without a readable outcome", "reused": False,
                                 "attempt_directory": None}
    assert entries["C5#R06"]["status"] == "skipped" and entries["C5#R06"]["error"].startswith("not started")
    assert entries["C5#R01"]["reused"] is True and entries["C5#R01"]["attempt_directory"] == "parents/001/attempt-2-0123abcd"
    assert entries["C5#R07"]["attempt"] == 1 and entries["C5#R07"]["plan_sha256"] == sha("C5#R07 plan")
    assert {s["criterion_id"] for s in merged["repeat_slots"]} == {"C5#R01", "C5#R07"}
    assert {c["criterion_id"] for c in merged["repeat_summary"]["cases"]} == {"C5#R01", "C5#R07"}
    assert {key.split("/attempt-")[0] for key in merged["judgment_archive_sha256"]} == {"parents/001", "parents/004"}
    assert merged["plan_sha256"] == canonical_hash({"C5#R01": sha("C5#R01 plan"), "C5#R07": sha("C5#R07 plan")})
    assert merged["runtime_sha256"] == canonical_hash({"C5#R01": sha("C5#R01 runtime"), "C5#R07": sha("C5#R07 runtime")})
    assert merged["base_judge_prompt_sha256"] == canonical_hash({cid: sha("atomic judge prompt") for cid in ("C5#R01", "C5#R07")})
    assert merged["judgment_attempts"] == 8 and merged["independent_judgments"] == 2
    assert merged["reviewed_at"] == "2026-11-25T14:06:00.000000+00:00"


def test_a_completed_parent_that_is_not_accepted_keeps_the_round_diagnostic():
    cases = t149_cases()
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1])),
             part(2, "C5#R05", evidence=part_evidence("C5#R05", cases[1:4], execution_status="partial",
                                                      admission_status="diagnostic"))]
    merged = merge(stub_specification(["C5#R01", "C5#R05"]), parts)
    assert (merged["execution_status"], merged["admission_status"]) == ("partial", "diagnostic")


def test_without_any_completed_parent_the_record_is_complete_and_empty():
    ids = ["P1", "P2", "P3"]
    parts = [part(1, "P1", "failed", error="adapter"), part(2, "P2", "skipped", error="budget"),
             part(3, "P3", "no_cases")]
    merged = merge(stub_specification(ids), parts, progress_harness=PROGRESS)
    assert set(merged) == ROUND_KEYS | {"evidence_unit", "parents"}
    assert merged["repeat_summary"] == summarize_atoms([])
    assert (merged["independent_judgments"], merged["judgment_attempts"]) == (0, 0)
    assert merged["repeatability_verified"] is False and merged["repeat_slots"] == []
    assert (merged["execution_status"], merged["admission_status"]) == ("partial", "diagnostic")
    assert merged["spec_sha256"] == merged["rubric_specification_sha256"] == specification_hash(stub_specification(ids))
    assert merged["source_fingerprint_sha256"] == canonical_hash(SOURCE)
    assert merged["plan_sha256"] == merged["runtime_sha256"] == merged["base_judge_prompt_sha256"] == canonical_hash({})
    assert (merged["evaluator_code_hashes"], merged["evaluator_code_sha256"]) == evaluator_fingerprint()
    assert (merged["judge_model"], merged["judge_transport"], merged["reasoning_effort"]) == ("unspecified", None, "unspecified")
    assert (merged["judge_harness"], merged["progress_harness"]) == (HARNESS, PROGRESS)
    assert (merged["evidence_contract_version"], merged["protocol_version"]) == (CONTRACT_VERSION, PROTOCOL_VERSION)
    assert merged["evaluation_policy"] == POLICY and merged["evaluation_mode_counts"] == {}
    assert datetime.fromisoformat(merged["reviewed_at"]).tzinfo is not None
    assert (merged["directory"], merged["attempt"], merged["evidence_unit"]) == ("parents", 1, "parent")
    # Without a parent to read it from, the progress harness is the one evaluate_scenes would derive.
    assert merge(stub_specification(ids), parts)["progress_harness"] == PROGRESS


def test_completed_record_has_the_round_level_keys_and_drops_the_parent_resource_index():
    cases = t149_cases()
    merged = merge(stub_specification(["C5#R01"]), [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1]))])
    assert set(merged) == ROUND_KEYS | {"evidence_unit", "parents"}
    assert "evaluation_record" not in merged and "evaluation_record" not in merged["parents"][0]
    assert (merged["judge_model"], merged["judge_transport"], merged["reasoning_effort"]) == ("gpt-6.1-terra", "codex-cli", "xhigh")
    assert merged["progress_harness"] == PROGRESS and merged["evaluation_policy"] == POLICY


def test_parents_with_an_empty_plan_neither_lower_judgments_nor_add_identity():
    cases = t149_cases()
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1])),
             part(2, "C5#R11", evidence=part_evidence("C5#R11", []))]
    merged = merge(stub_specification(["C5#R01", "C5#R11"]), parts)
    assert merged["independent_judgments"] == 2
    assert merged["repeat_summary"] == round_summary(cases[:1])
    assert (merged["judge_model"], merged["reasoning_effort"]) == ("gpt-6.1-terra", "xhigh")
    assert merged["parents"][1]["independent_judgments"] == 0
    only_empty = merge(stub_specification(["C5#R11"]), parts[1:])
    assert only_empty["repeat_summary"] == summarize_atoms([]) and only_empty["independent_judgments"] == 0
    assert (only_empty["execution_status"], only_empty["admission_status"]) == ("completed", "accepted")


def test_judge_identity_that_differs_between_parents_is_merged_like_judge_identity():
    cases = t149_cases()
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1])),
             part(2, "C5#R05", evidence=part_evidence("C5#R05", cases[1:4], judge_model="gpt-6.1-terra|glm-5.3",
                                                      judge_transport="zcode-agent-glm-5.3", reasoning_effort="high"))]
    merged = merge(stub_specification(["C5#R01", "C5#R05"]), parts)
    assert merged["judge_model"] == "glm-5.3|gpt-6.1-terra"
    assert merged["judge_transport"] == "codex-cli|zcode-agent-glm-5.3"
    assert merged["reasoning_effort"] == "unspecified"
    assert [entry["reasoning_effort"] for entry in merged["parents"]] == ["xhigh", "high"]


@pytest.mark.parametrize("key, value", [
    ("evaluator_code_sha256", "e" * 64),
    ("evaluator_code_hashes", {"app/services/scene_harness.py": "e" * 64}),
    ("source_fingerprint_sha256", canonical_hash({"index.html": "f" * 64})),
    ("evaluation_policy", {**POLICY, "name": "legacy-v5"}),
    ("judge_harness", "deepseek-api+other@xhigh"),
    ("progress_harness", "codex+other"),
    ("protocol_version", "rubric_cp_v0"),
    ("score_use", "formal"),
])
def test_parents_of_different_evaluations_cannot_be_merged(key, value):
    cases = t149_cases()
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1])),
             part(2, "C5#R05", evidence=part_evidence("C5#R05", cases[1:4], **{key: value}))]
    with pytest.raises(ValueError):
        merge(stub_specification(["C5#R01", "C5#R05"]), parts)


def test_a_single_parent_with_another_source_or_harness_is_rejected():
    cases = t149_cases()
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1]))]
    with pytest.raises(ValueError, match="different original game"):
        merge(stub_specification(["C5#R01"]), parts, source_hashes={"index.html": "0" * 64})
    with pytest.raises(ValueError, match="judge harness or evaluation policy"):
        merge(stub_specification(["C5#R01"]), parts, harness_id="codex+other")


def test_parts_must_cover_the_specification_once_and_follow_its_order():
    cases = t149_cases()
    ids = ["C5#R01", "C5#R05"]
    parts = [part(2, "C5#R05", evidence=part_evidence("C5#R05", cases[1:4])),
             part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1]))]
    merged = merge(stub_specification(ids), parts)
    assert [entry["criterion_id"] for entry in merged["parents"]] == ids
    assert merged["repeat_summary"]["cases"] == cases[:4]
    with pytest.raises(ValueError, match="exactly once"):
        merge(stub_specification(ids), parts[:1])
    with pytest.raises(ValueError, match="exactly once"):
        merge(stub_specification(ids), parts + parts[:1])
    with pytest.raises(ValueError, match="invalid per-parent"):
        merge(stub_specification(ids), [parts[1], {**parts[0], "evidence": None}])


def test_unknown_parent_keys_stay_with_their_parent():
    cases = t149_cases()
    parts = [part(1, "C5#R01", evidence=part_evidence("C5#R01", cases[:1], recovered_from="attempt-1-aaaa"))]
    merged = merge(stub_specification(["C5#R01"]), parts)
    assert "recovered_from" not in merged
    assert merged["parents"][0]["unmerged"] == {"recovered_from": "attempt-1-aaaa"}


def test_inputs_are_not_mutated_and_the_result_shares_no_objects_with_them():
    cases = t149_cases()
    parts = split_t149(cases)
    specification = stub_specification(T149_PARENTS)
    before = deepcopy((specification, parts, SOURCE, POLICY))
    merged = merge(specification, parts)
    assert (specification, parts, SOURCE, POLICY) == before
    merged["repeat_slots"][0]["prompt_sha256"] = "changed"
    merged["repeat_summary"]["cases"][0]["verdicts"].append("changed")
    merged["evaluation_policy"]["settings"]["evidence_unit"] = "changed"
    merged["evaluator_code_hashes"]["changed"] = "changed"
    merged["parents"][0]["plan_sha256"] = "changed"
    assert (specification, parts, SOURCE, POLICY) == before


def test_the_result_is_strict_json():
    cases = t149_cases()
    merged = merge(stub_specification(T149_PARENTS), split_t149(cases))
    assert json.loads(json.dumps(merged, allow_nan=False)) == merged
    empty = merge(stub_specification(["P1"]), [part(1, "P1", "failed", error="adapter")])
    assert json.loads(json.dumps(empty, allow_nan=False)) == empty
