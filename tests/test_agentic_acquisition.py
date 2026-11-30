import hashlib
import tempfile
from pathlib import Path

import pytest

from app.services.agentic_acquisition import (
    EvidenceContract,
    Trace,
    goal_for_atom,
    validate_trace,
)


def contract(**overrides):
    values = dict(atom_id="C1.a1", property="dash distance", observable="x displacement")
    values.update(overrides)
    return EvidenceContract(**values)


def complete_trace():
    trace = Trace()
    trace.record_action({"kind": "press", "key": "Shift"}, at_ms=100)
    trace.record_frame("before_action", "/tmp/a.png", at_ms=90)
    trace.record_frame("after_action", "/tmp/b.png", at_ms=200)
    trace.record_state("before_action", {"x": 0}, at_ms=95)
    trace.record_state("after_action", {"x": 3}, at_ms=205)
    return trace



def _real_frame(ledger, tmp_path, label="a"):
    """Record a frame whose hash actually matches the bytes it names.

    The previous fixtures passed sha256="abc" with a path that did not exist. That made the whole
    ledger unverifiable while every test still passed -- exactly the gap `verify()` now closes.
    """
    import hashlib
    shot = tmp_path / f"{label}.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + label.encode())
    digest = hashlib.sha256(shot.read_bytes()).hexdigest()
    return ledger.record("frame", {"path": str(shot), "label": label}, frame=10, sha256=digest)


def _real_state(ledger, payload=None, frame=10):
    import hashlib
    import json as _json
    payload = payload if payload is not None else {"x": 1}
    canonical = _json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return ledger.record("state", payload, frame=frame, sha256=digest)


def test_a_full_trace_is_usable_for_judgment():
    result = validate_trace(contract(), complete_trace())
    assert result == {"verdict": "complete", "atom_id": "C1.a1", "missing": [],
                      "usable_for_judgment": True}


def test_a_missing_after_frame_blocks_judgment_with_a_named_reason():
    trace = complete_trace()
    trace.frames = [frame for frame in trace.frames if frame.label != "after_action"]
    result = validate_trace(contract(), trace)
    assert result["verdict"] == "missing_evidence" and result["missing"] == ["frame:after_action"]
    assert result["usable_for_judgment"] is False


def test_a_source_requirement_needs_a_cited_quote():
    result = validate_trace(contract(requires_source_quote=True), complete_trace())
    assert result["missing"] == ["source_quote"]


def test_the_agent_goal_states_the_evidence_it_must_leave_behind():
    goal = goal_for_atom(contract(requires_source_quote=True))
    assert goal["goal"]["property"] == "dash distance"
    assert goal["evidence_required"]["source_quote"] is True
    assert any("may not write evidence" in rule for rule in goal["rules"])


def test_evidence_out_of_order_is_not_usable():
    trace = complete_trace()
    trace.frames.reverse()
    result = validate_trace(contract(), trace)
    assert result["missing"] == ["frame_order"]


def test_a_trace_can_be_rebuilt_from_runtime_events(tmp_path):
    import json

    from app.services.agentic_acquisition import trace_from_attempt
    runtime = [{"id": "s1", "events": [
        {"stage": "original", "t_ms": 10, "state": {"x": 0}, "screenshot": "/tmp/0.png"},
        {"stage": "action", "t_ms": 20, "state": {"x": 3}, "screenshot": "/tmp/1.png"},
    ]}]
    (tmp_path / "runtime.json").write_text(json.dumps(runtime))
    trace = trace_from_attempt(tmp_path, "s1")
    assert [frame.label for frame in trace.frames] == ["before_action", "after_action"]
    assert [state.label for state in trace.states] == ["before_action", "after_action"]
    assert validate_trace(contract(), trace)["usable_for_judgment"] is True


def test_an_agent_claim_without_cites_is_unknown():
    from app.services.agentic_acquisition import Ledger, validate_submission
    result = validate_submission(contract(), Ledger(), {"status": "PASS", "claim": "looks good"})
    assert result == {"verdict": "unknown", "reason": "no_cites", "atom_id": "C1.a1"}


def test_a_forged_cite_is_unknown():
    from app.services.agentic_acquisition import Ledger, validate_submission
    result = validate_submission(contract(), Ledger(), {"cites": ["e99"]})
    assert result["reason"] == "unknown_cite:e99"


def test_a_frame_cite_without_a_hash_is_unknown():
    from app.services.agentic_acquisition import Ledger, validate_submission
    ledger = Ledger()
    frame = ledger.record("frame", {"path": "/tmp/a.png"}, frame=10)
    state = ledger.record("state", {"x": 1}, frame=10)
    result = validate_submission(contract(), ledger, {"cites": [frame, state]})
    assert result["reason"] == "frame_without_hash"


def test_a_state_only_claim_cannot_satisfy_an_image_atom():
    from app.services.agentic_acquisition import Ledger, validate_submission
    ledger = Ledger()
    state = ledger.record("state", {"x": 1}, frame=10)
    result = validate_submission(contract(), ledger, {"cites": [state]})
    assert result["reason"] == "no_frame_cite"


def test_a_complete_submission_is_ready_for_judgment_not_scored(tmp_path):
    from app.services.agentic_acquisition import Ledger, validate_submission
    ledger = Ledger()
    frame = _real_frame(ledger, tmp_path)
    state = _real_state(ledger)
    result = validate_submission(contract(), ledger, {"status": "FAIL", "cites": [frame, state]})
    assert result["verdict"] == "ready_for_judgment"
    assert "PASS" not in result and "FAIL" not in result


def test_a_replayed_ledger_validates_identically(tmp_path):
    from app.services.agentic_acquisition import Ledger, validate_submission
    ledger = Ledger()
    frame = _real_frame(ledger, tmp_path)
    state = _real_state(ledger)
    submission = {"cites": [frame, state]}
    first = validate_submission(contract(), ledger, submission)
    second = validate_submission(contract(), Ledger.load(ledger.dump()), submission)
    assert first == second


class ScriptedAgent:
    def __init__(self, actions):
        self.actions = list(actions)
        self.seen = []

    def next_action(self, observation):
        self.seen.append(observation)
        return self.actions.pop(0) if self.actions else {"primitive": "submit", "submission": {}}


class FakePrimitives:
    """Host-side primitives whose screenshots are real files with real hashes.

    They used to return sha256="hash-<label>" against a path that did not exist, which made every
    ledger in these tests unverifiable while the tests passed. `LedgerEntry.verify()` now
    recomputes the digest, so the fake has to produce content that survives it.
    """

    def __init__(self, shot_dir=None):
        self.steps = []
        self.keys_sent = []
        self.shots = []
        self.shot_dir = Path(shot_dir) if shot_dir else Path(tempfile.mkdtemp(prefix="acq-shots-"))

    def step(self, frames):
        self.steps.append(frames)
        return {"phase": "ready"}

    def keys(self, keys, frames):
        self.keys_sent.append((tuple(keys), frames))
        return {"rally_state": "Rally"}

    def screenshot(self, label):
        self.shots.append(label)
        shot = self.shot_dir / f"{label}.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + str(label).encode())
        return {"path": str(shot), "label": label,
                "sha256": hashlib.sha256(shot.read_bytes()).hexdigest()}

    def read(self, fields):
        return {field: 1 for field in fields}


def test_the_loop_reaches_a_submission_that_the_host_validates():
    from app.services.agentic_acquisition import run_loop
    agent = ScriptedAgent([
        {"primitive": "keys", "keys": ["k"], "frames": 10},
        {"primitive": "screenshot", "label": "rally"},
        {"primitive": "submit", "submission": {"cites": ["e1", "e2"]}},
    ])
    primitives = FakePrimitives()
    out = run_loop(agent, primitives, contract())
    assert out["rounds"] == 3 and out["frames_used"] == 10
    assert out["result"]["verdict"] == "ready_for_judgment"
    assert primitives.keys_sent == [(("k",), 10)]


def test_a_submission_without_cites_stays_unknown():
    from app.services.agentic_acquisition import run_loop
    agent = ScriptedAgent([{"primitive": "submit", "submission": {"status": "PASS"}}])
    out = run_loop(agent, FakePrimitives(), contract())
    assert out["result"]["reason"] == "no_cites"


def test_the_frame_budget_stops_the_loop():
    from app.services.agentic_acquisition import LoopBudget, run_loop
    agent = ScriptedAgent([{"primitive": "step", "frames": 5000}])
    out = run_loop(agent, FakePrimitives(), contract(), budget=LoopBudget(max_frames=1000))
    assert out["result"]["reason"] == "frame_budget_exceeded"


def test_the_round_budget_stops_the_loop():
    from app.services.agentic_acquisition import LoopBudget, run_loop
    agent = ScriptedAgent([{"primitive": "step", "frames": 1}] * 5)
    out = run_loop(agent, FakePrimitives(), contract(), budget=LoopBudget(max_rounds=2))
    assert out["result"]["reason"] == "round_budget_exceeded"


def test_an_unsupported_primitive_is_refused():
    import hashlib
    from app.services.agentic_acquisition import PrimitiveError, run_loop
    agent = ScriptedAgent([{"primitive": "eval_js", "code": "1+1"}])
    with pytest.raises(PrimitiveError, match="unsupported primitive"):
        run_loop(agent, FakePrimitives(), contract())


def test_playwright_primitives_capture_state_and_screenshots(tmp_path):
    import asyncio
    import hashlib
    from pathlib import Path
    from playwright.async_api import async_playwright
    from app.services.agentic_acquisition import PlaywrightPrimitives
    from app.services.scene_harness import browser_launch_args

    async def probe():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=browser_launch_args())
            try:
                page = await browser.new_page()
                await page.set_content('''<script>
                  window.__arena_state={tick:0,pressed:0};
                  document.addEventListener('keydown',()=>window.__arena_state.pressed++);
                  setInterval(()=>window.__arena_state.tick++, 16);
                </script>''')
                host = PlaywrightPrimitives(page, tmp_path)
                state = await host.step(3)
                assert state["tick"] >= 0 and "tick" in state
                after_keys = await host.keys(["k"], 2)
                assert after_keys["pressed"] >= 1
                shot = await host.screenshot("probe")
                assert len(shot["sha256"]) == 64
                assert Path(shot["path"]).is_file()
                assert hashlib.sha256(Path(shot["path"]).read_bytes()).hexdigest() == shot["sha256"]
                assert (await host.read(["tick"]))["tick"] is not None
                await page.close()
            finally:
                await browser.close()

    asyncio.run(probe())


def test_the_async_loop_matches_the_sync_result():
    import asyncio
    from app.services.agentic_acquisition import run_loop_async

    class AsyncPrimitives(FakePrimitives):
        async def step(self, frames):
            return super().step(frames)

        async def keys(self, keys, frames):
            return super().keys(keys, frames)

        async def screenshot(self, label):
            return super().screenshot(label)

        async def read(self, fields):
            return super().read(fields)

    agent = ScriptedAgent([
        {"primitive": "keys", "keys": ["k"], "frames": 10},
        {"primitive": "screenshot", "label": "rally"},
        {"primitive": "submit", "submission": {"cites": ["e1", "e2"]}},
    ])
    out = asyncio.run(run_loop_async(agent, AsyncPrimitives(), contract()))
    assert out["result"]["verdict"] == "ready_for_judgment"
    assert len(out["ledger"]) == 2


def test_model_key_names_are_normalised():
    from app.services.agentic_acquisition import PlaywrightPrimitives
    assert PlaywrightPrimitives.normalize_key("space") == " "
    assert PlaywrightPrimitives.normalize_key("enter") == "Enter"
    assert PlaywrightPrimitives.normalize_key("k") == "k"


def test_the_loop_can_click_a_real_ui_button():
    class ClickPrimitives(FakePrimitives):
        def __init__(self):
            super().__init__()
            self.clicks = []

        def click(self, x, y):
            self.clicks.append((x, y))
            return {"phase": "rally"}

    agent = ScriptedAgent([{"primitive": "click", "x": 10, "y": 20}])
    from app.services.agentic_acquisition import run_loop
    primitives = ClickPrimitives()
    out = run_loop(agent, primitives, contract())
    assert primitives.clicks == [(10.0, 20.0)]
    assert out["ledger"][0]["payload"]["phase"] == "rally"


def test_a_missing_primitive_is_inferred_from_the_payload():
    from app.services.agentic_acquisition import _infer_primitive
    assert _infer_primitive({"keys": ["Enter"], "frames": 1})["primitive"] == "keys"
    assert _infer_primitive({"submission": {"cites": []}})["primitive"] == "submit"
    assert _infer_primitive({"x": 1, "y": 2})["primitive"] == "click"
    assert _infer_primitive({"frames": 3})["primitive"] == "step"


def test_a_nested_primitive_object_is_unwrapped():
    from app.services.agentic_acquisition import _infer_primitive
    action = {"primitive": {"keys": ["Enter"], "frames": 1}}
    assert _infer_primitive(action)["primitive"] == "keys"


def test_observe_each_turn_records_a_frame_before_every_decision():
    import asyncio
    from app.services.agentic_acquisition import run_loop_async

    class P(FakePrimitives):
        async def step(self, frames): return super().step(frames)
        async def keys(self, keys, frames): return super().keys(keys, frames)
        async def screenshot(self, label): return super().screenshot(label)
        async def read(self, fields): return super().read(fields)

    agent = ScriptedAgent([{"primitive": "step", "frames": 1},
                           {"primitive": "submit", "submission": {"cites": ["e1"]}}])
    out = asyncio.run(run_loop_async(agent, P(), contract(requires_state=False),
                                     observe_each_turn=True, budget=__import__("app.services.agentic_acquisition", fromlist=["LoopBudget"]).LoopBudget(max_rounds=2)))
    assert [row["kind"] for row in out["ledger"]] == ["frame", "state", "frame"]


def test_a_bare_submission_object_is_inferred():
    from app.services.agentic_acquisition import _infer_primitive
    action = {"cites": ["e1"], "claim": "saw it"}
    inferred = _infer_primitive(action)
    assert inferred["primitive"] == "submit" and inferred["submission"] is action


def test_visual_atoms_route_to_the_agent():
    from app.services.agentic_acquisition import route_atom
    assert route_atom({"image"}) == "agent"
    assert route_atom({"image", "state"}) == "agent"


def test_source_only_atoms_route_to_source_mode():
    from app.services.agentic_acquisition import route_atom
    assert route_atom({"source"}) == "source"


def test_timing_and_geometry_keep_the_fixed_plan():
    from app.services.agentic_acquisition import route_atom
    assert route_atom({"event", "image", "state"}) == "fixed"
    assert route_atom({"geometry", "image"}) == "fixed"


def test_a_mixed_source_atom_keeps_the_fixed_plan():
    from app.services.agentic_acquisition import route_atom
    assert route_atom({"source", "state"}) == "fixed"


def test_route_atoms_groups_ids():
    from app.services.agentic_acquisition import route_atoms
    routes = route_atoms([{"id": "a1", "kinds": ["image"]},
                          {"id": "a2", "kinds": ["source"]},
                          {"id": "a3", "kinds": ["event", "state"]}])
    assert routes == {"agent": ["a1"], "source": ["a2"], "fixed": ["a3"]}




def test_evidence_changed_after_recording_is_refused(tmp_path):
    """A non-empty hash is not evidence; a hash that still matches its content is.

    This is the hole `verify()` closes. Before it, `validate_submission` checked only that a
    frame's `sha256` was non-empty, so a stale or forged digest passed a check whose entire
    purpose is to detect exactly that.
    """
    from app.services.agentic_acquisition import Ledger, validate_submission

    ledger = Ledger()
    frame = _real_frame(ledger, tmp_path, "tampered")
    state = _real_state(ledger)
    assert validate_submission(contract(), ledger, {"cites": [frame, state]})["verdict"] == "ready_for_judgment"

    # Overwrite the image the ledger recorded. The digest no longer matches.
    Path(ledger.get(frame).payload["path"]).write_bytes(b"different bytes")
    result = validate_submission(contract(), ledger, {"cites": [frame, state]})
    assert result["verdict"] == "unknown"
    assert "evidence_changed_after_recording" in result["reason"]


def test_a_state_payload_edited_after_recording_is_refused():
    from app.services.agentic_acquisition import Ledger, validate_submission

    ledger = Ledger()
    frame = _real_frame(ledger, Path(tempfile.mkdtemp()), "f2")
    state = _real_state(ledger, {"x": 1})
    ledger.get(state).payload["x"] = 999          # the value the claim rested on
    result = validate_submission(contract(), ledger, {"cites": [frame, state]})
    assert result["verdict"] == "unknown"
    assert "evidence_changed_after_recording" in result["reason"]
