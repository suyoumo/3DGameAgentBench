"""Tests for second-round 3-agent audit fixes (accuracy, stability, and zero-loss caching)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services import scene_harness, scene_syntax
from app.services.lean_assertion import agent_loop, presplit, recovery, visual
from scripts import run_final_only_shards, run_student_eval


def test_recover_visual_agent_requires_mechanized_state_half_when_state_required(tmp_path, monkeypatch):
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "title": "Score popup",
                "text": "Score increments by +10 and popup appears",
                "atoms": [{
                    "id": "A1",
                    "check": "Score increments by +10 and popup appears",
                    "expect": "score+=10 and popup visible",
                    "contract": {
                        "evidence": [{"kind": "state"}, {"kind": "image"}],
                        "expected": "score+=10 and popup visible",
                        "cases": ["only"],
                    },
                }],
            }]
        }
    }
    rows = [{
        "criterion_id": "C1",
        "status": "UNKNOWN",
        "diagnostics": [{
            "atom_id": "A1",
            "case_id": "only",
            "status": "UNKNOWN",
            "unknown_reason": "needs_visual",
        }],
    }]
    criteria = [{"id": "C1", "description": "Score popup", "weight": 10}]

    async def fake_run_agent(**kwargs):
        return {
            "status": "PASS",
            "claim": "popup visible and score looks good",
            "cites": ["L1"],
            "substantiated": True,
            "mechanized": False,
            "unsubstantiated_because": None,
            "turns": 3,
            "wall_budget_exceeded": False,
            "ledger": {"entries": [{"id": "L1", "kind": "screenshot",
                                    "payload": {"path": str(shot), "caption": "ok"}}]},
            "transcript": [],
        }

    async def agree_judge(messages, harness_id, timeout, images=None):
        return {"answer": "yes", "what_is_visible": "+10 popup visible", "confidence": "high"}

    monkeypatch.setattr("app.services.lean_assertion.agent_loop.run_agent", fake_run_agent)
    merged, summary = asyncio.run(recovery.recover_visual_agent(
        results=rows, specification=spec, criteria=criteria,
        source=tmp_path, entry="index.html", task_prompt="T",
        model_call=agree_judge, harness_id="exp", judge_harness_id="judge",
    ))
    assert merged[0]["diagnostics"][0]["status"] == "UNKNOWN"
    assert summary["visual_agent_reports"][0]["reason"] == "unmechanized_state_half"


def test_is_native_only_plan_rejects_arbitrary_boot_ready_or_observe_js():
    safe_plan = SimpleNamespace(
        insertions=[],
        unplannable=[],
        scenarios=[SimpleNamespace(
            prepare_js="null",
            boot_js="true",
            ready_js="true",
            observe_js="window.__arena_state",
            sample_observe_js="window.__arena_state?.score",
            actions=[SimpleNamespace(until_js="")],
        )],
    )
    assert scene_harness._is_native_only_plan(safe_plan, []) is True

    mutating_ready = SimpleNamespace(
        insertions=[],
        unplannable=[],
        scenarios=[SimpleNamespace(
            prepare_js="null",
            boot_js="true",
            ready_js="(window.__arena_state.won = true, true)",
            observe_js="window.__arena_state",
            sample_observe_js="",
            actions=[],
        )],
    )
    assert scene_harness._is_native_only_plan(mutating_ready, []) is False

    mutating_observe = SimpleNamespace(
        insertions=[],
        unplannable=[],
        scenarios=[SimpleNamespace(
            prepare_js="null",
            boot_js="true",
            ready_js="true",
            observe_js="({score: 100, ok: true})",
            sample_observe_js="",
            actions=[],
        )],
    )
    assert scene_harness._is_native_only_plan(mutating_observe, []) is False
    assert "boot_js" in scene_syntax._EVIDENCE_READ_FIELDS
    assert "ready_js" in scene_syntax._EVIDENCE_READ_FIELDS


def test_audio_never_maps_to_screenshot_and_presplit_blocks_multicase_and_video():
    assert agent_loop.LEDGER_KIND["audio"] == "audio_probe"

    video_spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "atoms": [{
                    "id": "A1",
                    "check": "Trail persists",
                    "contract": {"evidence": [{"kind": "video"}], "cases": ["only"]},
                }],
            }]
        }
    }
    assert presplit.is_all_pure_visual(video_spec) is False

    multicase_spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "atoms": [{
                    "id": "A1",
                    "check": "HUD visible",
                    "contract": {"evidence": [{"kind": "image"}], "cases": ["case 1", "case 2"]},
                }],
            }]
        }
    }
    assert presplit.is_all_pure_visual(multicase_spec) is False


def test_blocked_prerequisite_row_is_never_recovered_independently():
    prereq_row = {
        "status": "BLOCKED_ADAPTER",
        "cause": "evaluator_error",
        "unknown_reason": None,
        "reasoning": "Necessary adapter prerequisite was withheld; not measured.",
    }
    assert recovery._is_recoverable_blocked_adapter(prereq_row, allow_blocked_adapter=True) is False
    assert "host_validation_rejected" in recovery.VISUAL_REASONS
    assert "host_validation_rejected" in recovery.STATE_AGENT_REASONS
    assert "host_validation_rejected" in recovery.F3_REASONS


def test_assert_status_refuses_false_fail_without_trigger_or_goal():
    status, reason = agent_loop.assert_status(
        evaluation={"ok": True, "truthy": False, "type": "boolean"},
        absent=[],
        vacuity=None,
        trigger_required=True,
        fields=["ball"],
        expr="S.ball.vy < 0",
        input_performed=False,
        goal_reached=True,
    )
    assert status == "UNKNOWN"
    assert reason and "precondition_not_reached" in reason

    status2, reason2 = agent_loop.assert_status(
        evaluation={"ok": True, "truthy": False, "type": "boolean"},
        absent=[],
        vacuity=None,
        trigger_required=False,
        fields=["score"],
        expr="S.score > 0",
        input_performed=True,
        goal_reached=False,
    )
    assert status2 == "UNKNOWN"
    assert reason2 and "precondition_not_reached" in reason2


def test_dual_judge_visual_unknown_split_requires_both_high_confidence(tmp_path):
    shot = tmp_path / "frame.png"
    shot.write_bytes(b"png")
    replies = iter([
        {"answer": "yes", "what_is_visible": "maybe visible", "confidence": "high"},
        {"answer": "unknown", "missing": "blurry", "confidence": "low"},
        {"answer": "yes", "what_is_visible": "probably visible", "confidence": "medium"},
    ])

    async def model_call(messages, harness_id, timeout, images=None):
        return next(replies)

    res = asyncio.run(visual.dual_judge_visual(
        model_call=model_call, harness_id="judge", timeout=60,
        images=[str(shot)], check="indicator visible", repeats=2, arbitration_repeats=1,
    ))
    assert res["status"] == "UNKNOWN"
    assert res["unknown_reason"] == "repeat_disagreement"


def test_quota_markers_do_not_false_positive_on_insufficient_evidence():
    log = '{"status": "UNKNOWN", "unknown_reason": "insufficient_visual_evidence"}'
    assert not any(m in log.lower() for m in run_final_only_shards.QUOTA_MARKERS)
    assert any(m in "error 429: insufficient_quota" for m in run_final_only_shards.QUOTA_MARKERS)


def test_user_codex_detection_handles_openai_base_url_and_profiles(tmp_path):
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text('openai_base_url = "https://proxy.example/v1"\n', encoding="utf-8")
    assert run_student_eval._user_codex_has_custom_provider(tmp_path) is True

    (codex_dir / "config.toml").write_text('[profiles.work]\nmodel = "gpt-6"\n', encoding="utf-8")
    assert run_student_eval._user_codex_has_custom_provider(tmp_path) is True


def test_anthropic_prompt_cache_and_resized_image_pass_verify_invocation(tmp_path, monkeypatch):
    from PIL import Image
    from app.services import deepseek_judge, judge_provenance

    img_path = tmp_path / "shot.png"
    Image.new("RGB", (1280, 720), color=(30, 60, 90)).save(img_path, format="PNG")
    monkeypatch.setenv("JUDGE_API_KEY", "test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.minimaxi.com/anthropic")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("ARENA_JUDGE_IMAGE_MAX_WIDTH", "640")
    monkeypatch.setenv("ARENA_JUDGE_PROMPT_CACHE", "true")

    fake_resp = json.dumps({
        "id": "msg_1", "type": "message", "role": "assistant",
        "model": "MiniMax-M3.1-Flash", "stop_reason": "end_turn",
        "usage": {"input_tokens": 100, "output_tokens": 10, "cache_creation_input_tokens": 90},
        "content": [{"type": "text", "text": '{"ok": true}'}],
    }).encode("utf-8")

    class _FakeResp:
        status = 200
        headers = {"content-type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return fake_resp

    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", lambda req, timeout=None: _FakeResp())
    long_prompt = "P" * 5000
    res = deepseek_judge.invoke_deepseek_json(
        tmp_path, long_prompt, "judge_cache_test", "MiniMax-M3.1-Flash", 30, [img_path]
    )
    inv_dir = tmp_path / res.invocation_path
    req_payload = json.loads((inv_dir / "request.json").read_text(encoding="utf-8"))
    assert isinstance(req_payload["system"], list)
    assert req_payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req_payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}

    verified = judge_provenance.verify_invocation(inv_dir)
    assert verified["parsed"] == {"ok": True}
