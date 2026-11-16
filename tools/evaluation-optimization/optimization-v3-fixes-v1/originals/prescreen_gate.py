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

The gate never injects anything into the frozen review prompt (the P0-B report
goes to the launcher log and the gate record, not into the model call), never
edits the prescreener, and never writes inside the candidate work directory --
its report lands in a separate launcher-owned state directory.

CLI (standalone / retrospective use):

    python3 -I prescreen_gate.py <candidate-work-dir>... \
        [--prescreener PATH] [--json OUT.json] [--strict-event-hooks] \
        [--warn-mode pass|block]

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


def run_gate(work_dir, *, prescreener_path=None, strict_event_hooks=False,
             warn_mode="pass", record_dir=None, extra=None):
    """Screen one candidate work directory; return the gate record.

    work_dir must be the launcher-path candidate parent (output-<run>/T0XX/CN#N)
    carrying candidate.json (or plan.json) and source/, which is exactly the
    P0-B CandidateCtx layout. No file inside work_dir is written or modified.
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
    blocked = verdict == "FAIL" or (verdict == "WARN" and warn_mode == "block")
    record = {
        "schema": GATE_SCHEMA,
        "work_dir": str(work),
        "prescreener": str(Path(prescreener_path) if prescreener_path
                           else DEFAULT_PRESCREENER),
        "strict_event_hooks": strict_event_hooks,
        "warn_mode": warn_mode,
        "prescreen_verdict": verdict,
        "gate_decision": "BLOCK" if blocked else ("WARN_ESCALATED_TO_HUMAN"
                                                  if verdict == "WARN" else "PASS"),
        "needs_human_adjudication": verdict == "WARN",
        "review_call_allowed": not blocked,
        "prescreen_report": report,
        "extra": extra or {},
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


def wrap_invoke_with_gate(original_invoke, *, guard=None, state_dir=None,
                          prescreener_path=None, strict_event_hooks=False,
                          warn_mode="pass", enabled=None, logger=None):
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
    """
    async def gated_invoke(work, prompt, name, harness, timeout, **kwargs):
        is_review = name in REVIEW_STAGE_NAMES
        if enabled is not None and not enabled():
            is_review = False
        if is_review:
            record = run_gate(work, prescreener_path=prescreener_path,
                              strict_event_hooks=strict_event_hooks,
                              warn_mode=warn_mode, record_dir=state_dir,
                              extra={"call_name": name, "harness": harness})
            if logger is not None:
                logger("prescreen-gate {} -> {} ({})".format(
                    record["prescreen_verdict"], record["gate_decision"], work))
            if not record["review_call_allowed"]:
                if guard is not None and hasattr(guard, "mark_review"):
                    guard.mark_review(work, None, failure="prescreen_gate_blocked")
                raise PrescreenBlocked(record)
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
    args = parser.parse_args(argv)

    records, blocked = [], 0
    for work in args.works:
        try:
            record = run_gate(work, prescreener_path=args.prescreener,
                              strict_event_hooks=args.strict_event_hooks,
                              warn_mode=args.warn_mode)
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
