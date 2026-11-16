#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backfill verification for the candidate pre-screener (P0-B deliverable 2).

Runs prescreen.py over the reconstructed Q1 rejection set (9 first-review
rejected candidates of this session) plus the approved set named in the task
brief, and emits the capture / false-positive matrix with issue-level mapping.

Ground truth (review-1-parsed.json verdicts, read-only):
  REJECTED (9):  output-minimax2-t012-duo-v85/T012/H09      (2 issues)
                 output-minimax2-t012-duo-v87/T012/H12      (3 issues)
                 output-glm-t021-h02-v87/T021/H02           (2 issues)
                 output-glm-t021-h02-v88/T021/H02           (2 issues)
                 output-glm-next3-v90/T010/C6#1             (5 issues)
                 output-minimax2-t012-h12-v90/T012/H12      (3 issues)
                 output-minimax2-next3-v92/T021/H12         (2 issues)
                 output-minimax-t027-c7-11-v93/T027/C7#11   (6 issues)
                 output-glm-next3-v95/T017/C6#1             (3 issues)
  APPROVED (3):  output-minimax2-t012-duo-v87/T012/H09  (brief: "T012/H09 v87")
                 output-glm-t021-trio-v85/T021/C5#7     (brief: "T021 trio v87
                                                          的 C5#7" - no trio-v87
                                                          output exists; the trio
                                                          lineage's latest
                                                          approved C5#7 is v85)
                 output-glm-duo-v97/T017/C6#8            (brief: "duo v97 的 C6#8")
  RULE VALIDATION: output-minimax-t151-c5-1-v74/T151/C5#1 (judgment-stage
                   rejection; validates the C4 event-log rule)

Zero API, zero credentials, read-only on history; writes only
reports/backfill-summary.json next to this script.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import importlib.util

_spec = importlib.util.spec_from_file_location("prescreen", os.path.join(HERE, "prescreen.py"))
prescreen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prescreen)

ROOT = os.path.dirname(HERE)  # hardbench35-final-20261111

REJECTED = [
    ("output-minimax2-t012-duo-v85/T012/H09", [
        (1, "C4", "per-frame-vs-host-sampler", "逐帧 case vs 50 ms host sampler"),
        (2, "C6", "flight-window-unshot", "images only before/at press/after terminal 4 s wait"),
    ]),
    ("output-minimax2-t012-duo-v87/T012/H12", [
        (1, None, None, "Q not bound to bare-sail precondition (gated-wait binding) - not in v1 rules"),
        (2, None, None, "chain clearance < bounding radius (needs boom-swing sim) - not in v1 rules"),
        (3, None, None, "native contact coords not recorded (evidence depth) - not in v1 rules"),
    ]),
    ("output-glm-t021-h02-v87/T021/H02", [
        (1, None, None, "per-serve landing geometry never captured - not in v1 rules"),
        (2, "C1", "quote-not-exact", "S13/S14/S21 non-exact quotes"),
    ]),
    ("output-glm-t021-h02-v88/T021/H02", [
        (1, "C2", "per-frame-adapter-hook", "adapter capture hook feeding 'event' kind (divergent ruling; WARN default, FAIL under --strict-event-hooks)"),
        (2, None, None, "summary prose accuracy - not machine-checkable"),
    ]),
    ("output-glm-next3-v90/T010/C6#1", [
        (1, None, None, "scripted drive stalls (needs drive simulation) - not in v1 rules"),
        (2, None, None, "Run B stall - same class"),
        (3, None, None, "carve pulse gating - same class"),
        (4, None, None, "re-enter trigger zone coverage (track-level) - not in v1 rules"),
        (5, None, None, "ordering observation minor - not in v1 rules"),
    ]),
    ("output-minimax2-t012-h12-v90/T012/H12", [
        (1, "C3", "GEO-001", "bearing 301.4deg vs port beam 270deg exceeds 30deg gun arc"),
        (2, "C5", "behavior-override", "S.ai = null beyond permitted presets"),
        (3, None, None, "per-ball trajectory coverage in screenshot I/O gap - partially out of v1 scope"),
    ]),
    ("output-minimax2-next3-v92/T021/H12", [
        (1, "C3", "GEO-002", "POST_Z=4.525 vs source net-post cylinders at +/-5.4"),
        (2, "C2", "per-frame-adapter-hook", "per-frame __h12.tick event logging from event-processing path"),
    ]),
    ("output-minimax-t027-c7-11-v93/T027/C7#11", [
        (1, "C2", "engine-wrap-on-load", "createWorld wrapper active on load, mutates every world"),
        (2, "C5", "unreachable-state-preset", "panicT=-303 not a source-reachable state"),
        (3, None, None, "obsidian route not source-grounded (needs water-flow sim) - not in v1 rules"),
        (4, None, None, "no rendered capture bracketing the 340 s boundary - C6 rule scope is flight-class only"),
        (5, "C4", "cadence-gaps", "每0.1s continuous observation vs collection gaps (WARN)"),
        (6, "C1", "cited-artifact-missing", "cites unsupplied offline-runs/recon-T027-11"),
    ]),
    ("output-glm-next3-v95/T017/C6#1", [
        (1, "C3", "ACQ-003", "keys cleared by classifyRace on every Enter; KeyW held once across 6 Enters"),
        (2, None, None, "inverted steering until_js - not in v1 rules"),
        (3, None, None, "pacing margin - not in v1 rules"),
    ]),
]

APPROVED = [
    "output-minimax2-t012-duo-v87/T012/H09",
    "output-glm-t021-trio-v85/T021/C5#7",
    "output-glm-duo-v97/T017/C6#8",
]

RULE_VALIDATION = [
    ("output-minimax-t151-c5-1-v74/T151/C5#1", "C4", "kind-event-log-unread",
     "judgment-stage rejection: S.log exported (L2702) but projection never read it"),
]


def run(parent, strict=False):
    return prescreen.screen_parent(os.path.join(ROOT, parent), strict_event_hooks=strict)


def main():
    matrix = {"rejected": [], "approved": [], "rule_validation": []}
    captured_strict = captured_lenient = 0
    issues_total = issues_captured = issues_partial = 0

    for parent, issues in REJECTED:
        rep = run(parent)
        fired = {(f["check"], f["rule"]): f["severity"]
                 for c in rep["checks"] for f in c["findings"] if f["severity"] in ("FAIL", "WARN")}
        rows = []
        for no, chk, rule, note in issues:
            issues_total += 1
            if chk is None:
                rows.append({"issue": no, "mapped_check": None, "status": "outside-v1-rules", "note": note})
                continue
            sev = fired.get((chk, rule))
            if sev == "FAIL":
                status, col = "captured-FAIL", sev
                issues_captured += 1
            elif sev == "WARN":
                status, col = "captured-WARN", sev
                issues_partial += 1
            else:
                status, col = "missed", None
            rows.append({"issue": no, "mapped_check": chk + "/" + rule, "status": status, "note": note})
        has_fail = any(v == "FAIL" for v in fired.values())
        has_any = bool(fired)
        captured_strict += has_fail
        captured_lenient += has_any
        matrix["rejected"].append({
            "parent": parent, "review_verdict": "REJECTED",
            "screener_verdict": rep["verdict"],
            "captured_strict_FAIL": has_fail, "captured_lenient": has_any,
            "fired": sorted("%s/%s:%s" % (c, r, s) for (c, r), s in fired.items()),
            "issues": rows,
        })

    fp_fail = fp_warn = 0
    for parent in APPROVED:
        rep = run(parent)
        fired = ["%s/%s" % (f["check"], f["rule"]) for c in rep["checks"] for f in c["findings"]
                 if f["severity"] == "FAIL"]
        warned = ["%s/%s" % (f["check"], f["rule"]) for c in rep["checks"] for f in c["findings"]
                  if f["severity"] == "WARN"]
        fp_fail += bool(fired)
        fp_warn += bool(warned)
        matrix["approved"].append({
            "parent": parent, "review_verdict": "APPROVED",
            "screener_verdict": rep["verdict"],
            "false_positive_FAIL": bool(fired), "gray_zone_WARN": warned,
        })

    for parent, chk, rule, note in RULE_VALIDATION:
        rep = run(parent)
        fired = any(f["rule"] == rule and f["severity"] == "FAIL" for c in rep["checks"] for f in c["findings"])
        matrix["rule_validation"].append({"parent": parent, "rule": rule, "fired_FAIL": fired, "note": note})

    n = len(REJECTED)
    matrix["metrics"] = {
        "capture_rate_strict_FAIL": "%d/%d (%.1f%%)" % (captured_strict, n, 100.0 * captured_strict / n),
        "capture_rate_lenient_FAIL_or_WARN": "%d/%d (%.1f%%)" % (captured_lenient, n, 100.0 * captured_lenient / n),
        "issue_level": {"total": issues_total, "captured_FAIL": issues_captured,
                        "captured_WARN": issues_partial,
                        "outside_v1_rules": issues_total - issues_captured - issues_partial},
        "false_positive_rate_FAIL_on_approved": "%d/%d (%.1f%%)" % (fp_fail, len(APPROVED), 100.0 * fp_fail / len(APPROVED)),
        "gray_zone_WARN_on_approved": "%d/%d" % (fp_warn, len(APPROVED)),
        "note": "rejected-set verdicts re-verified read-only from review-1-parsed.json; "
                "brief's 'T021 trio v87 C5#7' mapped to output-glm-t021-trio-v85 (latest approved trio C5#7; "
                "no output-glm-t021-trio-v87 exists); brief's 'T012/H09 v86 image-timing precedent' verified on "
                "output-minimax2-t012-duo-v85 review issue 2 (v86 review approved)",
    }

    out = os.path.join(HERE, "reports", "backfill-summary.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(matrix, fh, ensure_ascii=False, indent=1)

    print("== REJECTED set (capture) ==")
    for row in matrix["rejected"]:
        print("  %-42s %-5s captured=%s" % (row["parent"], row["screener_verdict"],
                                            row["captured_strict_FAIL"] or ("WARN-only" if row["captured_lenient"] else "no")))
    m = matrix["metrics"]
    print("capture(>=1 FAIL): %s   capture(>=1 FAIL/WARN): %s" % (
        m["capture_rate_strict_FAIL"], m["capture_rate_lenient_FAIL_or_WARN"]))
    print("issue-level: %s" % m["issue_level"])
    print("== APPROVED set (false positives) ==")
    for row in matrix["approved"]:
        print("  %-42s %-5s FP(FAIL)=%s WARN=%s" % (row["parent"], row["screener_verdict"],
                                                    row["false_positive_FAIL"], row["gray_zone_WARN"]))
    print("FP rate (FAIL on approved): %s   gray-zone WARN: %s" % (
        m["false_positive_rate_FAIL_on_approved"], m["gray_zone_WARN_on_approved"]))
    print("== RULE VALIDATION (extra) ==")
    for row in matrix["rule_validation"]:
        print("  %-42s %s fired_FAIL=%s" % (row["parent"], row["rule"], row["fired_FAIL"]))
    print("summary ->", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
