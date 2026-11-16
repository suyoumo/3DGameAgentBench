"""Classifier unit tests (design item 1, post C1 fix).

The kind universe is the frozen CONTRACT universe of
actor-evidence-v61/scripts/evidence_routing.py (KNOWN_KINDS), pinned
byte-for-byte in test_kind_universe.py; the corpus smoke test in
test_corpus_smoke.py proves zero exceptions over all 74 spec artifacts.
"""
import pytest

from cascade.classify import (
    BEHAVIOR, STATIC, UNCERTAIN,
    BEHAVIOR_EVIDENCE_KINDS, KNOWN_KINDS, STATIC_EVIDENCE_KINDS,
    classify_atom, classify_spec_atom, gate_class, classify_request,
    classify_spec_artifact, evidence_kinds_from_contract,
)


def test_source_only_is_static():
    assert classify_atom(["source"]) == STATIC
    assert classify_atom(["source", "source"]) == STATIC  # dedup


def test_code_is_a_source_shaped_satisfier():
    # C1 fix mapping: code joins source on the static side.
    assert classify_atom(["code"]) == STATIC
    assert classify_atom(["source", "code"]) == STATIC


@pytest.mark.parametrize("kinds", [
    ["source", "state"],
    ["state"],
    ["source", "image"],
    ["event"],
    ["source", "state", "image", "event"],
    ["image"],
    ["hud"],
    ["console"],
    ["source", "video"],   # unsupported-runtime modality -> behavior (live required)
    ["audio"],             # same
    ["state", "video"],
])
def test_behavior_kinds(kinds):
    assert classify_atom(kinds) == BEHAVIOR


@pytest.mark.parametrize("kinds", [
    [],
    ["geometry"],              # source-recomputable but never code-final
    ["source", "geometry"],
    None,
])
def test_uncertain_kinds(kinds):
    assert classify_atom(kinds) == UNCERTAIN


def test_geometry_plus_video_is_behavior():
    # video is a runtime modality even when paired with geometry.
    assert classify_atom(["geometry", "video"]) == BEHAVIOR


def test_unknown_kinds_never_abort_but_route_conservatively():
    # C1 lesson: a classifier must classify the corpus it reads. Unknown
    # future kinds land on the uncertain (PASS-blocking) side, visible on
    # the classification row -- never an abort.
    assert classify_atom(["source", "hologram"]) == UNCERTAIN
    rows = classify_request({"rubric_specification": {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "H01", "atoms": [
            {"id": "a1", "contract": {"evidence": [{"kind": "hologram"}]}}]}]}}})
    assert rows[0]["atom_class"] == UNCERTAIN
    assert rows[0]["unknown_kinds"] == ["hologram"]
    assert rows[0]["gate_class"] == "behavior"


def test_legacy_placeholder_routes_to_uncertain():
    # evidence_routing legacy "other" placeholder: dropped from kinds but
    # the atom can never classify static on its own.
    assert classify_atom(["other"]) == UNCERTAIN
    rows = classify_request({"rubric_specification": {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "H01", "atoms": [
            {"id": "a1", "contract": {"evidence": [{"kind": "source"},
                                                    {"kind": "other"}]}}]}]}}})
    assert rows[0]["atom_class"] == UNCERTAIN
    assert rows[0]["evidence_kinds"] == ["source"]
    assert rows[0]["legacy_placeholder"] is True


def test_gate_class_maps_uncertain_to_behavior_side():
    # Design line 192: uncertain atoms take the code package first and can
    # never finalize on a code PASS -- conservative PASS-blocking side.
    assert gate_class(STATIC) == "static"
    assert gate_class(BEHAVIOR) == "behavior"
    assert gate_class(UNCERTAIN) == "behavior"
    with pytest.raises(ValueError):
        gate_class("nonsense")


def test_empty_kind_string_is_loud():
    with pytest.raises(ValueError):
        classify_atom([""])


def test_spec_atom_path():
    atom = {"id": "A", "contract": {"evidence": [
        {"kind": "state", "requirement": "r"}, {"kind": "source", "requirement": "s"}]}}
    assert classify_spec_atom(atom) == BEHAVIOR
    assert evidence_kinds_from_contract(None) == []
    assert evidence_kinds_from_contract({}) == []


def test_classify_request_walks_rubrics():
    request = {"rubric_specification": {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "H01", "atoms": [
            {"id": "a1", "contract": {"evidence": [{"kind": "source"}]}},
            {"id": "a2", "contract": {"evidence": [{"kind": "source"}, {"kind": "state"}]}},
        ]},
        {"criterion_id": "H02", "atoms": [
            {"id": "a3", "contract": {"evidence": [{"kind": "geometry"}]}},
        ]},
    ]}}}
    rows = classify_request(request)
    assert [(r["atom_id"], r["atom_class"], r["gate_class"]) for r in rows] == [
        ("a1", "static", "static"),
        ("a2", "behavior", "behavior"),
        ("a3", "uncertain", "behavior"),
    ]


def test_classify_spec_artifact_shape():
    artifact = {"detailed_rubrics": {"rubrics": [
        {"criterion_id": "H01", "atoms": [
            {"id": "a1", "contract": {"evidence": [{"kind": "source"},
                                                    {"kind": "image"}]}}]}]}}
    rows = classify_spec_artifact(artifact)
    assert rows[0]["atom_class"] == BEHAVIOR


def test_classify_request_rejects_bad_shape():
    with pytest.raises(ValueError):
        classify_request({"rubric_specification": {}})


def test_t099_h14_precedent_now_classifies():
    # The exact atom the anonymous review used to falsify the old universe.
    assert classify_atom(["source", "state", "image", "video"]) == BEHAVIOR


def test_behavior_set_covers_all_runtime_modalities():
    assert BEHAVIOR_EVIDENCE_KINDS == {"state", "image", "hud", "console",
                                       "event", "video", "audio"}
    assert STATIC_EVIDENCE_KINDS == {"source", "code"}
    assert KNOWN_KINDS == {"state", "image", "hud", "console", "event",
                           "geometry", "video", "audio", "code", "source"}
