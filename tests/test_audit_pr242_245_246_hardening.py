"""Regression tests for adversarial audit of PRs #242, #245, and #246."""
from __future__ import annotations

import pytest

from app.services import evidence_contract
from app.services.lean_assertion import agent_loop


# ---------------------------------------------------------------------------
# P0-1: Hooked runs cannot enter admission_status="accepted" / formal_ranking,
#       and precondition_hook does not count as native player input.
# ---------------------------------------------------------------------------

def test_precondition_hook_does_not_count_as_native_input():
    ledger = agent_loop.Ledger()
    ledger.add("action", 30, {"precondition_hook": True, "ok": True, "js": "startNight()", "frames": 30})
    assert agent_loop._input_performed(ledger) is False

    # Zero-input steer (no keys/click/mouse) also does not count as player input
    ledger.add("action", 60, {"steer": "idle", "stopped": True, "frames_stepped": 30, "key_sequence": [[]]})
    assert agent_loop._input_performed(ledger) is False

    # Steer with real key input counts
    ledger.add("action", 90, {"steer": "move", "stopped": True, "frames_stepped": 30, "key_sequence": [["w"]]})
    assert agent_loop._input_performed(ledger) is True


def test_evidence_contract_rejects_accepted_injected_evidence():
    contract = {
        "contract_version": evidence_contract.CONTRACT_VERSION,
        "protocol_version": evidence_contract.PROTOCOL_VERSION,
        "evaluation_mode": "scene",
        "evidence_method": "lean_channel",
        "evidence_protocol": "scene_harness/lean_channel-v1",
        "judge_harness": "h",
        "judge_model": "gpt-5.4",
        "reasoning_effort": "xhigh",
        "spec_sha256": "a" * 64,
        "source_sha256": "b" * 64,
        "plan_sha256": None,
        "runtime_sha256": None,
        "evidence_refs": [{"kind": "image", "record": "combined-log"}],
        "observed_verdict": "PASS",
        "execution_status": "completed",
        "coverage": 1.0,
        "admission_status": "accepted",
        "unknown_reason": None,
        "evaluator_code_sha256": "e" * 64,
        "reviewed_at": "2026-12-03T00:00:00+00:00",
        "dimension": "visual",
        "required_evidence": ["image"],
        "common_evidence": ["image"],
        "alternative_evidence": [],
        "selected_evidence_route": None,
        "injected": True,
    }
    with pytest.raises(ValueError, match="injected/hooked evidence is diagnostic"):
        evidence_contract.validate_evidence_contract(
            contract, expected_protocol=evidence_contract.PROTOCOL_VERSION
        )

    # Diagnostic admission is valid for injected evidence
    contract["admission_status"] = "diagnostic"
    evidence_contract.validate_evidence_contract(
        contract, expected_protocol=evidence_contract.PROTOCOL_VERSION
    )


# ---------------------------------------------------------------------------
# P0-3: FSM steer control_js rejects page-global escape tokens
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_js", [
    "window.__arena_state.phase = 'match_over'; return 'STOP';",
    "globalThis.__arena_state.score = 999; return 'STOP';",
    "document.querySelector('canvas').remove(); return 'STOP';",
    "return Function('return this')().window;",
    "eval('1+1'); return [];",
    "S.constructor.constructor('return window')(); return [];",
])
def test_steer_control_js_rejects_global_escape(bad_js):
    err = agent_loop._check_steer_control_js(bad_js)
    assert err is not None


def test_steer_control_js_allows_pure_s_and_mem_fsm():
    good_js = (
        "if (S.phase === 'match_over') return 'STOP'; "
        "mem.tick = (mem.tick || 0) + 1; "
        "return S.ball.x < S.player.x ? ['a'] : ['d'];"
    )
    assert agent_loop._check_steer_control_js(good_js) is None


# ---------------------------------------------------------------------------
# P1-1: _inject_closure_bridge_html skips shaders/importmaps & handles comments/params
# ---------------------------------------------------------------------------

def test_inject_closure_bridge_skips_shaders_and_importmaps_and_handles_iife_comments():
    html = (
        "<!doctype html><html><body>"
        "<script type='x-shader/x-vertex'>" + ("// " + "a" * 500 + "\n") + "</script>"
        "<script type='importmap'>{\"imports\":{\"three\":\"./three.js\"}}</script>"
        "<script>(function(THREE){\nfunction startNight(){}\n})(window.THREE); // end\n</script>"
        "</body></html>"
    )
    patched, fns = agent_loop._inject_closure_bridge_html(html)
    assert "startNight" in fns
    # Shader and importmap remain untouched
    assert "<script type='x-shader/x-vertex'>// " + "a" * 500 + "\n</script>" in patched
    assert "<script type='importmap'>{\"imports\":{\"three\":\"./three.js\"}}</script>" in patched
    # Bridge injected INSIDE the parameterized IIFE before `})(window.THREE)`
    bridge_pos = patched.index("window.__eval_bridge")
    iife_close_pos = patched.index("})(window.THREE)")
    assert bridge_pos < iife_close_pos


# ---------------------------------------------------------------------------
# P1-2: _hybrid_shots_coherent catches steer, precondition_hook, mouse, step_until
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("action_payload", [
    {"steer": "nav", "frames_stepped": 20},
    {"precondition_hook": True, "ok": True, "frames": 20},
    {"mouse": {"dx": 10, "dy": 0}},
    {"step_until": "S.phase === 'go'", "frames_stepped": 20},
])
def test_hybrid_shots_coherent_rejects_intervening_steer_or_hook(action_payload):
    ledger = agent_loop.Ledger()
    pre_shot = ledger.add("screenshot", 10, {"path": "/tmp/pre.png"})
    ledger.add("action", 30, action_payload)
    # Assert at frame 30 with screenshot at frame 10 -> intervening action at 30 must break coherence
    assert agent_loop._hybrid_shots_coherent(ledger, 30, [pre_shot]) is False


# ---------------------------------------------------------------------------
# P1-3 & P2-8: Motion multiframe guard uses word boundaries (no false positives on "after"/"rocket")
# ---------------------------------------------------------------------------

def test_motion_multiframe_word_boundaries():
    assert agent_loop._needs_multiframe_evidence({"check": "After clicking Start, the title disappears"}) is False
    assert agent_loop._needs_multiframe_evidence({"check": "The rocket mesh is red"}) is False
    assert agent_loop._needs_multiframe_evidence({"check": "Flag shows continuous fluttering animation"}) is True
    assert agent_loop._needs_multiframe_evidence({"check": "旗帜在风中飘动"}) is True
