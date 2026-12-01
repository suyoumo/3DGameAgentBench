"""Regression tests for P9 dual-auditor accuracy & solidity fixes."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.services import deepseek_judge, model_call_retry
from app.services.lean_assertion import agent_loop, recovery
from app.services.scoring import JudgeUnmeasurable
from scripts import run_final_only_shards


# ---------------------------------------------------------------------------
# 1. LEDGER_KIND includes "hud" -> "screenshot"
# ---------------------------------------------------------------------------

def test_hud_evidence_kind_maps_to_screenshot_and_passes_citations(tmp_path):
    assert agent_loop.LEDGER_KIND["hud"] == "screenshot"
    shot = tmp_path / "hud.png"
    shot.write_bytes(b"fake-png-bytes")
    atom = {
        "id": "A_HUD",
        "contract": {"evidence": [{"kind": "hud", "requirement": "HUD shows score"}]},
    }
    ledger = agent_loop.Ledger()
    entry = ledger.add("screenshot", 10, str(shot))
    res = agent_loop.check_citations(ledger, [entry.id], atom=atom)
    assert res["ok"] is True, res


# ---------------------------------------------------------------------------
# 2. merge() falls back to frozen spec contract when diagnostic omits it
# ---------------------------------------------------------------------------

def test_merge_falls_back_to_frozen_contract_for_unplannable_or_blocked():
    contract = {
        "evidence": [{"kind": "event", "requirement": "collision logged"}],
        "evidence_any_of": [
            [{"kind": "state", "requirement": "state reflects hit"}],
            [{"kind": "image", "requirement": "hit flash visible"}],
        ],
    }
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "original_text": "Parent rubric text",
                "atoms": [{
                    "id": "A1",
                    "description": "Hit registers",
                    "contract": contract,
                }],
            }]
        }
    }
    results = [{
        "criterion_id": "C1",
        "status": "UNKNOWN",
        "diagnostics": [{
            "id": "A1/case1",
            "atom_id": "A1",
            "case_id": "case1",
            "status": "UNKNOWN",
            "failure_category": "unplannable",
            # Deliberately omit "contract" as older diagnostics did
        }],
    }]
    recovered = {
        "A1": {
            "status": "PASS",
            "reasoning": "Verified via state",
            "evaluator_route": "lean_state_agent",
            "evidence_route": 0,
            "evidence_refs": [{"kind": "state", "record": "E1"}],
        }
    }
    merged, notes = recovery.merge(
        results, recovered, criteria=[{"id": "C1", "description": "Parent rubric text"}], specification=spec
    )
    assert notes.get("C1") == ["A1"]
    diag = merged[0]["diagnostics"][0]
    assert diag["status"] == "PASS"
    assert diag["contract"] == contract


# ---------------------------------------------------------------------------
# 3. atoms_for populates check and parent_text on frozen v5 atoms
# ---------------------------------------------------------------------------

def test_atoms_for_populates_check_and_parent_text():
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "original_text": "Player can jump over obstacles",
                "atoms": [{
                    "id": "A1",
                    "description": "Pressing Space makes player jump",
                    "contract": {"when": "on ground", "do": "press Space", "expected": "y increases"},
                }],
            }]
        }
    }
    atoms = recovery.atoms_for(spec, ["A1"])
    assert len(atoms) == 1
    assert atoms[0]["check"]
    assert "Space" in atoms[0]["check"] or "y increases" in atoms[0]["check"]
    assert atoms[0]["parent_text"] == "Player can jump over obstacles"


# ---------------------------------------------------------------------------
# 4. _mergeable_atom_ids allows dependent scenarios when prerequisites PASSED
# ---------------------------------------------------------------------------

def test_mergeable_allows_passed_prerequisites_and_blocks_failed():
    results = [{
        "criterion_id": "C1",
        "status": "UNKNOWN",
        "diagnostics": [
            {
                "id": "A_OK/c1",
                "atom_id": "A_OK",
                "case_id": "c1",
                "status": "UNKNOWN",
                "failure_category": "insufficient_evidence",
                "score_status": "UNKNOWN",
                "score_exclusion_reason": None,
                "prerequisite_cases": [{"id": "P1/c1", "status": "PASS"}],
            },
            {
                "id": "A_BLOCKED/c1",
                "atom_id": "A_BLOCKED",
                "case_id": "c1",
                "status": "UNKNOWN",
                "failure_category": "insufficient_evidence",
                "score_status": "UNKNOWN",
                "score_exclusion_reason": None,
                "prerequisite_cases": [{"id": "P1/c1", "status": "FAIL"}],
            },
            {
                "id": "A_EXCLUDED/c1",
                "atom_id": "A_EXCLUDED",
                "case_id": "c1",
                "status": "UNKNOWN",
                "failure_category": "insufficient_evidence",
                "score_exclusion_reason": "unmet_prerequisite",
            },
        ],
    }]
    mergeable = recovery._mergeable_atom_ids(results)
    assert "A_OK" in mergeable
    assert "A_BLOCKED" not in mergeable
    assert "A_EXCLUDED" not in mergeable


# ---------------------------------------------------------------------------
# 5. f3_candidates excludes atoms requiring source/code evidence
# ---------------------------------------------------------------------------

def test_f3_candidates_excludes_source_evidence():
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "original_text": "Visual + source check",
                "atoms": [
                    {
                        "id": "A_IMG_ONLY",
                        "description": "Image only",
                        "contract": {"evidence": [{"kind": "image"}]},
                    },
                    {
                        "id": "A_IMG_SRC",
                        "description": "Image and source",
                        "contract": {"evidence": [{"kind": "image"}, {"kind": "source"}]},
                    },
                ],
            }]
        }
    }
    results = [{
        "criterion_id": "C1",
        "status": "UNKNOWN",
        "diagnostics": [
            {"id": "A_IMG_ONLY/c1", "atom_id": "A_IMG_ONLY", "case_id": "c1",
             "status": "UNKNOWN", "failure_category": "insufficient_evidence"},
            {"id": "A_IMG_SRC/c1", "atom_id": "A_IMG_SRC", "case_id": "c1",
             "status": "UNKNOWN", "failure_category": "insufficient_evidence"},
        ],
    }]
    cands = recovery.f3_candidates(spec, results)
    cand_ids = [aid for _, aid, _, _, _ in cands]
    assert "A_IMG_ONLY" in cand_ids
    assert "A_IMG_SRC" not in cand_ids


# ---------------------------------------------------------------------------
# 6. P8-1 truncation stepdown retry failure does not corrupt invocation_1
# ---------------------------------------------------------------------------

class _FakeHTTPResponse:
    def __init__(self, body: dict, status: int = 200):
        self._raw = json.dumps(body).encode("utf-8")
        self.status = status
        self.headers = {"content-type": "application/json"}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_truncation_stepdown_retry_failure_preserves_first_invocation_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-secret-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")

    calls = 0

    def fake_urlopen(req, timeout=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _FakeHTTPResponse({
                "model": "step-5-preview",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            })
        raise RuntimeError("synthetic network drop on retry")

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(RuntimeError, match="synthetic network drop"):
        deepseek_judge.invoke_deepseek_json(
            tmp_path, "evaluate", "plan", "step-5-preview", 30, [],
        )

    inv_dirs = list((tmp_path / "invocations").iterdir())
    assert len(inv_dirs) == 2
    procs = [json.loads((d / "process.json").read_text()) for d in inv_dirs]
    by_effort = {p["reasoning_effort"]: p for p in procs}
    p1 = by_effort["high"]
    p2 = by_effort["medium"]
    assert p1["error_kind"] == "truncated"
    assert "retrying with reasoning_effort=medium" in p1["error"]
    assert "synthetic network drop" not in p1["error"]
    assert "synthetic network drop" in p2["error"]


# ---------------------------------------------------------------------------
# 7. model_call_retry rejects non-dict retries argument immediately
# ---------------------------------------------------------------------------

def test_call_with_retry_rejects_int_retries():
    async def dummy(*_a, **_kw):
        return {}

    with pytest.raises(TypeError, match="retries must be a dict or None"):
        asyncio.run(model_call_retry.call_with_retry(
            dummy, Path("."), "prompt", "call", "h", 10, retries=2
        ))


# ---------------------------------------------------------------------------
# 8. run_final_only_shards report_path & QUOTA_MARKERS
# ---------------------------------------------------------------------------

def test_run_final_only_shards_report_path_replaces_dots_and_narrow_quota(tmp_path):
    shard = tmp_path / "parent_shard_C1.2"
    p = run_final_only_shards.report_path(shard, provider="mm")
    assert p == shard / "report_mm" / "parent_shard_C1_2_mm.json"

    benign = "The player must meet the harvest quota of 10 wheat before sunset."
    assert not any(m in benign.lower() for m in run_final_only_shards.QUOTA_MARKERS)

    real_quota = "HTTP 429: insufficient_quota or quota exceeded for this key"
    assert any(m in real_quota.lower() for m in run_final_only_shards.QUOTA_MARKERS)


# ---------------------------------------------------------------------------
# 9. scene_harness.py no longer passes retries=2 in lean_model_call
# ---------------------------------------------------------------------------

def test_scene_harness_does_not_pass_int_retries_to_call_with_retry():
    repo_root = Path(__file__).resolve().parents[1]
    src = (repo_root / "app" / "services" / "scene_harness.py").read_text(encoding="utf-8")
    assert "retries=2" not in src


# ---------------------------------------------------------------------------
# 10. execute_plan handles tuple returns from unbound_cases when blocked-adapter exists
# ---------------------------------------------------------------------------

def test_execute_plan_filters_tuple_unbound_cases_against_blocked_adapter(tmp_path):
    from app.services.scene_harness import Plan, execute_plan

    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "atoms": [
                    {"id": "A1", "contract": {"evidence": [{"kind": "state"}], "cases": [{"case_id": "default", "text": "a1"}]}},
                    {"id": "A2", "contract": {"evidence": [{"kind": "state"}], "cases": [{"case_id": "default", "text": "a2"}]}},
                ],
            }]
        }
    }
    work = tmp_path / "attempt"
    work.mkdir()
    (work / "request.json").write_text(json.dumps({
        "atomic_cases": [
            {"atom_id": "A1", "case_id": "case-1"},
            {"atom_id": "A2", "case_id": "case-1"},
        ],
        "rubric_specification": spec,
    }), encoding="utf-8")
    (work / "blocked-adapter.json").write_text(json.dumps({
        "cause": "evaluator_error",
        "cases": [{"atom_id": "A2", "case_id": "case-1", "reason": "withheld"}],
    }), encoding="utf-8")
    plan = Plan.model_validate({
        "summary": "unit test plan",
        "scenarios": [],
        "insertions": [],
        "unplannable": [{"atom_id": "A1", "case_id": "case-1", "reason": "infeasible"}],
    })
    # Must NOT raise AttributeError: 'tuple' object has no attribute 'get'
    runtime = asyncio.run(execute_plan(tmp_path, "index.html", plan, work, record_video=False))
    assert runtime == []

