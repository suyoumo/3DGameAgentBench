"""Regression tests for PR #218 (Round 3 Engineering Health Review) P0/P1 fixes.

Covers:
  - R3-031: Rubric pack manifest SHA-256 verification and duplicate task ID rejection.
  - R3-006: Hard gate for missing requested tasks (with explicit --allow-partial-tasks opt-in).
  - R3-045: Full-lifecycle single-instance output lock (prepare -> summary).
  - R3-004: Prepared shard identity manifest rejecting silent stale shard reuse.
  - R3-046 / R3-037: Effective drift enforcement (clearing inherited warn) and custom harness provider_tag isolation.
  - R3-003: Non-zero exit code propagation from run_final_only_shards on shard failure/timeout/STOP.
  - R3-039: Review cache identity key binding evaluator_sha256, review prompt, and endpoint parameters.
  - R3-041 / R3-042: Lean repeat winner admission check (rejecting host_validation_rejected) and full (atom_id, case_id) ledger.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from app.services.lean_assertion import dispatch as lean_dispatch, recovery
from scripts import launch_eval_from_pack as launcher
from scripts import run_final_only_shards as shard_driver
from scripts import run_folder_trajectory as traj_runner
from scripts import run_student_eval as student_eval


def _make_pack(root: Path, task_ids: list[str], *, rounds: int = 2, group_name: str = "第1组") -> Path:
    grp = root / group_name
    tasks_meta = {}
    for tid in task_ids:
        tdir = grp / tid
        (tdir / "prompts").mkdir(parents=True, exist_ok=True)
        (tdir / "评分点").mkdir(parents=True, exist_ok=True)
        round_rows = []
        hashes = {}
        for i in range(1, rounds + 1):
            p_rel = f"prompts/round-{i:02d}.md"
            r_rel = f"评分点/round-{i:02d}.md"
            (tdir / p_rel).write_text(f"{tid} round {i} prompt", encoding="utf-8")
            (tdir / r_rel).write_text(f"{tid} round {i} rubric", encoding="utf-8")
            hashes[p_rel] = launcher._sha256(tdir / p_rel)
            hashes[r_rel] = launcher._sha256(tdir / r_rel)
            round_rows.append({
                "round": i,
                "prompt_path": p_rel,
                "rubric_path": r_rel,
                "parents": [{
                    "parent_id": f"C{i}#1",
                    "source_point_id": f"C{i}#1",
                    "parent_name": "Jump",
                    "parent_text": "Press Space to jump.",
                    "origin": "public",
                    "weight": 1.0,
                    "atoms": [{
                        "atom_id": f"{tid}.cp{i}.C{i}#1.a01",
                        "parent_id": f"C{i}#1",
                        "text": "Press Space to jump.",
                        "check": "Press Space and verify player.y increases.",
                        "when": "on ground",
                        "do": "press Space",
                        "expect": "player.y increases",
                        "evidence": ["state"],
                        "tolerance": "strict",
                        "source_quote": "Press Space to jump.",
                        "notes": "",
                    }],
                }],
                "hidden_parents": [],
            })
        spec_doc = {
            "schema_version": "rubric-decomposition/v1",
            "task_key": tid,
            "title": f"Game {tid}",
            "rounds": round_rows,
        }
        spec_path = tdir / f"{tid}.json"
        spec_path.write_text(json.dumps(spec_doc, ensure_ascii=False, indent=2), encoding="utf-8")
        hashes[f"{tid}.json"] = launcher._sha256(spec_path)
        tasks_meta[tid] = {
            "title": f"Game {tid}",
            "aliases": [tid, f"Game {tid}"],
            "rounds": rounds,
            "hashes": hashes,
        }
    (grp / "package.json").write_text(
        json.dumps({"format": "hardbench-evaluator-pack/v1", "tasks": tasks_meta}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return root


def _make_submission(runs_root: Path, task_id: str, model: str = "m1", rounds: int = 2, content: str = "v1") -> Path:
    sub = runs_root / task_id / model
    for i in range(1, rounds + 1):
        g = sub / "checkpoints" / f"cp{i}" / "game"
        g.mkdir(parents=True, exist_ok=True)
        (g / "index.html").write_text(f"<html><body>{task_id} r{i} {content}</body></html>", encoding="utf-8")
    return sub


# ---------------------------------------------------------------------------
# R3-031: Rubric pack SHA-256 verification & duplicate task ID rejection
# ---------------------------------------------------------------------------

def test_discover_pack_tasks_rejects_tampered_file_hash(tmp_path):
    pack = _make_pack(tmp_path / "pack", ["T003"])
    assert "T003" in launcher.discover_pack_tasks(pack)

    # Tamper with prompt file after package.json was written
    (pack / "第1组" / "T003" / "prompts" / "round-01.md").write_text("tampered prompt", encoding="utf-8")
    with pytest.raises(ValueError, match="hash mismatch"):
        launcher.discover_pack_tasks(pack)


def test_discover_pack_tasks_rejects_duplicate_task_id_across_groups(tmp_path):
    pack = _make_pack(tmp_path / "pack", ["T003"], group_name="第1组")
    _make_pack(tmp_path / "pack", ["T003"], group_name="第2组")
    with pytest.raises(ValueError, match="Duplicate task ID T003"):
        launcher.discover_pack_tasks(pack)


# ---------------------------------------------------------------------------
# R3-006: Hard gate for missing requested tasks
# ---------------------------------------------------------------------------

def test_launcher_fails_on_missing_requested_task_unless_partial_opted_in(tmp_path):
    pack = _make_pack(tmp_path / "pack", ["T003", "T009"])
    runs = tmp_path / "runs"
    _make_submission(runs, "T003")
    out = tmp_path / "out"

    rc = launcher.main([
        "--runs-dir", str(runs),
        "--pack-dir", str(pack),
        "--tasks", "T003,T009",
        "--output-dir", str(out),
        "--preset", "minimax",
        "--prepare-only",
    ])
    assert rc == 2
    assert not (out / "launch_plan.json").exists()

    rc_partial = launcher.main([
        "--runs-dir", str(runs),
        "--pack-dir", str(pack),
        "--tasks", "T003,T009",
        "--output-dir", str(out),
        "--preset", "minimax",
        "--prepare-only",
        "--allow-partial-tasks",
    ])
    assert rc_partial == 0
    plan = json.loads((out / "launch_plan.json").read_text(encoding="utf-8"))
    assert plan["partial_scope"] is True
    assert plan["missing_tasks"] == ["T009"]


# ---------------------------------------------------------------------------
# R3-045: Full-lifecycle output lock blocks concurrent prepare-only writer
# ---------------------------------------------------------------------------

def test_launcher_output_lock_blocks_concurrent_writer_during_prepare(tmp_path):
    pack = _make_pack(tmp_path / "pack", ["T003"])
    runs = tmp_path / "runs"
    _make_submission(runs, "T003")
    out = tmp_path / "out"
    lock_path = out / "arena_runtime" / "runner.lock"
    held = launcher._acquire_output_lock(lock_path)
    try:
        with pytest.raises(SystemExit, match="already running"):
            launcher.main([
                "--runs-dir", str(runs),
                "--pack-dir", str(pack),
                "--tasks", "T003",
                "--output-dir", str(out),
                "--preset", "minimax",
                "--prepare-only",
            ])
        assert not (out / "launch_plan.json").exists()
    finally:
        launcher._release_output_lock(held)


# ---------------------------------------------------------------------------
# R3-004: Shard prep identity rejects silent stale reuse
# ---------------------------------------------------------------------------

def test_prepare_submission_shards_rejects_stale_reuse_when_input_or_harness_changes(tmp_path):
    pack = _make_pack(tmp_path / "pack", ["T003"])
    runs = tmp_path / "runs"
    sub = _make_submission(runs, "T003", content="v1")
    specs_root = tmp_path / "specs"
    entries = launcher.discover_pack_tasks(pack)
    discovered = launcher.discover_submissions(runs, entries, ["T003"])

    shards1 = launcher.prepare_submission_shards(
        entries["T003"], discovered[0], specs_root,
        harness="deepseek-api+MiniMax-M3.1-Flash", record_video=True,
    )
    assert len(shards1) == 1
    assert (specs_root / "T003" / "m1" / "prep_identity.json").is_file()

    # Exact same inputs -> idempotent reuse succeeds
    shards_same = launcher.prepare_submission_shards(
        entries["T003"], discovered[0], specs_root,
        harness="deepseek-api+MiniMax-M3.1-Flash", record_video=True,
    )
    assert shards_same == shards1

    # Different harness -> must refuse silent reuse
    with pytest.raises(ValueError, match="preparation identity"):
        launcher.prepare_submission_shards(
            entries["T003"], discovered[0], specs_root,
            harness="deepseek-api+step-5-preview", record_video=True,
        )

    # Mutated submission file -> must refuse silent reuse unless rebuild_shards=True
    (sub / "checkpoints" / "cp2" / "game" / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    with pytest.raises(ValueError, match="preparation identity"):
        launcher.prepare_submission_shards(
            entries["T003"], discovered[0], specs_root,
            harness="deepseek-api+MiniMax-M3.1-Flash", record_video=True,
        )

    shards_rebuilt = launcher.prepare_submission_shards(
        entries["T003"], discovered[0], specs_root,
        harness="deepseek-api+MiniMax-M3.1-Flash", record_video=True, rebuild_shards=True,
    )
    assert len(shards_rebuilt) == 1


# ---------------------------------------------------------------------------
# R3-046 & R3-037: Effective drift enforcement & custom harness provider_tag
# ---------------------------------------------------------------------------

def test_strict_drift_clears_inherited_warn_and_custom_harness_isolates_provider_tag(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_EVALUATOR_DRIFT", "warn")
    env = student_eval.build_runtime_env(
        {"ARENA_EVALUATOR_DRIFT": "warn"},
        runtime_dir=tmp_path / "rt",
        server_port=8490,
        preview_port=8590,
        allow_drift=False,
    )
    assert env["ARENA_EVALUATOR_DRIFT"] == "strict"

    env_warn = student_eval.build_runtime_env(
        {},
        runtime_dir=tmp_path / "rt",
        server_port=8490,
        preview_port=8590,
        allow_drift=True,
    )
    assert env_warn["ARENA_EVALUATOR_DRIFT"] == "warn"

    pack = _make_pack(tmp_path / "pack", ["T003"])
    runs = tmp_path / "runs"
    _make_submission(runs, "T003")
    out = tmp_path / "out"
    rc = launcher.main([
        "--runs-dir", str(runs),
        "--pack-dir", str(pack),
        "--tasks", "T003",
        "--output-dir", str(out),
        "--preset", "minimax",
        "--harness", "deepseek-api+custom-model-v9",
        "--prepare-only",
    ])
    assert rc == 0
    plan = json.loads((out / "launch_plan.json").read_text(encoding="utf-8"))
    assert plan["effective_drift"] == "strict"
    assert plan["provider_tag"] != "minimax"
    assert "custom-model-v9" in plan["provider_tag"]
    assert plan["behavioral_env"]["ARENA_EVALUATOR_DRIFT"] == "strict"


# ---------------------------------------------------------------------------
# R3-003: Non-zero exit code propagation in run_final_only_shards
# ---------------------------------------------------------------------------

def test_run_final_only_shards_main_exits_nonzero_on_shard_failure_or_timeout(tmp_path, monkeypatch):
    shard = tmp_path / "T003" / "m1" / "parent_shards" / "parent_shard_C1_1"
    (shard / "prepared").mkdir(parents=True)
    (shard / "prepared" / "trajectory.json").write_text("{}", encoding="utf-8")

    shard_driver.STOP.clear()
    monkeypatch.setattr(
        shard_driver,
        "run",
        lambda *a, **kw: {"task": "T003", "model": "m1", "provider": "p1", "parent": shard.name,
                          "exit": None, "status": "timeout", "seconds": 1},
    )
    monkeypatch.setattr(sys, "argv", [
        "run_final_only_shards.py", str(tmp_path), "--api", "http://127.0.0.1:1",
        "--workers", "1", "--provider", "p1", "--no-heal",
    ])
    with pytest.raises(SystemExit) as excinfo:
        shard_driver.main()
    assert excinfo.value.code == 1


# ---------------------------------------------------------------------------
# R3-039: Review cache key binds evaluator_sha256 & endpoint parameters
# ---------------------------------------------------------------------------

def test_review_cache_key_changes_with_evaluator_and_endpoint(monkeypatch):
    cand = {"source": "x", "atoms": [1]}
    req = {"task_prompt": "p", "rubrics": []}
    crit = [{"id": "C1"}]
    monkeypatch.setenv("JUDGE_BASE_URL", "https://endpoint-a.example/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")

    k1 = traj_runner._review_cache_key(cand, req, crit, "deepseek-api+m1", evaluator_sha256="sha-aaa")
    k_eval = traj_runner._review_cache_key(cand, req, crit, "deepseek-api+m1", evaluator_sha256="sha-bbb")
    assert k1 != k_eval

    monkeypatch.setenv("JUDGE_BASE_URL", "https://endpoint-b.example/v1")
    k_url = traj_runner._review_cache_key(cand, req, crit, "deepseek-api+m1", evaluator_sha256="sha-aaa")
    assert k1 != k_url

    monkeypatch.setenv("JUDGE_BASE_URL", "https://endpoint-a.example/v1")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "xhigh")
    k_eff = traj_runner._review_cache_key(cand, req, crit, "deepseek-api+m1", evaluator_sha256="sha-aaa")
    assert k1 != k_eff


# ---------------------------------------------------------------------------
# R3-041 & R3-042: Lean repeat winner admission & full (atom_id, case_id) ledger
# ---------------------------------------------------------------------------

def test_dispatch_run_repeated_rejects_host_validation_rejected_winner(monkeypatch):
    criteria = [{"id": "p1", "description": "Score", "weight": 1.0}]
    seed_results = [{
        "criterion_id": "p1",
        "passed": False,
        "scene_status": "UNKNOWN",
        "diagnostics": [{
            "id": "a1/c1", "atom_id": "a1", "case_id": "c1", "status": "UNKNOWN",
            "dimension": "gameplay", "category": "core", "role": "requirement",
            "reasoning": "init", "unknown_reason": "insufficient_evidence",
            "judgment_completed": False, "evidence_refs": [],
        }],
    }]

    calls = 0

    async def fake_recover(*, results, **kwargs):
        nonlocal calls
        calls += 1
        d = results[0]["diagnostics"][0]
        if calls == 1:
            # Run 1: tainted PASS carrying host_validation_rejected
            d["status"] = "PASS"
            d["judgment_completed"] = False
            d["unknown_reason"] = "host_validation_rejected"
            d["evidence_refs"] = [{"scenario_id": "bad", "kind": "state", "record": "bad-ev"}]
            d["reasoning"] = "bad run 1"
        else:
            # Run 2: valid PASS
            d["status"] = "PASS"
            d["judgment_completed"] = True
            d["unknown_reason"] = None
            d["evidence_refs"] = [{"scenario_id": "good", "kind": "state", "record": "good-ev"}]
            d["reasoning"] = "good run 2"
        return results, {"decided": 1}

    monkeypatch.setattr(recovery, "recover", fake_recover)
    plan = lean_dispatch.Plan(task="T001", buckets={"state": ["a1"]})
    # With 3 repeats (1 host_validation_rejected + 2 valid PASS), strict majority passes
    # and the winning diagnostic MUST come from the valid runs, never the rejected run 1.
    out, _rep = asyncio.run(lean_dispatch.run_plan(
        plan=plan,
        results=seed_results,
        specification={"detailed_rubrics": {"rubrics": []}},
        criteria=criteria,
        source="/tmp",
        entry="index.html",
        task_prompt="demo",
        model_call=None,
        harness_id="deepseek-api+m1",
        repeats=3,
    ))
    diag = out[0]["diagnostics"][0]
    assert diag["status"] == "PASS"
    assert diag["evidence_refs"] == [{"scenario_id": "good", "kind": "state", "record": "good-ev"}]
    assert "good run 2" in diag["reasoning"]
    assert "bad-ev" not in json.dumps(diag)


def test_dispatch_run_repeated_preserves_multicase_ledger_when_last_repeat_drops_case(monkeypatch):
    criteria = [{"id": "p1", "description": "Two cases", "weight": 1.0}]
    seed_results = [{
        "criterion_id": "p1",
        "passed": False,
        "scene_status": "UNKNOWN",
        "diagnostics": [
            {
                "id": "a1/case-1", "atom_id": "a1", "case_id": "case-1", "status": "UNKNOWN",
                "dimension": "gameplay", "category": "core", "role": "requirement",
                "reasoning": "init", "unknown_reason": "insufficient_evidence",
                "judgment_completed": False, "evidence_refs": [],
            },
            {
                "id": "a1/case-2", "atom_id": "a1", "case_id": "case-2", "status": "UNKNOWN",
                "dimension": "gameplay", "category": "core", "role": "requirement",
                "reasoning": "init", "unknown_reason": "insufficient_evidence",
                "judgment_completed": False, "evidence_refs": [],
            },
        ],
    }]

    calls = 0

    async def fake_recover(*, results, **kwargs):
        nonlocal calls
        calls += 1
        diags = results[0]["diagnostics"]
        diags[0]["status"] = "PASS"
        diags[0]["judgment_completed"] = True
        diags[0]["unknown_reason"] = None
        diags[0]["evidence_refs"] = [{"scenario_id": "s1", "kind": "state", "record": "lean-assertion-trace"}]
        if calls == 1:
            diags[1]["status"] = "UNKNOWN"
            diags[1]["unknown_reason"] = "insufficient_evidence"
        else:
            # Last repeat erroneously drops case-2 from diagnostics
            results[0]["diagnostics"] = [diags[0]]
        return results, {"decided": 1}

    monkeypatch.setattr(recovery, "recover", fake_recover)
    plan = lean_dispatch.Plan(task="T001", buckets={"state": ["a1"]})
    out, rep = asyncio.run(lean_dispatch.run_plan(
        plan=plan,
        results=seed_results,
        specification={"detailed_rubrics": {"rubrics": []}},
        criteria=criteria,
        source="/tmp",
        entry="index.html",
        task_prompt="demo",
        model_call=None,
        harness_id="deepseek-api+m1",
        repeats=2,
    ))
    diags = out[0]["diagnostics"]
    assert len(diags) == 2
    by_case = {d["case_id"]: d for d in diags}
    assert by_case["case-1"]["status"] == "PASS"
    assert by_case["case-2"]["status"] == "UNKNOWN"
    assert by_case["case-2"]["judgment_completed"] is False
    # Parent must NOT pass when case-2 is still UNKNOWN (no denominator shrinking)
    assert out[0]["passed"] is False
    ch = rep["channels"][0]
    assert "a1/case-1" in ch["fused_cases"]
    assert "a1/case-2" in ch["fused_cases"]
