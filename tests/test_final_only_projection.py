import json
import pytest

from scripts.prepare_final_only_shards import narrow_candidate, prune_unresolvable_refs
from scripts.repair_projected_refs import repair


def manifest(tmp_path, prompt="current prompt"):
    return {
        "scoring_protocol": "rubric_cp_v1",
        "scoring_mode": "scene_harness",
        "root": str(tmp_path / "game"),
        "title": "T",
        "final_checkpoint": 1,
        "isolated_checkpoints": False,
        "evaluation_scope": "final_checkpoint",
        "rounds": [{
            "checkpoint": 1,
            "entry": "index.html",
            "prompt": prompt,
            "criteria": [{"id": "C1", "description": "parent text", "weight": 1,
                          "rubric_track": "public"}],
            "rubric_candidate_file": "cp01.candidate.json",
        }],
    }


def candidate(definition_quote="old definition", requirement_quote="parent text"):
    return {
        "schema": "hardbench-v5-rubric-candidate/v1",
        "source": {},
        "input_sha256": "old",
        "detailed_rubrics": {
            "checkpoint": 9,
            "rubrics": [{
                "criterion_id": "C1",
                "original_text": "parent text",
                "weight": 1,
                "requirements": [{"id": "r1", "source_quote": "parent text", "observable": "x"}],
                "atoms": [{
                    "id": "a1",
                    "requirement_id": "r1",
                    "source_refs": [
                        {"kind": "rubric", "checkpoint": 9, "criterion_id": "C1",
                         "quote": requirement_quote, "purpose": "requirement", "supports": "x"},
                        {"kind": "task_prompt", "checkpoint": 9, "criterion_id": None,
                         "quote": definition_quote, "purpose": "definition", "supports": "x"},
                    ],
                }],
                "unresolved": [],
            }],
        },
    }


class Context:
    def __init__(self, prompt, rubrics):
        self.task_prompt = prompt
        self.rubrics = rubrics
        self.reference_rubrics = []


class Rubric:
    def __init__(self, ident, text):
        self.id = ident
        self.text = text


def projected(atom):
    """Shards carry refs already re-pointed at the single projected checkpoint."""
    return {**atom, "source_refs": [{**ref, "checkpoint": 1} for ref in atom["source_refs"]]}


def test_definition_quoted_from_an_earlier_prompt_is_dropped():
    atom = projected(candidate()["detailed_rubrics"]["rubrics"][0]["atoms"][0])
    contexts = {1: Context("current prompt", [Rubric("C1", "parent text")])}
    kept, dropped = prune_unresolvable_refs(atom, contexts)
    assert [ref["purpose"] for ref in kept] == ["requirement"]
    assert [ref["purpose"] for ref in dropped] == ["definition"]


def test_definition_that_still_resolves_is_kept():
    atom = projected(candidate(definition_quote="current prompt")["detailed_rubrics"]["rubrics"][0]["atoms"][0])
    contexts = {1: Context("current prompt", [Rubric("C1", "parent text")])}
    kept, dropped = prune_unresolvable_refs(atom, contexts)
    assert [ref["purpose"] for ref in kept] == ["requirement", "definition"]
    assert dropped == []


def test_missing_requirement_quote_still_raises():
    atom = projected(candidate(requirement_quote="invented")["detailed_rubrics"]["rubrics"][0]["atoms"][0])
    contexts = {1: Context("current prompt", [Rubric("C1", "parent text")])}
    with pytest.raises(ValueError, match="requirement quote missing"):
        prune_unresolvable_refs(atom, contexts)


def test_narrow_candidate_reports_what_it_dropped(tmp_path):
    narrowed, dropped = narrow_candidate(candidate(), "C1", manifest(tmp_path))
    refs = narrowed["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"]
    assert [ref["purpose"] for ref in refs] == ["requirement"]
    assert all(ref["checkpoint"] == 1 for ref in refs)
    assert [ref["purpose"] for ref in dropped] == ["definition"]
    assert dropped[0]["atom_id"] == "a1"


def test_repair_is_idempotent_and_keeps_requirements(tmp_path):
    document = manifest(tmp_path)
    cand = candidate()
    for row in cand["detailed_rubrics"]["rubrics"]:
        row["atoms"] = [projected(atom) for atom in row["atoms"]]
    dropped = repair(document, cand)
    assert [ref["purpose"] for ref in dropped] == ["definition"]
    assert repair(document, cand) == []
    refs = cand["detailed_rubrics"]["rubrics"][0]["atoms"][0]["source_refs"]
    assert len(refs) == 1 and refs[0]["purpose"] == "requirement"
