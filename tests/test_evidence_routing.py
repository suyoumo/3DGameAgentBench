import copy

import pytest

from scripts.evidence_routing import atom_route, evidence_selection
from scripts.plan_evaluation import plan_specification, verified_plan_rows


def atom(kinds, alternatives=(), dimension="LOGIC"):
    return {"id": "T001.cp1.C1.a1", "dimension": dimension,
            "contract": {"expected": "交付源码", "input_or_trigger": "检查产物", "conditions": ["产物已生成"],
                         "evidence": [{"kind": kind} for kind in kinds],
                         "evidence_any_of": [[{"kind": kind} for kind in route] for route in alternatives]}}


def spec(value):
    return {"detailed_rubrics": {"rubrics": [{"criterion_id": "C1", "original_text": "x", "atoms": [value]}]}}


@pytest.mark.parametrize("dimension", ["VISUAL", "LOGIC", "AUDIO"])
@pytest.mark.parametrize("kinds,route", [(("source",), "static_source"), (("image",), "native_visual"),
    (("image", "state"), "runtime_state"), (("audio", "image"), "runtime_unsupported"),
    (("geometry",), "runtime_unsupported"), ((), "runtime_unsupported")])
def test_semantic_label_does_not_supply_missing_capability(dimension, kinds, route):
    assert atom_route(atom(kinds, dimension=dimension)) == route


def test_or_selects_one_supported_branch_but_never_discards_common_and():
    selected = evidence_selection(atom(("code",), (("audio",), ("image",))))
    assert selected == {"route": "native_visual", "selected_evidence": ["code", "image"],
                        "common_evidence": ["code"], "selected_evidence_route": 1, "static_code_required": True}
    assert atom_route(atom(("audio",), (("code",), ("image",)))) == "runtime_unsupported"
    assert atom_route(atom((), (("source",), ("geometry",)))) == "static_source"


@pytest.mark.parametrize("value", [atom(("typo",)), atom((), (("typo",), ("image",))), atom((), ((),))])
def test_invalid_evidence_contract_is_rejected(value):
    with pytest.raises(ValueError):
        atom_route(value)


def test_reviewed_override_cannot_drop_common_requirements():
    document = spec(atom(("state", "code")))
    plan = plan_specification(document, "s")
    plan["atoms"][0].update(route="static_source", override_reason="fast", reviewed_by="reviewer")
    with pytest.raises(ValueError, match="complete evidence"):
        verified_plan_rows(document, plan)


def test_reviewed_or_branch_preserves_required_static_companion():
    document = spec(atom(("code",), (("image",), ("state",))))
    plan = plan_specification(document, "s")
    plan["atoms"][0].update(route="runtime_state", static_code_required=False,
                             selected_evidence_route=1, selected_evidence=["code", "state"],
                             override_reason="state branch is available", reviewed_by="reviewer")
    row = verified_plan_rows(document, plan)["T001.cp1.C1.a1"]
    assert row["static_code_required"] is True
    assert row["selected_evidence"] == ["code", "state"]


def test_duplicate_plan_ids_and_unsupported_promotions_are_rejected():
    document = spec(atom(("geometry",)))
    plan = plan_specification(document, "s")
    assert plan["ready_for_evaluation"] is False
    plan["atoms"][0].update(route="native_visual", override_reason="reviewed", reviewed_by="reviewer")
    with pytest.raises(ValueError, match="cannot bypass"):
        verified_plan_rows(document, plan)
    plan = plan_specification(spec(atom(("code",))), "s")
    plan["atoms"].append(copy.deepcopy(plan["atoms"][0]))
    with pytest.raises(ValueError, match="duplicates"):
        verified_plan_rows(spec(atom(("code",))), plan)


@pytest.mark.parametrize("promoted_route", ["static_source", "native_visual", "runtime_state"])
def test_required_audio_stays_unsupported_even_after_reviewed_promotion(promoted_route):
    document = spec(atom(("audio", "event"), (("source",), ("image",)), dimension="AUDIO"))
    plan = plan_specification(document, "s")
    assert plan["ready_for_evaluation"] is False
    assert plan["route_counts"] == {"runtime_unsupported": 1}
    assert "audio" in plan["atoms"][0]["selected_evidence"]
    assert verified_plan_rows(document, plan)["T001.cp1.C1.a1"]["dimension"] == "AUDIO"
    plan["atoms"][0].update(route=promoted_route, override_reason="reviewed", reviewed_by="reviewer")
    with pytest.raises(ValueError, match="cannot bypass unsupported evidence"):
        verified_plan_rows(document, plan)


def test_selected_requirements_keep_common_and_route_roles_for_the_same_kind():
    from scripts.evidence_routing import selected_evidence_requirements

    value = atom(("state", "image"), (("image",), ("image",)))
    value["contract"]["evidence"][1]["temporal_role"] = "context"
    value["contract"]["evidence_any_of"][0][0]["temporal_role"] = "proof"
    value["contract"]["evidence_any_of"][1][0]["temporal_role"] = "context"
    assert [row.get("temporal_role") for row in selected_evidence_requirements(value, 0)] == [None, "context", "proof"]
    assert [row.get("temporal_role") for row in selected_evidence_requirements(value, 1)] == [None, "context", "context"]
    with pytest.raises(ValueError, match="explicit valid"):
        selected_evidence_requirements(value)


@pytest.mark.parametrize("kind,role", [("state", "context"), ("video", "context"), ("image", "background")])
def test_unvalidated_evidence_cannot_bypass_temporal_role_validation(kind, role):
    value = atom((kind,))
    value["contract"]["evidence"][0]["temporal_role"] = role
    with pytest.raises(ValueError, match="temporal_role"):
        evidence_selection(value)
