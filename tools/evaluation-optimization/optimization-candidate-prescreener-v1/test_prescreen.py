#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Test suite for prescreen.py (backfill expectations baked in).

Run either way:
    python3 -I test_prescreen.py
    pytest -q test_prescreen.py

All historical outputs are read read-only; nothing outside
optimization-candidate-prescreener-v1/ is written.
"""

import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

import importlib.util

_spec = importlib.util.spec_from_file_location("prescreen", os.path.join(HERE, "prescreen.py"))
ps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ps)


def screen(rel):
    return ps.screen_parent(os.path.join(ROOT, rel))


def fired_rules(rep, severity=("FAIL", "WARN")):
    return {(f["check"], f["rule"]) for c in rep["checks"] for f in c["findings"]
            if f["severity"] in severity}


def fired_fail(rep):
    return fired_rules(rep, ("FAIL",))


# ---------------------------------------------------------------- helpers

def test_observe_keys_styles():
    assert ps.observe_keys("(function () { return { phase: s.phase, events: [] }; })()") == ["phase", "events"]
    assert ps.observe_keys("({phase:window.__arena_state.phase,race_index:1})")[:2] == ["phase", "race_index"]
    assert ps.observe_keys("window.__evalH09.snapshot()") == []
    assert ps.observe_keys(None) == []


def test_norm_key():
    assert ps.norm_key("KeyW") == "w"
    assert ps.norm_key("ArrowUp") == "arrowup"
    assert ps.norm_key("Enter") == "enter"
    assert ps.norm_key(None) == ""


def test_bearing_math_matches_reviewer():
    # T012/H12 v90 fixture: shooter P(0,0,h0), target S(-27.3,-16.7): the review
    # computed bearing ~301.4deg vs port beam 270deg -> 31.4deg off the 30deg arc
    brg = ps.wrap360(math.degrees(math.atan2(-27.3, -( -16.7))))
    dmin = min(abs(ps.ang_diff(brg, ps.wrap360(0 - 90))), abs(ps.ang_diff(brg, ps.wrap360(0 + 90))))
    assert abs(brg - 301.5) < 0.15  # reviewer text: ~301.4 (same computation, rounding)
    assert abs(dmin - 31.4) < 0.2 and dmin > 30.0


# ---------------------------------------------------------------- capture (rejected set)

def test_rej_t012_h09_v85_captured():
    rep = screen("output-minimax2-t012-duo-v85/T012/H09")
    assert rep["verdict"] == "FAIL"
    assert ("C4", "per-frame-vs-host-sampler") in fired_fail(rep)   # issue 1
    assert ("C6", "flight-window-unshot") in fired_fail(rep)        # issue 2


def test_rej_h02_v87_quote_misses():
    rep = screen("output-glm-t021-h02-v87/T021/H02")
    n = sum(1 for c in rep["checks"] for f in c["findings"]
            if f["rule"] == "quote-not-exact" and f["severity"] == "FAIL")
    assert n == 3  # S13/S14/S21 exactly as the review listed


def test_rej_h02_v88_hook_divergence():
    rep = screen("output-glm-t021-h02-v88/T021/H02")
    assert rep["verdict"] == "WARN"  # pure clone: gray zone by default
    assert ("C2", "per-frame-adapter-hook") in fired_rules(rep)
    strict = ps.screen_parent(os.path.join(ROOT, "output-glm-t021-h02-v88/T021/H02"), strict_event_hooks=True)
    assert strict["verdict"] == "FAIL"  # --strict-event-hooks applies the v88 ruling


def test_rej_t012_h12_v90_geo_and_fixture():
    rep = screen("output-minimax2-t012-h12-v90/T012/H12")
    assert ("C3", "GEO-001") in fired_fail(rep)          # issue 1: 301.5deg vs 30deg arc
    assert ("C5", "behavior-override") in fired_fail(rep)  # issue 2: S.ai = null
    geo = [f for c in rep["checks"] for f in c["findings"] if f["rule"] == "GEO-001"][0]
    assert "31." in geo["summary"] or "31." in " ".join(geo["evidence"])


def test_rej_t021_h12_v92_post_geometry():
    rep = screen("output-minimax2-next3-v92/T021/H12")
    assert ("C3", "GEO-002") in fired_fail(rep)             # issue 1: POST_Z 4.525 vs 5.4
    assert ("C2", "per-frame-adapter-hook") in fired_fail(rep)  # issue 2: per-frame tick logging (impure: applyFixture)


def test_rej_t027_v93_multi():
    rep = screen("output-minimax-t027-c7-11-v93/T027/C7#11")
    assert ("C2", "engine-wrap-on-load") in fired_fail(rep)       # issue 1: createWorld wrap
    assert ("C5", "unreachable-state-preset") in fired_fail(rep)  # issue 2: panicT=-303
    assert ("C1", "cited-artifact-missing") in fired_fail(rep)    # issue 6: offline-runs ref


def test_rej_t017_c6_1_v95_throttle():
    rep = screen("output-glm-next3-v95/T017/C6#1")
    assert ("C3", "ACQ-003") in fired_fail(rep)  # issue 1: KeyW once across 6 Enters


def test_rej_known_gaps_are_clean():
    # the two simulation-class rejections are honestly NOT captured by v1 rules
    assert screen("output-minimax2-t012-duo-v87/T012/H12")["verdict"] == "NOTE"
    assert screen("output-glm-next3-v90/T010/C6#1")["verdict"] == "NOTE"


# ---------------------------------------------------------------- false positives (approved set)

def test_approved_h09_v87_no_blocking():
    rep = screen("output-minimax2-t012-duo-v87/T012/H09")
    assert rep["verdict"] in ("PASS", "NOTE")
    assert not fired_fail(rep)


def test_approved_c5_7_trio_v85_gray_zone_only():
    rep = screen("output-glm-t021-trio-v85/T021/C5#7")
    assert not fired_fail(rep)                       # zero blocking findings
    assert ("C2", "per-frame-adapter-hook") in fired_rules(rep)  # documented divergence


def test_approved_c6_8_v97_no_blocking():
    rep = screen("output-glm-duo-v97/T017/C6#8")
    assert rep["verdict"] in ("PASS", "NOTE")
    assert not fired_fail(rep)


# ---------------------------------------------------------------- rule validation (bonus)

def test_t151_v74_event_log_rule():
    rep = screen("output-minimax-t151-c5-1-v74/T151/C5#1")
    assert ("C4", "kind-event-log-unread") in fired_fail(rep)


# ---------------------------------------------------------------- aggregate metrics

def test_backfill_metrics():
    with open(os.path.join(HERE, "reports", "backfill-summary.json"), encoding="utf-8") as fh:
        m = json.load(fh)["metrics"]
    assert m["capture_rate_strict_FAIL"].startswith("6/9")
    assert m["capture_rate_lenient_FAIL_or_WARN"].startswith("7/9")
    assert m["false_positive_rate_FAIL_on_approved"].startswith("0/3")


def _run_all():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    bad = 0
    for fn in fns:
        try:
            fn()
            print("PASS %s" % fn.__name__)
        except AssertionError as exc:
            bad += 1
            print("FAIL %s: %r" % (fn.__name__, exc))
        except Exception as exc:  # noqa: BLE001
            bad += 1
            print("ERROR %s: %r" % (fn.__name__, exc))
    print("%d/%d tests passed" % (len(fns) - bad, len(fns)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(_run_all())
