"""Prescreen cascade gate (P3-1 / anonymous-review #3): run the P0-B static
prescreener on the builder output BEFORE the first independent review call.

Zero API, zero credentials, read-only toward candidate outputs. The gate wraps
the launcher's model-call layer (the same monkeypatch seam guarded_runner in
optimization-launcher-baseline-v1/launch_template.py uses) and intercepts the
review stage call:

    PASS / NOTE  -> the review call proceeds;
    WARN         -> proceeds but the gate record is flagged
                    needs_human_adjudication=true (anonymous-review #3
                    condition; warn_mode="block" escalates instead);
    FAIL         -> the review call is NOT sent; line-level findings are
                    returned as builder repair feedback through the frozen
                    driver's existing previous_candidate + repair_feedback
                    channel.

Interception order (anonymous review v3, finding C-B1): the RECOMMENDED seam
is ``wrap_pool_call_with_gate`` -- it pre-checks BEFORE the frozen driver's
``Pool.call`` writes the ``<stage>-<attempt>-attempt.json`` record
(precheck-then-write order), so a BLOCK can never leave a stale attempt
marker behind in a crash window. The legacy ``wrap_invoke_with_gate``
(invoke_json layer, which runs AFTER the attempt write) additionally
self-heals on block by removing the attempt marker its own call just wrote.

The gate never injects anything into the frozen review prompt (the P0-B report
goes to the launcher log and the gate record, not into the model call), never
edits the prescreener, and never writes inside the candidate work directory
-- its report lands in a separate launcher-owned state directory. (Sole
exception, C-B1 self-heal: the invoke-layer wrapper deletes the attempt
marker the frozen driver wrote within the very same call when blocking,
restoring the pre-call state; see ``_remove_fresh_attempt_marker``.)

Reserved video-policy interface (adjudication 2026-11-16 17:00): the gate
exposes an opt-in, read-only ``video_policy`` seam for the upcoming
optimization-video-policy-v1 record_video policy module -- any JSON policy
file is surfaced VERBATIM on the gate record and never interpreted here;
enforcement and per-model defaults live entirely in that component. The
prescreener module itself stays policy-agnostic (unchanged).

CLI (standalone / retrospective use):

    python3 -I prescreen_gate.py <candidate-work-dir>... \
        [--prescreener PATH] [--json OUT.json] [--strict-event-hooks] \
        [--warn-mode pass|block] [--video-policy PATH]

Exit codes: 0 = gate PASS (review may proceed), 1 = gate BLOCKED (FAIL, or
WARN under warn_mode=block; repair the builder output first), 2 = gate error.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

DEFAULT_PRESCREENER = Path(__file__).resolve().parent.parent / \
    "optimization-candidate-prescreener-v1" / "prescreen.py"

GATE_SCHEMA = "prescreen-cascade-gate/v1"
REVIEW_STAGE_NAMES = {"review-1", "review"}  # first independent review call

# Builder-side repair header: consumed verbatim by the frozen driver's
# repair channel (run_artifact_validation.py request_extras append) and by
# preparation agents. Findings are appended one per line with file/line.
REPAIR_HEADER = (
    "PRESCREEN GATE (P0-B) blocked this candidate before the independent "
    "review call. Fix every FAIL finding below in the candidate; the six "
    "builder contract v2 clauses map 1:1 to checks C1-C6."
)


class PrescreenBlocked(Exception):
    """Raised into the launcher loop when the gate blocks the review call."""

    def __init__(self, gate_record):
        self.gate_record = gate_record
        super().__init__(gate_record["repair_feedback"]["summary"])


def _load_prescreener(path=None):
    """Import the P0-B prescreener module read-only (it is never modified)."""
    target = Path(path) if path else DEFAULT_PRESCREENER
    if not target.is_file():
        raise FileNotFoundError(f"prescreener not found: {target}")
    spec = importlib.util.spec_from_file_location("p0b_prescreener_frozen_v1", target)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _line_level_feedback(report):
    """One line per blocking finding: check/rule/severity + first evidence."""
    lines = [REPAIR_HEADER]
    for finding in report.get("blocking", []):
        evidence = finding.get("evidence") or []
        first = evidence[0] if evidence else ""
        lines.append("[{}] {} {}: {}{}".format(
            finding.get("check"), finding.get("rule"), finding.get("severity"),
            finding.get("summary"), " | " + first if first else ""))
    return lines


def load_video_policy(path=None):
    """Reserved read seam for optimization-video-policy-v1 (record_video).

    Reads the policy artifact VERBATIM and never interprets it: per-model
    defaults and enforcement live entirely in the video-policy component.
    Absence (no path / no file) is NOT an error -- returns None so the gate
    record simply omits the field. This guarantees a non-conflicting
    integration point for the upcoming component without coupling behavior.
    """
    if not path:
        return None
    target = Path(path)
    if not target.is_file():
        return None
    return json.loads(target.read_text(encoding="utf-8"))


def run_gate(work_dir, *, prescreener_path=None, strict_event_hooks=False,
             warn_mode="pass", record_dir=None, extra=None, video_policy_path=None):
    """Screen one candidate work directory; return the gate record.

    work_dir must be the launcher-path candidate parent (output-<run>/T0XX/CN#N)
    carrying candidate.json (or plan.json) and source/, which is exactly the
    P0-B CandidateCtx layout. No file inside work_dir is written or modified.

    video_policy_path (optional, reserved): surfaced verbatim on the record as
    ``video_policy`` when the file exists; never influences the decision.
    """
    if warn_mode not in ("pass", "block"):
        raise ValueError("warn_mode must be 'pass' or 'block'")
    work = Path(work_dir)
    if not (work / "candidate.json").is_file() and not (work / "plan.json").is_file():
        raise FileNotFoundError(
            f"no builder candidate (candidate.json/plan.json) under {work}")
    prescreener = _load_prescreener(prescreener_path)
    report = prescreener.screen_parent(str(work), strict_event_hooks=strict_event_hooks)

    verdict = report.get("verdict")
    flags = report.get("flags") or []
    has_unverifiable = "SKIPPED_NONVERIFIABLE" in flags
    blocked = verdict == "FAIL" or (verdict == "WARN" and warn_mode == "block")
    record = {
        "schema": GATE_SCHEMA,
        "work_dir": str(work),
        "prescreener": str(Path(prescreener_path) if prescreener_path
                           else DEFAULT_PRESCREENER),
        "strict_event_hooks": strict_event_hooks,
        "warn_mode": warn_mode,
        "prescreen_verdict": verdict,
        "skipped_nonverifiable": has_unverifiable,
        "gate_decision": "BLOCK" if blocked else ("WARN_ESCALATED_TO_HUMAN"
                                                  if verdict == "WARN" else
                                                  "SKIP_ESCALATED_TO_HUMAN"
                                                  if has_unverifiable else "PASS"),
        "needs_human_adjudication": verdict == "WARN" or has_unverifiable,
        "review_call_allowed": not blocked,
        "prescreen_report": report,
        "extra": extra or {},
    }
    video_policy = load_video_policy(video_policy_path)
    if video_policy is not None:
        record["video_policy"] = {
            "source": str(video_policy_path),
            "policy": video_policy,
            "note": ("reserved read-only interface for optimization-video-policy-v1; "
                     "not interpreted by this gate"),
        }
    if blocked:
        record["repair_feedback"] = {
            "channel": "frozen-driver repair (previous_candidate + repair_feedback)",
            "summary": "{} blocking finding(s); review call not sent".format(
                len(report.get("blocking", []))),
            "lines": _line_level_feedback(report),
        }
    if record_dir is not None:
        out = Path(record_dir)
        out.mkdir(parents=True, exist_ok=True)
        name = "gate--" + "--".join(
            part.replace("/", "-") for part in
            work.resolve().parts[-3:]).replace("#", "n") + ".json"
        (out / name).write_text(
            json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return record


def _gate_core(work, name, harness, *, guard, state_dir, prescreener_path,
               strict_event_hooks, warn_mode, enabled, logger, video_policy_path=None):
    """Shared gating core: screen, log, guard-mark, raise PrescreenBlocked.

    Returns the gate record when the review call may proceed; raises
    PrescreenBlocked (after guard marking) when it may not. Non-review calls
    return None without screening.
    """
    is_review = name in REVIEW_STAGE_NAMES
    if enabled is not None and not enabled():
        is_review = False
    if not is_review:
        return None
    record = run_gate(work, prescreener_path=prescreener_path,
                      strict_event_hooks=strict_event_hooks,
                      warn_mode=warn_mode, record_dir=state_dir,
                      extra={"call_name": name, "harness": harness},
                      video_policy_path=video_policy_path)
    if logger is not None:
        logger("prescreen-gate {} -> {} ({})".format(
            record["prescreen_verdict"], record["gate_decision"], work))
    if not record["review_call_allowed"]:
        if guard is not None and hasattr(guard, "mark_review"):
            guard.mark_review(work, None, failure="prescreen_gate_blocked")
        raise PrescreenBlocked(record)
    return record


def wrap_pool_call_with_gate(original_call, *, guard=None, state_dir=None,
                             prescreener_path=None, strict_event_hooks=False,
                             warn_mode="pass", enabled=None, logger=None,
                             video_policy_path=None):
    """Return a ``Pool.call`` wrapper that gates the review call BEFORE the
    frozen driver writes the attempt record (C-B1 fix: precheck-then-write).

    The frozen ``Pool.call`` (actor run_artifact_validation.py) writes
    ``_attempt_path = work/<stage>-<n>-attempt.json`` and only then creates
    the ``invoke_json`` task. Gating at the invoke layer therefore happened
    AFTER the write: a crash in the window between PrescreenBlocked and the
    outer candidate-failure handling left a stale attempt marker that resume
    would treat as a consumed attempt ("transmission budget exhausted"
    instead of the true cause). Compose at the pool layer instead:

        with patch.object(pool, "call",
                          wrap_pool_call_with_gate(pool.call, ...)):
            ...

    On BLOCK the wrapper raises before ``original_call`` runs, so no attempt
    marker can exist (crash-window safe by ordering, no cleanup needed).
    ``_attempt_path``/``_attempt_record`` and every other kwarg pass through
    untouched when the call is allowed.
    """
    async def gated_pool_call(work, prompt, name, harness, timeout, **kwargs):
        _gate_core(work, name, harness,
                   guard=guard, state_dir=state_dir,
                   prescreener_path=prescreener_path,
                   strict_event_hooks=strict_event_hooks,
                   warn_mode=warn_mode, enabled=enabled, logger=logger,
                   video_policy_path=video_policy_path)
        return await original_call(work, prompt, name, harness, timeout, **kwargs)

    return gated_pool_call


def _remove_fresh_attempt_marker(work, name):
    """Self-heal for the legacy invoke-layer wrapper (C-B1 crash window).

    Removes ``work/<name>-attempt.json`` ONLY when it is the marker pool.call
    wrote for the very call now being blocked (no request/failure/process
    artifact for the same name exists), restoring the pre-call state so a
    resume resends the attempt instead of skipping it. Any other file under
    work is untouched; when the marker does not exist this is a no-op.
    """
    work = Path(work)
    marker = work / f"{name}-attempt.json"
    if not marker.is_file():
        return False
    for suffix in ("request", "failure", "process"):
        if (work / f"{name}-{suffix}.json").is_file():
            return False  # a real send/failure record exists: never touch state
    marker.unlink()
    return True


def wrap_invoke_with_gate(original_invoke, *, guard=None, state_dir=None,
                          prescreener_path=None, strict_event_hooks=False,
                          warn_mode="pass", enabled=None, logger=None,
                          video_policy_path=None):
    """Return an invoke_json wrapper that gates the first review call.

    Compose exactly like guarded_runner in the P0-A launcher baseline:

        with patch.object(driver, "invoke_json",
                          wrap_invoke_with_gate(driver.invoke_json, ...)):
            ...

    The wrapper is transport-agnostic: it sees (work, prompt, name, harness,
    timeout, ...) exactly as the frozen driver passes them. Only calls whose
    name is the first independent review call (\"review-1\"/\"review\") are
    gated; build, judgment and adaptive calls pass through untouched. The
    prescreen report is never appended to any model prompt.

    NOTE (C-B1): this layer runs AFTER ``Pool.call`` wrote the attempt
    marker. Prefer ``wrap_pool_call_with_gate`` (precheck-then-write). This
    legacy wrapper self-heals on block by deleting the just-written attempt
    marker (``_remove_fresh_attempt_marker``), so even at this layer a crash
    cannot leave a burned attempt behind.
    """
    async def gated_invoke(work, prompt, name, harness, timeout, **kwargs):
        try:
            _gate_core(work, name, harness,
                       guard=guard, state_dir=state_dir,
                       prescreener_path=prescreener_path,
                       strict_event_hooks=strict_event_hooks,
                       warn_mode=warn_mode, enabled=enabled, logger=logger,
                       video_policy_path=video_policy_path)
        except PrescreenBlocked:
            # The frozen pool.call already wrote work/<name>-attempt.json for
            # THIS call; remove it so resume semantics stay crash-window safe.
            try:
                _remove_fresh_attempt_marker(work, name)
            except OSError:
                pass  # best-effort heal; the pool-layer wrapper avoids the window
            raise
        return await original_invoke(work, prompt, name, harness, timeout, **kwargs)

    return gated_invoke


def main(argv=None):
    parser = argparse.ArgumentParser(description=(
        "HardBench prescreen cascade gate (P3-1): P0-B static screen of the "
        "builder output before the first review call"))
    parser.add_argument("works", nargs="+",
                        help="candidate work dirs (output-<run>/T0XX/CN#N)")
    parser.add_argument("--prescreener", default=str(DEFAULT_PRESCREENER))
    parser.add_argument("--json", help="write combined gate records to this path")
    parser.add_argument("--strict-event-hooks", action="store_true",
                        help="escalate the pure per-frame event-clone pattern to FAIL")
    parser.add_argument("--warn-mode", choices=("pass", "block"), default="pass")
    parser.add_argument("--video-policy", default=None,
                        help="reserved: optimization-video-policy-v1 record_video policy "
                             "file (JSON); surfaced verbatim on the gate record, never "
                             "interpreted or enforced here")
    args = parser.parse_args(argv)

    records, blocked = [], 0
    for work in args.works:
        try:
            record = run_gate(work, prescreener_path=args.prescreener,
                              strict_event_hooks=args.strict_event_hooks,
                              warn_mode=args.warn_mode,
                              video_policy_path=args.video_policy)
        except Exception as exc:  # gate infrastructure error is never a pass
            record = {"work_dir": work, "gate_decision": "ERROR", "error": repr(exc)}
        records.append(record)
        print("=" * 78)
        print("{} -> prescreen={} gate={}".format(
            work, record.get("prescreen_verdict"), record.get("gate_decision")))
        for line in (record.get("repair_feedback") or {}).get("lines", []):
            print("  " + line)
        if record.get("gate_decision") == "BLOCK":
            blocked += 1
    print("=" * 78)
    print("{} candidate(s): {} blocked before review".format(len(records), blocked))
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(records, ensure_ascii=False, indent=1) + "\n",
                       encoding="utf-8")
        print("gate records ->", args.json)
    return 1 if blocked else (2 if any(r.get("gate_decision") == "ERROR" for r in records) else 0)


if __name__ == "__main__":
    sys.exit(main())
