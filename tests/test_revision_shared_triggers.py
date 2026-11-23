"""The shared-trigger spec revision: what it rewrites, what it must leave alone, and its hashes."""
import hashlib
import json
from pathlib import Path

import pytest

from scripts import revision_hardbench_shared_triggers as revision

SHARED = "短长按传中控制，观察预测落点及三维轨迹、落地后滚动、可头球/门将接触；单独记录本原子的观测结果。"


def atom(atom_id, check, *, do=SHARED, expect=None):
    return {"atom_id": atom_id, "parent_id": "C5#1", "text": check, "check": check,
            "when": "边路或中场持球有禁区接球队友", "do": do, "expect": expect or check,
            "evidence": ["state"], "tolerance": "exact", "source_quote": "传中", "notes": ""}


def task_document(atoms=None, *, weight=1):
    return {"schema_version": "rubric-decomposition/v1", "task_key": "T009", "group": "1组",
            "title": "Soccer", "models": ["m"], "source": {}, "checks": {}, "notes": "",
            "rounds": [{"round": 1, "prompt_path": "p.md", "rubric_path": "r.md",
                        "parents": [{"parent_id": "C5#1", "parent_text": "起高球与传中", "weight": weight,
                                     "atoms": atoms or [atom("a01", "能向禁区队友传中"),
                                                        atom("a02", "高球有可见三维轨迹")]}],
                        "hidden_parents": [], "selection_audit": {}}]}


def write_package(tmp_path, document=None):
    package = tmp_path / "第1组_10题"
    (package / "T009").mkdir(parents=True)
    path = package / "T009/T009.json"
    path.write_text(json.dumps(document or task_document(), ensure_ascii=False, indent=1))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (package / "package.json").write_text(json.dumps(
        {"format": "hardbench-evaluator-pack/v1", "tasks": {"T009": {"rounds": 1, "hashes": {"T009.json": digest}}}}))
    (package / "blind-projections.json").write_text(json.dumps(
        {"schema": "hardbench-v5-blind-projection/v1",
         "tasks": {"T009": {"source_sha256": digest, "replacements": {"old": {"do": "x"}}}}}))
    return package, path


def test_a_shared_do_is_split_into_trigger_own_scope_and_shared_observations():
    trigger, observations = revision.split_do(SHARED)
    assert trigger == "短长按传中控制"
    assert observations.startswith("观察预测落点") and "单独记录" not in observations
    rewritten = revision.rewrite_atom(atom("a01", "能向禁区队友传中"), trigger, observations)
    # The atom keeps the shared trigger, names only its own check, and cannot be failed for siblings.
    assert rewritten.startswith("短长按传中控制；本原子只观察并判定：能向禁区队友传中")
    assert "父项共用观察项" in rewritten and "不因其遗漏而判试验不全" in rewritten
    assert "观察预测落点" in rewritten


def test_a_do_without_observations_still_names_the_atoms_own_scope():
    trigger, observations = revision.split_do("按 R 重置关卡")
    assert (trigger, observations) == ("按 R 重置关卡", "")
    rewritten = revision.rewrite_atom(atom("a01", "重置后回到起点"), trigger, observations)
    assert rewritten.startswith("按 R 重置关卡；本原子只观察并判定：重置后回到起点")
    assert "父项共用观察项" not in rewritten


def test_only_parents_whose_atoms_share_one_do_are_revised():
    document = task_document([atom("a01", "x", do="按 A"), atom("a02", "y", do="按 B")])
    assert revision.shared_do_parents(document["rounds"][0]) == []
    document = task_document() | {"rounds": [document["rounds"][0] | {"parents": [
        {"parent_id": "C1", "parent_text": "t", "weight": 1, "atoms": [atom("a1", "x")]}]}]}
    assert revision.shared_do_parents(document["rounds"][0]) == []      # a single atom has no sibling
    document = task_document([atom("a01", "x"), atom("a02", "y")])
    [(track, parent, atoms)] = revision.shared_do_parents(document["rounds"][0])
    assert (track, parent["parent_id"], len(atoms)) == ("parents", "C5#1", 2)


def test_the_revision_changes_only_do_and_notes(tmp_path):
    package, path = write_package(tmp_path)
    before = json.loads(path.read_text(encoding="utf-8"))
    revision.revise_package(package, apply=True)
    after = json.loads(path.read_text(encoding="utf-8"))
    old_atoms = before["rounds"][0]["parents"][0]["atoms"]
    new_atoms = after["rounds"][0]["parents"][0]["atoms"]
    assert [a["atom_id"] for a in new_atoms] == [a["atom_id"] for a in old_atoms]
    for old, new in zip(old_atoms, new_atoms):
        assert new["do"] != old["do"] and revision.MARKER in new["do"]
        for field in ("check", "expect", "when", "evidence", "tolerance", "source_quote", "text"):
            assert new[field] == old[field]
    assert after["rounds"][0]["parents"][0]["weight"] == before["rounds"][0]["parents"][0]["weight"]
    assert after["spec_revision"]["schema"] == revision.SCHEMA
    assert sorted(after["spec_revision"]["atom_ids"]) == ["a01", "a02"]


def test_the_package_hashes_and_the_projection_follow_the_rewrite(tmp_path):
    package, path = write_package(tmp_path)
    revision.revise_package(package, apply=True)
    index = json.loads((package / "package.json").read_text(encoding="utf-8"))
    sidecar = json.loads((package / "blind-projections.json").read_text(encoding="utf-8"))
    current = hashlib.sha256(path.read_bytes()).hexdigest()
    assert index["tasks"]["T009"]["hashes"]["T009.json"] == current
    assert sidecar["tasks"]["T009"]["source_sha256"] == current
    assert index["projection_sha256"] == hashlib.sha256((package / "blind-projections.json").read_bytes()).hexdigest()


def test_running_twice_changes_nothing(tmp_path):
    package, path = write_package(tmp_path)
    log, touched = revision.revise_package(package, apply=True)
    assert touched == {"T009"} and len(log) == 2
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    log, touched = revision.revise_package(package, apply=True)
    assert (log, touched) == ([], set())
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


def test_a_dry_run_reports_without_writing(tmp_path):
    package, path = write_package(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    log, touched = revision.revise_package(package, apply=False)
    assert touched == {"T009"} and len(log) == 2
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    index = json.loads((package / "package.json").read_text(encoding="utf-8"))
    assert index["tasks"]["T009"]["hashes"]["T009.json"] == digest


def test_the_revision_log_records_the_original_text(tmp_path):
    package, path = write_package(tmp_path)
    log, touched = revision.revise_package(package, apply=True)
    written = revision.write_log(package, log, touched)
    document = json.loads(written.read_text(encoding="utf-8"))
    assert document["atom_count"] == 2 and document["tasks"] == ["T009"]
    assert all(change["original_do"] == SHARED for change in document["changes"])
    markdown = (package / "SPEC_REVISION_共享触发拆分_20261123.md").read_text(encoding="utf-8")
    assert "T009" in markdown and "短长按传中控制" in markdown


def test_a_missing_task_export_is_refused(tmp_path):
    package, path = write_package(tmp_path)
    path.unlink()
    with pytest.raises(ValueError, match="missing task export"):
        revision.revise_package(package, apply=False)
