"""Offline tests for the prescreen cascade gate (P3-1 integration adapter).

Proves the gate wiring, not the P0-B rules themselves (those carry their own
16-case suite in optimization-candidate-prescreener-v1/test_prescreen.py):

1. A historically rejected candidate (t027 v93) is BLOCKED before the review
   call, with line-level repair feedback naming the concrete checks/rules.
2. Historically approved candidates pass the gate (0 blocking false positives
   on the delivered control set).
3. A WARN verdict (the archived disputed event-clone precedent) passes by
   default with needs_human_adjudication=true and blocks only under
   warn_mode="block" / --strict-event-hooks escalation.
4. The invoke wrapper composes like guarded_runner: build/judgment calls pass
   through untouched; the review call is intercepted; the prescreen report is
   NEVER appended to any model prompt; a blocked gate raises PrescreenBlocked
   without sending anything.
5. The gate never writes inside the candidate work directory; its record lands
   in the launcher-owned state directory.
6. CLI exit codes: 0 pass, 1 blocked, 2 gate error.
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

WORK = Path(__file__).resolve().parent
ROOT = WORK.parent
sys.path.insert(0, str(WORK))

import prescreen_gate as gate  # noqa: E402

REJECTED_BLOCKED = "output-minimax-t027-c7-11-v93/T027/C7#11"
APPROVED_PASS = "output-minimax2-t012-duo-v87/T012/H09"
APPROVED_WARN = "output-glm-t021-trio-v85/T021/C5#7"


def test_rejected_candidate_blocked_with_line_level_feedback():
    record = gate.run_gate(ROOT / REJECTED_BLOCKED)
    assert record["prescreen_verdict"] == "FAIL"
    assert record["gate_decision"] == "BLOCK"
    assert record["review_call_allowed"] is False
    lines = record["repair_feedback"]["lines"]
    assert lines[0] == gate.REPAIR_HEADER
    assert len(lines) == 1 + len(record["prescreen_report"]["blocking"])
    joined = "\n".join(lines)
    # The line-level feedback names the concrete historical defect classes
    # (createWorld wrap, panicT preset, offline-run citation).
    for rule in ("engine-wrap-on-load", "unreachable-state-preset"):
        assert rule in joined
    assert any(f["check"].startswith("C") for f in record["prescreen_report"]["blocking"])


def test_approved_candidate_passes_gate():
    record = gate.run_gate(ROOT / APPROVED_PASS)
    assert record["prescreen_verdict"] in ("PASS", "NOTE")
    assert record["gate_decision"] == "PASS"
    assert record["review_call_allowed"] is True
    assert "repair_feedback" not in record


def test_warn_precedent_passes_with_human_adjudication_flag():
    record = gate.run_gate(ROOT / APPROVED_WARN)
    assert record["prescreen_verdict"] == "WARN"
    assert record["gate_decision"] == "WARN_ESCALATED_TO_HUMAN"
    assert record["needs_human_adjudication"] is True
    assert record["review_call_allowed"] is True
    # escalation options both flip it to a block
    strict = gate.run_gate(ROOT / APPROVED_WARN, strict_event_hooks=True)
    assert strict["gate_decision"] == "BLOCK" or strict["prescreen_verdict"] != "WARN"
    blocked = gate.run_gate(ROOT / APPROVED_WARN, warn_mode="block")
    assert blocked["gate_decision"] == "BLOCK"
    assert blocked["review_call_allowed"] is False


SKIP_STUB = (
    "def screen_parent(work, strict_event_hooks=False):\n"
    "    return {'verdict': %r, 'flags': %r, 'blocking': []}\n"
)


def _skip_candidate(tmp_path, verdict, flags):
    """Minimal candidate + stub prescreener emitting the given verdict/flags."""
    stub = tmp_path / "stub_prescreener.py"
    stub.write_text(SKIP_STUB % (verdict, flags), encoding="utf-8")
    cand = tmp_path / "cand"
    cand.mkdir()
    (cand / "candidate.json").write_text("{}", encoding="utf-8")
    return cand, stub


def test_skipped_nonverifiable_never_reads_as_pass(tmp_path):
    """P6-2 regression: a PASS verdict with SKIPPED_NONVERIFIABLE must surface
    as SKIP_ESCALATED_TO_HUMAN (needs_human_adjudication), not a silent PASS.
    The review call still proceeds (same treatment as the WARN precedent);
    binding waits for the human adjudication flag to clear."""
    cand, stub = _skip_candidate(
        tmp_path, "PASS", ["SKIPPED_NONVERIFIABLE"])
    record = gate.run_gate(cand, prescreener_path=stub)
    assert record["prescreen_verdict"] == "PASS"
    assert record["skipped_nonverifiable"] is True
    assert record["gate_decision"] == "SKIP_ESCALATED_TO_HUMAN"
    assert record["needs_human_adjudication"] is True
    assert record["review_call_allowed"] is True


def test_fail_dominates_skip_flag(tmp_path):
    """FAIL with a skip flag stays BLOCK; the flag only adds the adjudication
    marker, it never softens a blocking verdict."""
    cand, stub = _skip_candidate(
        tmp_path, "FAIL", ["SKIPPED_NONVERIFIABLE"])
    record = gate.run_gate(cand, prescreener_path=stub)
    assert record["gate_decision"] == "BLOCK"
    assert record["skipped_nonverifiable"] is True
    assert record["needs_human_adjudication"] is True
    assert record["review_call_allowed"] is False


def test_clean_pass_unchanged(tmp_path):
    """No flags -> the pre-P6-2 PASS behavior is bit-identical."""
    cand, stub = _skip_candidate(tmp_path, "PASS", [])
    record = gate.run_gate(cand, prescreener_path=stub)
    assert record["gate_decision"] == "PASS"
    assert record["skipped_nonverifiable"] is False
    assert record["needs_human_adjudication"] is False
    assert record["review_call_allowed"] is True


def test_missing_candidate_errors():
    with pytest.raises(FileNotFoundError):
        gate.run_gate(WORK)  # no candidate.json/plan.json here


class _Recorder:
    def __init__(self):
        self.calls = []

    async def __call__(self, work, prompt, name, harness, timeout, **kwargs):
        self.calls.append((str(work), prompt, name))
        return {"approved": True, "issues": [], "reasoning": "sent"}


def _run(coro):
    return asyncio.run(coro)


def test_wrapper_passes_build_and_judgment_calls_through():
    recorder = _Recorder()
    wrapped = gate.wrap_invoke_with_gate(recorder)
    _run(wrapped(ROOT / APPROVED_PASS, "build prompt", "build-1", "h", 60))
    _run(wrapped(ROOT / APPROVED_PASS, "judge prompt", "judgment-0001-r1-a1", "h", 60))
    assert len(recorder.calls) == 2
    assert [c[2] for c in recorder.calls] == ["build-1", "judgment-0001-r1-a1"]


def test_wrapper_gates_review_call_and_blocks_rejected_candidate():
    recorder = _Recorder()
    logs = []
    wrapped = gate.wrap_invoke_with_gate(recorder, logger=logs.append)
    with pytest.raises(gate.PrescreenBlocked) as info:
        _run(wrapped(ROOT / REJECTED_BLOCKED, "review prompt", "review-1", "h", 60))
    assert recorder.calls == []  # nothing was sent
    assert info.value.gate_record["gate_decision"] == "BLOCK"
    assert any("prescreen-gate" in line for line in logs)


def test_wrapper_allows_review_for_approved_candidate_untouched_prompt():
    recorder = _Recorder()
    wrapped = gate.wrap_invoke_with_gate(recorder)
    result = _run(wrapped(ROOT / APPROVED_PASS, "REVIEW PROMPT TEXT", "review-1", "h", 60))
    assert result == {"approved": True, "issues": [], "reasoning": "sent"}
    assert len(recorder.calls) == 1
    work, prompt, name = recorder.calls[0]
    assert prompt == "REVIEW PROMPT TEXT"  # never appended with the gate report
    assert name == "review-1"


def test_wrapper_records_gate_outside_the_work_directory(tmp_path):
    recorder = _Recorder()
    state = tmp_path / "gate-state"
    wrapped = gate.wrap_invoke_with_gate(recorder, state_dir=state)
    _run(wrapped(ROOT / APPROVED_PASS, "p", "review-1", "h", 60))
    records = list(state.glob("gate--*.json"))
    assert len(records) == 1
    saved = json.loads(records[0].read_bytes())
    assert saved["schema"] == gate.GATE_SCHEMA
    assert saved["review_call_allowed"] is True


def test_gate_never_writes_inside_the_candidate_directory(tmp_path):
    work = ROOT / REJECTED_BLOCKED
    before = {p.relative_to(work).as_posix(): p.stat().st_mtime_ns
              for p in work.rglob("*") if p.is_file()}
    gate.run_gate(work, record_dir=tmp_path)
    after = {p.relative_to(work).as_posix(): p.stat().st_mtime_ns
             for p in work.rglob("*") if p.is_file()}
    assert before == after


def test_cli_exit_codes(tmp_path, capsys):
    rc_pass = gate.main([str(ROOT / APPROVED_PASS), "--json", str(tmp_path / "a.json")])
    assert rc_pass == 0
    rc_block = gate.main([str(ROOT / REJECTED_BLOCKED), "--json", str(tmp_path / "b.json")])
    assert rc_block == 1
    rc_error = gate.main([str(WORK), "--json", str(tmp_path / "c.json")])  # no candidate here
    assert rc_error == 2
    for name, decision in (("a.json", "PASS"), ("b.json", "BLOCK"), ("c.json", "ERROR")):
        records = json.loads((tmp_path / name).read_bytes())
        assert [r["gate_decision"] for r in records] == [decision]


def test_repair_feedback_matches_p0b_blocking_findings():
    record = gate.run_gate(ROOT / REJECTED_BLOCKED)
    blocking = record["prescreen_report"]["blocking"]
    lines = record["repair_feedback"]["lines"][1:]
    assert len(lines) == len(blocking)
    for line, finding in zip(lines, blocking):
        assert "[{}] {}".format(finding["check"], finding["rule"]) in line


# ---------------------------------------------------------------- C-B1 crash window
# The frozen driver's Pool.call writes work/<stage>-<n>-attempt.json BEFORE
# creating the invoke_json task; a gate firing only inside invoke_json left a
# burned attempt marker when the process died before candidate-failure.json
# was written (resume then skips the attempt without resending). The fix is
# precheck-then-write ordering at the pool layer, plus a self-healing legacy
# invoke-layer wrapper.

def _blocked_candidate(tmp_path):
    """Synthetic candidate that deterministically FAILs C1 (bad exact quote)."""
    work = tmp_path / "out-run" / "T901" / "H01"
    (work / "source").mkdir(parents=True)
    (work / "source" / "index.html").write_text("<html>native game</html>",
                                                encoding="utf-8")
    candidate = {"scenarios": [{"id": "s1", "source_evidence": [
        "exact quote: THIS LINE EXISTS NOWHERE IN THE PINNED SOURCE"]}],
        "insertions": []}
    (work / "candidate.json").write_text(json.dumps(candidate), encoding="utf-8")
    record = gate.run_gate(work)
    assert record["gate_decision"] == "BLOCK"
    return work


def _resume_would_skip(work, name="review-1"):
    """The frozen driver's stage_call resume predicate (verbatim semantics):
    any request/failure/attempt artifact for this attempt => skip, no resend."""
    return any((Path(work) / f"{name}-{suffix}.json").exists()
               for suffix in ("request", "failure", "attempt"))


class _FailingRecorderInvoke:
    def __init__(self):
        self.calls = []

    async def __call__(self, work, prompt, name, harness, timeout, **kwargs):
        self.calls.append((str(work), name))
        return {"approved": True}


class _AttemptWritingPoolCall:
    """Pool.call shape from the frozen actor: attempt write BEFORE invoke."""

    def __init__(self, invoke):
        self._invoke = invoke
        self.calls = []

    async def __call__(self, work, prompt, name, harness, timeout, **kwargs):
        attempt_path = kwargs.get("_attempt_path")
        if attempt_path is not None:
            attempt_path.write_text(
                json.dumps(kwargs.get("_attempt_record") or {}), encoding="utf-8")
        self.calls.append((str(work), name))
        return await self._invoke(work, prompt, name, harness, timeout, **kwargs)


def test_pool_wrapper_blocks_before_attempt_record_write(tmp_path):
    work = _blocked_candidate(tmp_path)
    recorder = _FailingRecorderInvoke()
    pool_call = _AttemptWritingPoolCall(recorder)
    wrapped = gate.wrap_pool_call_with_gate(pool_call)
    attempt = work / "review-1-attempt.json"
    with pytest.raises(gate.PrescreenBlocked):
        _run(wrapped(work, "review prompt", "review-1", "h", 60,
                     _attempt_path=attempt, _attempt_record={"attempt": 1}))
    # precheck-then-write: BLOCK fires before pool.call, so no marker exists
    assert not attempt.exists()
    assert pool_call.calls == [] and recorder.calls == []  # nothing sent
    # a resume in the crash window would RESEND the attempt, not skip it
    assert _resume_would_skip(work) is False


def test_pool_wrapper_passes_attempt_kwargs_through_when_allowed(tmp_path):
    recorder = _FailingRecorderInvoke()
    pool_call = _AttemptWritingPoolCall(recorder)
    wrapped = gate.wrap_pool_call_with_gate(pool_call)
    result = _run(wrapped(ROOT / APPROVED_PASS, "review prompt", "review-1", "h", 60,
                          _attempt_path=tmp_path / "unused-attempt.json",
                          _attempt_record={"attempt": 1}))
    assert result == {"approved": True}
    assert len(pool_call.calls) == 1 and len(recorder.calls) == 1


def test_invoke_wrapper_self_heals_attempt_marker_on_block(tmp_path):
    """Legacy invoke-layer integration: the marker pool.call just wrote for
    THIS call is removed on block, so the crash window leaves no burned
    attempt (resume resends instead of 'transmission budget exhausted')."""
    work = _blocked_candidate(tmp_path)
    recorder = _FailingRecorderInvoke()
    gated_invoke = gate.wrap_invoke_with_gate(recorder)
    pool_call = _AttemptWritingPoolCall(gated_invoke)
    attempt = work / "review-1-attempt.json"
    with pytest.raises(gate.PrescreenBlocked):
        _run(pool_call(work, "review prompt", "review-1", "h", 60,
                       _attempt_path=attempt, _attempt_record={"attempt": 1}))
    assert attempt.exists() is False        # marker healed away
    assert recorder.calls == []             # and nothing was sent
    assert _resume_would_skip(work) is False


def test_invoke_wrapper_never_touches_real_failure_state(tmp_path):
    """Self-heal must not delete a marker accompanied by a real send/failure
    artifact for the same attempt (that is retained driver state)."""
    work = _blocked_candidate(tmp_path)
    (work / "review-1-failure.json").write_text(
        json.dumps({"type": "TimeoutError"}), encoding="utf-8")
    marker = work / "review-1-attempt.json"
    marker.write_text("{}", encoding="utf-8")
    assert gate._remove_fresh_attempt_marker(work, "review-1") is False
    assert marker.exists()


# ---------------------------------------------------------------- reserved video policy
# Non-conflicting read seam for the upcoming optimization-video-policy-v1
# record_video policy: surfaced verbatim, never interpreted, never affects
# the decision; absence is not an error.

def test_video_policy_reserved_surface_is_verbatim_and_inert(tmp_path):
    policy = {"schema": "video-policy/example", "record_video": {"models_on": [],
                                                                "models_off": []}}
    path = tmp_path / "video-policy.json"
    path.write_text(json.dumps(policy), encoding="utf-8")
    base = gate.run_gate(ROOT / APPROVED_PASS)
    with_policy = gate.run_gate(ROOT / APPROVED_PASS, video_policy_path=str(path))
    assert with_policy["video_policy"]["policy"] == policy  # verbatim
    assert with_policy["video_policy"]["source"] == str(path)
    # inert: identical decision either way
    assert with_policy["gate_decision"] == base["gate_decision"]
    assert with_policy["review_call_allowed"] == base["review_call_allowed"]
    assert with_policy["prescreen_verdict"] == base["prescreen_verdict"]
    # absence is not an error and leaves no field
    assert "video_policy" not in base
    missing = gate.run_gate(ROOT / APPROVED_PASS,
                            video_policy_path=str(tmp_path / "nope.json"))
    assert "video_policy" not in missing
    assert gate.load_video_policy(None) is None


def test_video_policy_flag_flows_through_cli(tmp_path, capsys):
    policy = {"record_video": True}
    path = tmp_path / "vp.json"
    path.write_text(json.dumps(policy), encoding="utf-8")
    out = tmp_path / "gate.json"
    rc = gate.main([str(ROOT / APPROVED_PASS), "--json", str(out),
                    "--video-policy", str(path)])
    assert rc == 0
    records = json.loads(out.read_bytes())
    assert records[0]["video_policy"]["policy"] == {"record_video": True}
