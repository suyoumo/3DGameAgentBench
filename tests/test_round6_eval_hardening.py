"""Regression tests for Round 6 evaluation hardening, accuracy, fingerprint, and step-jump contract."""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from app.services import deepseek_judge, evidence_contract, scene_repeat
from app.services.judge_provenance import verify_invocation
from app.services.lean_assertion import agent_loop, recovery, state_pass
from app.services.scoring import JudgeUnmeasurable


# ---------------------------------------------------------------------------
# 1. Unified evaluator fingerprint includes all lean_assertion modules
# ---------------------------------------------------------------------------


def test_evidence_contract_evaluator_files_include_lean_assertion_channels():
    files = set(evidence_contract.EVALUATOR_FILES)
    expected = {
        "app/services/lean_assertion/agent_loop.py",
        "app/services/lean_assertion/recovery.py",
        "app/services/lean_assertion/visual.py",
        "app/services/lean_assertion/state_pass.py",
        "app/services/lean_assertion/stepped_clock.js",
    }
    assert expected <= files
    # Every listed file must exist on disk and have no duplicates.
    assert len(evidence_contract.EVALUATOR_FILES) == len(files)
    for rel in evidence_contract.EVALUATOR_FILES:
        assert (evidence_contract.REPOSITORY / rel).is_file(), f"missing fingerprinted file: {rel}"


# ---------------------------------------------------------------------------
# 2. scene_repeat._repeat_rows handles isolated host_validation_rejected check on attempt 1
# ---------------------------------------------------------------------------


def test_repeat_rows_downgrades_first_valid_for_isolated_host_validation_rejected_check():
    checks = [
        {
            "atom_id": "A1",
            "case_id": "c1",
            "status": "UNKNOWN",
            "judgment_completed": False,
            "unknown_reason": "host_validation_rejected",
        },
        {
            "atom_id": "A1",
            "case_id": "c1",
            "status": "PASS",
            "judgment_completed": True,
        },
    ]
    attempts = [
        {"accepted_attempt": 1, "first_valid": True},
        {"accepted_attempt": 1, "first_valid": True},
    ]
    rows = scene_repeat._repeat_rows(checks, attempts)
    assert rows[0]["judgment_completed"] is False
    assert rows[0]["first_attempt"] == {"valid": False}
    assert rows[1]["judgment_completed"] is True
    assert rows[1]["first_attempt"] == {"valid": True, "verdict": "PASS"}


# ---------------------------------------------------------------------------
# 4. Multi-provider temperature, lean-judge stepdown guard, and static_prefix caching
# ---------------------------------------------------------------------------


def test_kimi_and_minimax_temperature_guards(monkeypatch):
    monkeypatch.delenv("JUDGE_TEMPERATURE", raising=False)
    assert deepseek_judge.judge_temperature("kimi-for-coding") == 1.0
    assert deepseek_judge.judge_temperature("k3.1-pro-highspeed") == 1.0
    assert deepseek_judge.judge_temperature("k3.1-pro") == 1.0
    assert deepseek_judge.judge_temperature("MiniMax-M3.1-Flash") == pytest.approx(0.01)

    monkeypatch.setenv("JUDGE_TEMPERATURE", "0")
    assert deepseek_judge.judge_temperature("k3.1-pro-highspeed") == 1.0
    assert deepseek_judge.judge_temperature("MiniMax-M3.1-Flash") == pytest.approx(0.01)

    monkeypatch.setenv("JUDGE_TEMPERATURE", "0.3")
    assert deepseek_judge.judge_temperature("MiniMax-M3.1-Flash") == pytest.approx(0.3)


class _FakeHTTPResp:
    def __init__(self, body: dict):
        self._raw = json.dumps(body).encode("utf-8")
        self.status = 200
        self.headers = {"content-type": "application/json"}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_lean_judge_call_never_steps_down_effort_on_truncation(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.stepfun.com/step_plan/v1")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "openai")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_TRUNCATION_EFFORT_STEPDOWN", "true")

    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(json.loads(req.data.decode("utf-8")))
        return _FakeHTTPResp({
            "model": "step-5-preview",
            "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
            "usage": {"completion_tokens": 64000},
        })

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(JudgeUnmeasurable, match="token limit"):
        deepseek_judge.invoke_deepseek_json(
            tmp_path, "judge visual frame", "lean-judge-abc123", "step-5-preview", 30, [],
        )
    assert len(calls) == 1


def test_static_prefix_prompt_caching_passes_provenance_verification(tmp_path, monkeypatch):
    monkeypatch.setenv("JUDGE_API_KEY", "test-key")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://api.minimax.cn/anthropic")
    monkeypatch.setenv("JUDGE_API_PROTOCOL", "anthropic")
    monkeypatch.setenv("JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("JUDGE_USE_CURL", "0")
    monkeypatch.setenv("ARENA_JUDGE_PROMPT_CACHE", "true")

    seen = []

    def fake_urlopen(req, timeout=None):
        seen.append(json.loads(req.data.decode("utf-8")))
        return _FakeHTTPResp({
            "type": "message",
            "role": "assistant",
            "model": "MiniMax-M3.1-Flash",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": '{"status":"PASS"}'}],
            "usage": {"input_tokens": 100, "output_tokens": 10},
        })

    monkeypatch.setattr(deepseek_judge.urllib.request, "urlopen", fake_urlopen)
    static_block = "SOURCE_BUNDLE:\n" + ("const x = 1;\n" * 220)
    dynamic_block = "\nEVALUATE ROUND 2"
    res = deepseek_judge.invoke_deepseek_json(
        tmp_path, dynamic_block, "plan", "MiniMax-M3.1-Flash", 30, [],
        static_prefix=static_block,
    )
    assert res == {"status": "PASS"}
    blocks = seen[0]["messages"][0]["content"]
    assert len(blocks) == 2
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in blocks[1]
    verify_invocation(tmp_path / res.invocation_path)


# ---------------------------------------------------------------------------
# 5. PREDICATE_JS read-only Proxy & nested missing field guard
# ---------------------------------------------------------------------------


def test_assert_status_refuses_false_fail_on_nested_missing_paths():
    status, reason = agent_loop.assert_status(
        evaluation={"ok": True, "truthy": False, "type": "boolean", "missing_paths": ["player.hp"]},
        absent=[],
        vacuity=None,
        trigger_required=True,
        fields=["player"],
        expr="S.player.hp > 0",
        input_performed=True,
        goal_reached=True,
    )
    assert status == "UNKNOWN"
    assert reason == "nested_state_field_missing: player.hp"


def test_predicate_js_blocks_mutation_and_records_missing_nested_paths_in_node():
    # Execute PREDICATE_JS directly in Node.js (zero Playwright dependency) to verify JS semantics.
    js_runner = (
        "const fn = " + agent_loop.PREDICATE_JS + ";\n"
        "globalThis.window = {__arena_state: {phase: 'ready', player: {health: 100}}};\n"
        "const r1 = fn(\"S.phase = 'battle'\");\n"
        "const r2 = fn('S.player.hp > 0');\n"
        "const r3 = fn('S.player.health === 100');\n"
        "console.log(JSON.stringify({r1, r2, r3, phase: window.__arena_state.phase}));\n"
    )
    out = subprocess.check_output(["node", "-e", js_runner], text=True)
    data = json.loads(out)
    assert data["r1"]["ok"] is False
    assert "mutate" in data["r1"]["err"]
    assert data["phase"] == "ready"
    assert data["r2"]["ok"] is True
    assert data["r2"]["truthy"] is False
    assert "player.hp" in data["r2"]["missing_paths"]
    assert data["r3"]["ok"] is True
    assert data["r3"]["truthy"] is True
    assert data["r3"]["missing_paths"] == []


# ---------------------------------------------------------------------------
# 6. state_pass start_keys + wait consumed count fix
# ---------------------------------------------------------------------------


def test_state_pass_wait_after_start_key_is_counted_in_steps_already_run():
    class FakePage:
        def __init__(self):
            self.stepped = []
            self.keys = []
            self.started = False
            self.keyboard = self

        async def down(self, key):
            self.keys.append(("down", key))
            if key == "Enter":
                self.started = True

        async def up(self, key):
            self.keys.append(("up", key))

        async def goto(self, url, wait_until="load", timeout=30000):
            return None

        async def evaluate(self, script, arg=None):
            if "window.__step(" in script:
                n = int(script.split("window.__step(")[1].split(")")[0])
                self.stepped.append(n)
                return None
            if script == state_pass.SNAPSHOT_JS:
                return {"phase": "playing" if self.started else "title"}
            if isinstance(arg, list) and arg:
                expr = arg[0]
                if expr == "S.phase === 'playing'":
                    return {"ok": True, "v": self.started}
                if expr == "S.done === true":
                    return {"ok": True, "v": False}
            return {"ok": True, "v": True}

    page = FakePage()
    plan = {
        "precondition_js": "S.phase === 'playing'",
        "steps": [
            {"press": "Enter", "hold_frames": 2},
            {"wait": 60},
            {"press": "KeyW", "hold_frames": 5},
        ],
        "assert_js": "S.done === true",
    }
    record = asyncio.run(state_pass._run_plan(page, "http://127.0.0.1/game", plan))
    assert record["steps_already_run"] == 2
    # Wait of 60 must run ONCE (during start sequence), NOT twice.
    assert page.stepped.count(60) == 1


# ---------------------------------------------------------------------------
# 7. visual_candidates skips contracts that always require source/code
# ---------------------------------------------------------------------------


def test_visual_candidates_skips_source_required_atoms():
    spec = {
        "detailed_rubrics": {
            "rubrics": [{
                "criterion_id": "C1",
                "atoms": [
                    {
                        "id": "A_vis_only",
                        "contract": {"evidence": [{"kind": "image"}]},
                    },
                    {
                        "id": "A_vis_and_source",
                        "contract": {"evidence": [{"kind": "image"}, {"kind": "source"}]},
                    },
                    {
                        "id": "A_any_of_source",
                        "contract": {
                            "evidence": [{"kind": "image"}],
                            "evidence_any_of": [[{"kind": "source"}], [{"kind": "code"}]],
                        },
                    },
                ],
            }]
        }
    }
    ids = recovery._visual_contract_atom_ids(spec)
    assert ids == {"A_vis_only"}
