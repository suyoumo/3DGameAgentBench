"""Exact frozen case metadata; provider calls are intercepted before execution."""
import asyncio
from copy import deepcopy
import json

import pytest

from app.services.atomic_scene import atomic_cases
from app.services.scene_harness import InvalidAttempt, Plan, invoke_json
from app.services.scene_payload import scope_atomic_judgment_material
from test_atomic_scene import candidate, criteria, specification
from test_native_evidence_material import native
from test_single_atom_scene_transport import material as legacy_material


def material(cases):
    spec = specification(cases=cases, visual=True)
    plan = candidate(spec)
    plan["scenarios"][0].update(prepare_js="null", depends_on=[])
    return {
        "request.json": {"entry": "index.html", "rubric_specification": spec},
        "plan.json": plan,
        "runtime.json": [{
            "id": "shot", "atomic_checks": deepcopy(plan["scenarios"][0]["atomic_checks"]),
            "events": [
                {"state": {"food": 5}, "screenshot": "screenshots/0.png"},
                {"state": {"food": 0}, "screenshot": "screenshots/1.png", "action_index": 0},
            ],
            "samples": [{"t_ms": 1.25, "state": {"food": 5}}],
            "actions": [{"action_index": 0, "input_edges": [{"kind": "press", "key": "e"}]}],
            "errors": [], "console_errors": [],
            "preparation": {"expression": "null", "validated": True},
        }],
        "interventions.json": [],
        "screenshot_files": ["screenshots/0.png", "screenshots/1.png"],
    }


@pytest.mark.parametrize("cases,case_id,text", [
    (["  食物恰好为 5。\n", '食物大于 5；保留 "原文"。'], "case-1", "  食物恰好为 5。\n"),
    (["  食物恰好为 5。\n", '食物大于 5；保留 "原文"。'], "case-2", '食物大于 5；保留 "原文"。'),
    ([], "default", None),
], ids=["first", "second", "default"])
def test_scope_copies_exact_case_and_preserves_all_original_material(cases, case_id, text):
    original = material(cases)
    before = deepcopy(original)
    result = scope_atomic_judgment_material(original, "shot", "C1.a1", case_id)
    expected = next(row for row in atomic_cases(original["request.json"]["rubric_specification"])
                    if (row["atom_id"], row["case_id"]) == ("C1.a1", case_id))
    scope = result["judgment_atomic_scope"]
    assert scope["case_text"] == expected["case_text"] == text
    assert scope["atom_snapshot"] == expected["atom"]
    assert original == before
    for key in ("request.json", "runtime.json", "interventions.json", "screenshot_files"):
        assert result[key] == original[key]
    selected = result["plan.json"]["scenarios"][0]["atomic_checks"]
    assert selected == [row for row in before["plan.json"]["scenarios"][0]["atomic_checks"]
                        if (row["atom_id"], row["case_id"]) == ("C1.a1", case_id)]


def test_case_text_does_not_depend_on_incomplete_neighbor_metadata():
    value = material(["first", "second"])
    atoms = value["request.json"]["rubric_specification"]["detailed_rubrics"]["rubrics"][0]["atoms"]
    atoms[1]["contract"].pop("cases")
    before = deepcopy(value)
    result = scope_atomic_judgment_material(value, "shot", "C1.a1", "case-2")
    assert result["judgment_atomic_scope"]["case_text"] == "second"
    assert result["request.json"] == before["request.json"] and value == before


@pytest.mark.parametrize("cases,case_id", [
    (["first", "second"], "case-0"),
    (["first", "second"], "case-01"),
    (["first", "second"], "case-3"),
    (["first", "second"], "default"),
    ([], "case-1"),
])
def test_invalid_case_mapping_keeps_existing_coverage_constraint(cases, case_id):
    value = material(cases)
    value["plan.json"]["scenarios"][0]["atomic_checks"][0]["case_id"] = case_id
    spec = value["request.json"]["rubric_specification"]
    with pytest.raises(InvalidAttempt, match="unknown atom/case"):
        Plan.model_validate(value["plan.json"]).check_coverage(criteria(spec), spec)
    with pytest.raises(ValueError, match="existing atom/case"):
        scope_atomic_judgment_material(value, "shot", "C1.a1", case_id)


@pytest.mark.parametrize("factory,scenario,atom,case", [
    (legacy_material, "play", "a", "default"),
    (native, "ready", "a", "default"),
])
def test_legacy_material_without_frozen_cases_is_not_assigned_invented_text(factory, scenario, atom, case):
    value = factory()
    before = deepcopy(value)
    result = scope_atomic_judgment_material(value, scenario, atom, case)
    assert "case_text" not in result["judgment_atomic_scope"]
    assert result["request.json"] == before["request.json"] and value == before


class TransportIntercepted(RuntimeError):
    pass


@pytest.mark.parametrize("cases,case_id,text", [
    (["食物恰好为 5。", "食物大于 5。"], "case-1", "食物恰好为 5。"),
    (["食物恰好为 5。", "食物大于 5。"], "case-2", "食物大于 5。"),
    ([], "default", None),
], ids=["first", "second", "default"])
def test_real_entry_attaches_case_text(tmp_path, monkeypatch, cases, case_id, text):
    supplied = material(cases)
    for name in ("request.json", "plan.json", "runtime.json", "interventions.json"):
        (tmp_path / name).write_text(json.dumps(supplied[name]))
    (tmp_path / "source").mkdir()
    (tmp_path / "source/index.html").write_text("<html>original</html>")
    (tmp_path / "screenshots").mkdir()
    images = [b"first-original-frame", b"second-original-frame"]
    for index, data in enumerate(images):
        (tmp_path / f"screenshots/{index}.png").write_bytes(data)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    captured = []

    def intercept(work, prompt, name, model, timeout, attached_images):
        captured.append((json.loads(prompt.splitlines()[-1]),
                         [path.read_bytes() for path in attached_images]))
        raise TransportIntercepted("stop before provider execution; no verdict fabricated")

    monkeypatch.setattr("app.services.deepseek_judge.invoke_deepseek_json", intercept)
    with pytest.raises(TransportIntercepted):
        asyncio.run(invoke_json(tmp_path, "Judge the frozen case.", "judgment-case-text",
                                "deepseek-api+offline", 10, scenario_ids=["shot"],
                                atomic_scope=("C1.a1", case_id)))
    assert len(captured) == 1
    sent, sent_images = captured[0]
    assert sent["request.json"] == supplied["request.json"]
    assert sent_images == images
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not (tmp_path / "judgment-case-text.json").exists()
    assert not (tmp_path / "invocations").exists()
    assert sent["judgment_atomic_scope"]["case_text"] == text
