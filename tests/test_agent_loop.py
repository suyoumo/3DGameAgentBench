"""The observing agent may decide what to do; it may not decide what counts as evidence.

These tests pin the half of the design that protects the benchmark: a claim is accepted only when
host-recorded, content-fixed evidence of the kind the atom's own contract demands is cited.
"""
import json

import pytest

from app.services.lean_assertion.agent_loop import (Ledger, check_citations, normalise_key,
                                                    required_evidence_routes, render_observation)


def test_the_atoms_own_contract_decides_what_evidence_is_required():
    state_only = {"contract": {"evidence": [{"kind": "state"}]}}
    both = {"contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}}
    with_alternatives = {"contract": {"evidence": [{"kind": "state"}],
                                      "evidence_any_of": [[{"kind": "image"}], [{"kind": "geometry"}]]}}
    assert required_evidence_routes(state_only) == [{"read"}]
    assert required_evidence_routes(both) == [{"read", "screenshot"}]
    # `geometry` is NOT a read: mapping it there let a plain field read satisfy an atom that asks
    # for the scene graph, and this codebase has no geometry probe to produce one.
    geometry = {"contract": {"evidence": [{"kind": "geometry"}]}}
    assert required_evidence_routes(geometry) == [{"geometry_probe"}]
    # Common evidence is mandatory in every route; the alternatives choose the rest. A geometry
    # alternative adds `geometry_probe`, not another read.
    assert required_evidence_routes(with_alternatives) == [{"read", "screenshot"},
                                                           {"geometry_probe", "read"}]


def test_a_state_read_cannot_answer_an_atom_that_also_demands_a_screenshot(tmp_path):
    """The same false-PASS shape fixed in recovery.merge(), in the agent's own gate.

    Verified before this gate existed: an atom declaring {state, image} passed on a state read
    alone, because the check asked for an INTERSECTION with the required kinds rather than a
    complete route.
    """
    ledger = Ledger()
    read = ledger.add("read", 20, {"phase": "point"})
    shot_path = tmp_path / "s.png"
    shot_path.write_bytes(b"png")
    shot = ledger.add("screenshot", 20, str(shot_path))
    both = {"contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}}

    assert check_citations(ledger, [read.id], atom=both)["ok"] is False
    assert check_citations(ledger, [shot.id], atom=both)["ok"] is False
    assert check_citations(ledger, [read.id, shot.id], atom=both)["ok"] is True


def test_an_answer_with_no_citation_is_refused():
    ledger = Ledger()
    ledger.add("read", 20, {"phase": "ready"})
    for cites in ([], None, "L1", {}):
        assert check_citations(ledger, cites, atom={"contract": {"evidence": [{"kind": "state"}]}})["ok"] is False


def test_an_unknown_citation_id_is_refused():
    ledger = Ledger()
    ledger.add("read", 20, {"phase": "ready"})
    verdict = check_citations(ledger, ["L99"], atom={"contract": {"evidence": [{"kind": "state"}]}})
    assert verdict["ok"] is False and "does not exist" in verdict["why"]


def test_evidence_that_changed_after_recording_is_refused(tmp_path):
    """A citation must point at fixed bytes, or it points at nothing checkable."""
    ledger = Ledger()
    shot_path = tmp_path / "s.png"
    shot_path.write_bytes(b"original")
    shot = ledger.add("screenshot", 20, str(shot_path))
    atom = {"contract": {"evidence": [{"kind": "image"}]}}
    assert check_citations(ledger, [shot.id], atom=atom)["ok"] is True
    shot_path.write_bytes(b"replaced")
    verdict = check_citations(ledger, [shot.id], atom=atom)
    assert verdict["ok"] is False and "changed after it was recorded" in verdict["why"]


def test_a_read_entry_is_hashed_by_content_not_by_identity():
    ledger = Ledger()
    first = ledger.add("read", 20, {"phase": "ready"})
    second = ledger.add("read", 21, {"phase": "ready"})
    assert first.sha256 == second.sha256      # same content, same digest
    third = ledger.add("read", 22, {"phase": "point"})
    assert third.sha256 != first.sha256


def test_the_agent_is_told_whether_the_goal_is_reached():
    """Measured failure: without host-evaluated feedback an agent answered from a stale
    impression after pressing Enter twenty times and never reading the goal field."""
    ledger = Ledger()
    ledger.add("read", 20, {"rally_number": 0})
    prompt = render_observation({"atom_id": "a", "check": "rally"}, "S.rally_number >= 1",
                                ledger, {"turns": 5, "target_reached": False}, [])
    assert "target_reached" in prompt and "BUDGET LEFT" in prompt


@pytest.mark.parametrize("written,expected", [("ENTER", "Enter"), ("Return", "Enter"),
                                              ("SPACE", " "), (" ", " "), ("KeyK", "k")])
def test_key_spellings_are_normalised(written, expected):
    assert normalise_key(written) == expected


def test_an_action_entry_is_not_evidence():
    """"I pressed a key" says nothing about the game, so it cannot stand in for an observation."""
    ledger = Ledger()
    action = ledger.add("action", 40, {"keys": ["k"], "frames": 45})
    assert check_citations(ledger, [action.id], atom=None)["ok"] is False
    read = ledger.add("read", 40, {"phase": "point"})
    assert check_citations(ledger, [read.id], atom=None)["ok"] is True


# --- Freeze and replay: the mechanism that makes an uncertain search repeatable -----------


def test_a_transcript_freezes_into_actions_only():
    """Observations are dropped, because a replay takes its own.

    Keeping a read's payload would let a stale measurement stand in for a fresh one, which is how
    a replay could inherit the original run's conclusion instead of re-deriving it.
    """
    from app.services.lean_assertion.agent_loop import freeze

    transcript = [
        {"turn": 1, "action": {"tool": "hints"}},
        {"turn": 2, "action": {"tool": "look", "label": "a"}},
        {"turn": 3, "action": {"tool": "keys", "keys": ["Enter"], "frames": 3}},
        {"turn": 4, "action": {"tool": "read", "fields": ["phase"]}},
        {"turn": 5, "action": {"tool": "hold", "keys": ["k"]}},
        {"turn": 6, "action": {"tool": "step", "frames": 60}},
        {"turn": 7, "action": {"tool": "unhold", "keys": ["k"]}},
        {"turn": 8, "action": {"tool": "answer", "status": "PASS", "cites": ["L1"]}},
    ]
    plan = freeze(transcript, meta={"target": "S.x > 0"})
    assert [s["tool"] for s in plan["steps"]] == ["keys", "hold", "step", "unhold"]
    assert plan["steps"][0] == {"tool": "keys", "keys": ["Enter"], "frames": 3}
    assert plan["target"] == "S.x > 0"
    # No observation survives into the plan.
    assert "read" not in json.dumps(plan) and "answer" not in json.dumps(plan)


def test_freezing_is_stable_so_the_same_transcript_always_plans_the_same_way():
    from app.services.lean_assertion.agent_loop import freeze

    transcript = [{"action": {"tool": "step", "frames": 5}},
                  {"action": {"tool": "keys", "keys": ["k"], "frames": 30}}]
    first, second = freeze(transcript), freeze(transcript)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_an_unclear_unknown_is_not_final_while_turns_remain():
    """An agent that says "the frame does not clearly confirm X" has not finished.

    Measured on T023: it arrived at the right spot, described the frame as unclear, and stopped
    with two of ten turns unused. The retry rule turns that into another attempt.
    """
    import inspect

    from app.services.lean_assertion import agent_loop

    source = inspect.getsource(agent_loop.run_agent)
    assert "unclear_unknown" in source
    for phrase in ("not clearly", "unclear", "cannot see", "does not show", "not visible"):
        assert phrase in source, phrase
    # it must only fire while turns remain
    assert "used[\"turns\"] < budget[\"max_turns\"]" in source


def test_a_claim_cannot_cite_a_frame_the_agent_never_looked_at(tmp_path):
    """Measured by an independent review: every PASS this channel produced contradicted its own
    cited frame, because the answer path never showed the deciding model the image.

    The cheapest half of the fix is mechanical: a screenshot that was saved but never captioned
    (i.e. `screenshot`, not `look`) cannot support a claim, so it is refused with no model call.
    """
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    unseen = ledger.add("screenshot", 100, str(shot))          # saved, never inspected

    async def never_called(*args, **kwargs):
        raise AssertionError("a frame the agent never looked at must be refused mechanically")

    verdict = asyncio.run(_audit_submission(
        model_call=never_called, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [unseen.id]}))
    assert verdict["ok"] is False
    assert "never looked" in verdict["why"]


def test_an_audit_that_cannot_run_refuses_the_claim(tmp_path):
    """Fail closed: an audit that breaks must not let the claim through."""
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    looked = ledger.add("screenshot", 100, {"path": str(shot), "caption": "a stone"})

    async def broken(*args, **kwargs):
        raise RuntimeError("endpoint down")

    verdict = asyncio.run(_audit_submission(
        model_call=broken, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [looked.id]}))
    assert verdict["ok"] is False and "could not run" in verdict["why"]


def test_an_audit_that_disagrees_refuses_the_claim(tmp_path):
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    looked = ledger.add("screenshot", 100, {"path": str(shot), "caption": "a start gate"})

    async def disagree(*args, **kwargs):
        return '{"supported": "no", "what_is_visible": "a start gate", "why": "no glowing stone"}'

    verdict = asyncio.run(_audit_submission(
        model_call=disagree, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [looked.id]}))
    assert verdict["ok"] is False and "do not support" in verdict["why"]


def test_an_audit_that_agrees_accepts_the_claim(tmp_path):
    import asyncio

    from app.services.lean_assertion.agent_loop import Ledger, _audit_submission

    shot = tmp_path / "a.png"
    shot.write_bytes(b"png")
    ledger = Ledger()
    looked = ledger.add("screenshot", 100, {"path": str(shot), "caption": "a glowing stone"})

    async def agree(*args, **kwargs):
        return '{"supported": "yes", "what_is_visible": "a glowing stone", "why": "it glows"}'

    verdict = asyncio.run(_audit_submission(
        model_call=agree, harness_id="m", timeout=10,
        atom={"check": "the stone glows"}, ledger=ledger,
        answer={"status": "PASS", "claim": "it glows", "cites": [looked.id]}))
    assert verdict["ok"] is True


# --------------------------------------------------------------------------------------------
# The host-evaluated predicate: the state half of "the host decides what counts as evidence".
#
# Before this existed, every state verdict was the MODEL's own claim. check_citations() proved a
# reading existed and was untampered, never that its values supported the claim -- so
# {"status":"PASS","cites":["L9"]} was accepted over a reading that said the opposite. For the
# ~1,058 state-only atoms in the corpus that made the whole channel a narrative.
# --------------------------------------------------------------------------------------------
from app.services.lean_assertion.agent_loop import (_audit_predicate, assert_status,  # noqa: E402
                                                   predicate_fields,
                                                    trigger_is_required)


def _evaluation(*, truthy, type_="boolean", ok=True, err=None):
    return {"ok": ok, "truthy": truthy, "type": type_, "raw": str(truthy),
            **({"err": err} if err else {})}


def test_a_host_evaluated_true_predicate_is_a_PASS():
    status, reason = assert_status(evaluation=_evaluation(truthy=True), absent=[],
                                   vacuity=None, trigger_required=False,
                                   fields=["charge"], expr="S.charge > 0.9")
    assert (status, reason) == ("PASS", None)


def test_a_host_evaluated_false_predicate_is_a_FAIL():
    status, reason = assert_status(evaluation=_evaluation(truthy=False), absent=[],
                                   vacuity=None, trigger_required=False,
                                   fields=["charge"], expr="S.charge > 0.9")
    assert (status, reason) == ("FAIL", None)


def test_a_predicate_already_true_before_any_action_cannot_evidence_a_trigger():
    """The vacuity probe: this is the false-PASS shape the state channel was built to avoid.

    An atom whose trigger is "jump, then press K" cannot be established by a predicate that was
    already true on a fresh page -- the action did not cause it.
    """
    status, reason = assert_status(
        evaluation=_evaluation(truthy=True), absent=[],
        vacuity=_evaluation(truthy=True), trigger_required=True,
        fields=["phase"], expr="S.phase === 'ready'")
    assert status == "UNKNOWN" and reason.startswith("predicate_already_held")


def test_a_predicate_that_held_only_after_the_trigger_is_a_PASS():
    status, reason = assert_status(
        evaluation=_evaluation(truthy=True), absent=[],
        vacuity=_evaluation(truthy=False), trigger_required=True,
        fields=["phase"], expr="S.phase === 'battle'")
    assert (status, reason) == ("PASS", None)


def test_an_atom_with_no_trigger_may_assert_an_initial_state():
    """A load-time atom legitimately holds before anything is pressed -- do not throw it away."""
    assert trigger_is_required({"contract": {"input_or_trigger": "无"}}) is False
    assert trigger_is_required({"contract": {"input_or_trigger": "起跳后按 K"}}) is True
    assert trigger_is_required({"contract": {}}) is False


def test_a_field_the_artifact_does_not_export_is_UNKNOWN_not_FAIL():
    """FAIL would punish the implementation for the artifact's export gap."""
    status, reason = assert_status(evaluation=_evaluation(truthy=False), absent=["ammo"],
                                  vacuity=None, trigger_required=False,
                                  fields=["ammo"], expr="S.ammo > 0")
    assert status == "UNKNOWN" and reason.startswith("state_field_missing")


def test_an_unevaluable_predicate_decides_nothing():
    for evaluation in (_evaluation(truthy=False, ok=False, err="syntax: unexpected token"),
                       _evaluation(truthy=False, type_="undefined")):
        status, reason = assert_status(evaluation=evaluation, absent=[], vacuity=None,
                                       trigger_required=False, fields=["x"], expr="S.x")
        assert status == "UNKNOWN" and reason


def test_a_predicate_that_never_touches_the_state_is_refused():
    """`true` and `S.phase !== '__never__'` are constants dressed as checks."""
    status, reason = assert_status(evaluation=_evaluation(truthy=True), absent=[],
                                   vacuity=None, trigger_required=False,
                                   fields=None, expr="true")
    assert status == "UNKNOWN" and reason == "predicate_does_not_read_the_exported_state"


def test_a_failed_vacuity_probe_does_not_silently_pass():
    status, reason = assert_status(evaluation=_evaluation(truthy=True), absent=[],
                                   vacuity={"ok": False, "err": "page died"},
                                   trigger_required=True, fields=["phase"],
                                   expr="S.phase === 'battle'")
    assert status == "UNKNOWN" and reason.startswith("vacuity_probe_failed")


def test_the_predicate_field_set_is_read_from_the_expression():
    assert predicate_fields("S.charge >= 0.9 && S.phase === 'battle'") == ["charge", "phase"]
    # A predicate that reaches the state dynamically cannot be projected: refusing is the only
    # safe answer, because a projected snapshot would make the predicate read undefined.
    assert predicate_fields("Object.keys(S).length > 3") is None


# --------------------------------------------------------------------------------------------
# `source`: the evidence kind that had no representation at all.
#
# Measured over the corpus: {image, source, state} is 1,043 of 4,739 atoms (22%), the single
# largest combination. LEDGER_KIND had no entry for `source`, so a citation could never satisfy
# that route and no agent action could change the outcome -- a structural hole, not a miss.
# --------------------------------------------------------------------------------------------
from app.services.lean_assertion.agent_loop import read_source  # noqa: E402


def test_an_atom_demanding_source_can_now_be_satisfied(tmp_path):
    atom = {"contract": {"evidence": [{"kind": "image"}, {"kind": "source"},
                                      {"kind": "state"}]}}
    assert required_evidence_routes(atom) == [{"screenshot", "source", "read"}]
    artifact = tmp_path / "index.html"
    artifact.write_text("<script>\nconst serveCharge = 0;\n</script>\n", encoding="utf-8")
    ledger = Ledger()
    read = ledger.add("read", 20, {"serve_charge": 0})
    shot = tmp_path / "s.png"
    shot.write_bytes(b"png")
    image = ledger.add("screenshot", 20, str(shot))
    # Before `source` existed this could never pass: no ledger kind mapped to it.
    assert check_citations(ledger, [read.id, image.id], atom=atom)["ok"] is False
    src = ledger.add("source", 20, read_source(artifact, "serveCharge"))
    assert check_citations(ledger, [read.id, image.id, src.id], atom=atom)["ok"] is True


def test_the_source_read_returns_the_artifacts_own_numbered_lines(tmp_path):
    artifact = tmp_path / "index.html"
    artifact.write_text("one\ntwo\nconst KEY = 'k';\nfour\n", encoding="utf-8")
    found = read_source(artifact, "KEY =", context=1)
    assert found["file"] == "index.html" and found["matches"] == 1
    assert found["hits"] == [["2: two", "3: const KEY = 'k';", "4: four"]]
    assert found["total_lines"] == 4


def test_a_source_pattern_that_matches_nothing_says_so(tmp_path):
    artifact = tmp_path / "index.html"
    artifact.write_text("<script>let x = 1;</script>", encoding="utf-8")
    found = read_source(artifact, "nonexistent_symbol")
    assert found["matches"] == 0 and found["note"] == "no line matched the pattern"


def test_a_bad_regex_is_a_named_error_not_a_silent_empty_result(tmp_path):
    """An empty result would read as "the source does not contain it" -- a false FAIL."""
    artifact = tmp_path / "index.html"
    artifact.write_text("<script>x</script>", encoding="utf-8")
    found = read_source(artifact, "([unclosed")
    assert found["searchable"] is False and "regex" in found["error"]


def test_source_reads_survive_bytes_that_are_not_utf8(tmp_path):
    artifact = tmp_path / "index.html"
    artifact.write_bytes(b"<script>\xff\xfe let x = 1;</script>")
    found = read_source(artifact, r"let x")
    assert found["matches"] == 1


def test_a_state_only_answer_that_skipped_the_predicate_cannot_publish_a_verdict():
    """The predicate tool is not optional for a state-only atom.

    Measured hole: `answer` with a state citation was accepted as PASS/FAIL on any value at all.
    The gate is checked here on the exit rule itself, because the executor needs a browser to run.
    """
    from app.services.lean_assertion.agent_loop import _is_state_only

    state_only = {"contract": {"evidence": [{"kind": "state"}]}}
    state_and_frame = {"contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}}
    alternatives = {"contract": {"evidence": [{"kind": "state"}],
                                 "evidence_any_of": [[{"kind": "state"}],
                                                     [{"kind": "image"}, {"kind": "state"}]]}}
    assert _is_state_only(state_only, None) is True
    # A frame-bearing atom is not downgraded: its claim is audited against the cited pixels.
    assert _is_state_only(state_and_frame, None) is False
    # One route is frames-free and another is not: the frame-bearing route keeps the visual audit,
    # so a PASS from it is still checkable and must not be thrown away.
    assert _is_state_only(alternatives, None) is False
    assert _is_state_only(None, ["state"]) is True
    assert _is_state_only(None, ["state", "image"]) is False


# --------------------------------------------------------------------------------------------
# The predicate audit: the mechanical half cannot see MEANING.
#
# Measured hole found by reviewing my own gate: `S.phase !== '__never__'` reads a real field and
# survives the constant check, and `S.score_a >= 0` is a well-formed predicate for an atom about
# ball speed. Both evaluate to a value; neither establishes the requirement. A second reader is
# asked the narrow question "if this returns true, does the requirement follow?", and fails closed.
# --------------------------------------------------------------------------------------------
def test_the_predicate_audit_fails_closed_when_it_cannot_run():
    import asyncio

    async def broken_call(*args, **kwargs):
        raise RuntimeError("provider down")

    audit = asyncio.run(_audit_predicate(
        model_call=broken_call, harness_id="h", timeout=10,
        atom={"check": "吊球明显慢于扣球"}, expr="S.score_a >= 0",
        observed={"truthy": True}))
    assert audit["ok"] is False and "could not run" in audit["why"]


def test_the_predicate_audit_accepts_a_faithful_formalisation():
    import asyncio

    async def faithful_call(messages, harness_id, timeout, images=None):
        return json.dumps({"faithful": "yes", "requirement_it_actually_checks":
                           "the tip's horizontal speed is below the spike's",
                           "why": "same quantity, same comparison"})

    audit = asyncio.run(_audit_predicate(
        model_call=faithful_call, harness_id="h", timeout=10,
        atom={"check": "吊球明显慢于扣球"}, expr="S.ball_speed < S.spike_speed * 0.6",
        observed={"truthy": True}))
    assert audit["ok"] is True


def test_the_predicate_audit_refuses_a_tautology_and_a_wrong_quantity():
    import asyncio

    async def refusal_call(messages, harness_id, timeout, images=None):
        return json.dumps({"faithful": "no", "requirement_it_actually_checks":
                           "that the score is non-negative",
                           "why": "the requirement is about ball speed; this holds always"})

    audit = asyncio.run(_audit_predicate(
        model_call=refusal_call, harness_id="h", timeout=10,
        atom={"check": "吊球明显慢于扣球"}, expr="S.score_a >= 0", observed={"truthy": True}))
    assert audit["ok"] is False and "not a faithful" in audit["why"]


def test_a_state_plus_frame_answer_must_mechanize_the_state_half():
    """Measured shape: 3,708 of 11,715 state-bearing atoms (32%) are state+image.

    Their citations can be complete -- a reading AND a screenshot -- while the state half is
    still just a reading the claiming model interpreted. The frame is audited against the
    claim; the reading was not. `_needs_state_half` is the gate that names that gap.
    """
    from app.services.lean_assertion.agent_loop import _needs_state_half, mechanized_answer

    tmp = tmp_path if False else None
    import tempfile
    from pathlib import Path as _P

    atom = {"contract": {"evidence": [{"kind": "state"}, {"kind": "image"}]}}
    ledger = Ledger()
    read = ledger.add("read", 30, {"phase": "battle"})
    shot_path = _P(tempfile.mkdtemp()) / "s.png"
    shot_path.write_bytes(b"png")
    shot = ledger.add("screenshot", 30, str(shot_path))

    both = {"cites": [read.id, shot.id]}
    assert _needs_state_half(atom, None, ledger, both) is True
    # A reading alone is not a complete route, so it is not this gate's business.
    assert _needs_state_half(atom, None, ledger, {"cites": [read.id]}) is False
    # A state-only atom has no frame half to pair with.
    state_only = {"contract": {"evidence": [{"kind": "state"}]}}
    assert _needs_state_half(state_only, None, ledger, both) is False
    # A host-evaluated answer needs no further mechanisation.
    assert mechanized_answer({"verdict_basis": "host_evaluated_predicate"}) is True
    assert mechanized_answer({"status": "PASS"}) is False


def test_releasing_a_turn_forgets_the_held_keys():
    """A released key must not stay in `held`, or every later hold of it is a silent no-op.

    Measured on T021: the agent held k in turn 3, the turn end released it, and the turn-10
    `hold k` skipped `keyboard.down` because `k` was still in the set -- 30 frames stepped with
    no key down and serve_charge stayed 0, while a direct hold reached 0.47 in 40 frames.
    """
    import asyncio

    from app.services.lean_assertion.agent_loop import _release_held

    class FakeKeyboard:
        def __init__(self):
            self.released = []

        async def up(self, key):
            self.released.append(key)

    class FakePage:
        def __init__(self):
            self.keyboard = FakeKeyboard()

    page = FakePage()
    held = {"k", "w"}
    asyncio.run(_release_held(page, held))

    assert sorted(page.keyboard.released) == ["k", "w"]
    assert held == set(), "a released key left behind makes the next hold a no-op"


def test_a_latched_key_is_repressed_so_the_handler_runs_in_the_new_phase():
    """Holding a key that is still down must re-press it, or the game never sees the keydown.

    Measured on T021: k was held while phase was 'ready' and ignored; after Enter moved the phase
    to 'serve', the next `hold k` pressed nothing because `k` was still latched, so serve_charge
    stayed 0 for 30 frames while a direct hold reached 0.36.
    """
    import asyncio

    from app.services.lean_assertion.agent_loop import _press_for_hold

    class FakeKeyboard:
        def __init__(self):
            self.events = []

        async def down(self, key):
            self.events.append(["down", key])

        async def up(self, key):
            self.events.append(["up", key])

    class FakePage:
        def __init__(self):
            self.keyboard = FakeKeyboard()

    page = FakePage()
    held = {"k"}
    asyncio.run(_press_for_hold(page, "k", held))
    assert page.keyboard.events == [["up", "k"], ["down", "k"]]
    assert held == {"k"}

    page2 = FakePage()
    held2 = set()
    asyncio.run(_press_for_hold(page2, "k", held2))
    assert page2.keyboard.events == [["down", "k"]]
    assert held2 == {"k"}


def test_input_performed_reads_entry_payload_not_a_missing_value_attribute():
    """`assert` used to crash on `entry.value`; Entry exposes `payload`.

    The AttributeError was swallowed by the generic action handler, so the assert tool -- the only
    mechanization path in the state channel -- never produced a predicate. Measured on the T021
    charge run: nine asserts in a row, no audit, no predicate.
    """
    from app.services.lean_assertion.agent_loop import Ledger, _input_performed

    ledger = Ledger()
    assert _input_performed(ledger) is False

    ledger.add("read", 1, {"phase": "ready"})
    assert _input_performed(ledger) is False

    entry = ledger.add("action", 2, {"keys": ["k"], "frames": 60})
    assert entry.payload["keys"] == ["k"]
    assert _input_performed(ledger) is True

    empty = Ledger()
    empty.add("action", 3, {"holding": []})
    assert _input_performed(empty) is False


def test_the_atoms_documented_trigger_reaches_the_agent():
    """`input_or_trigger` is the atom's own control scheme and must be in the observation.

    It was only used to decide `trigger_is_required`, never rendered -- measured on T021, where
    the contract said "press Enter, then hold k" and the agent spent turns guessing Space/K and
    never started the match.
    """
    from app.services.lean_assertion.agent_loop import Ledger, render_observation

    atom = {"atom_id": "a1", "check": "rally is running", "expect": "rally_state == Rally",
            "input_or_trigger": "press Enter to start, then hold k to charge"}
    text = render_observation(atom, target="S.rally_state === 'Rally'", ledger=Ledger(),
                              budget_left={"turns": 5}, last_results=[])
    assert "press Enter to start" in text
