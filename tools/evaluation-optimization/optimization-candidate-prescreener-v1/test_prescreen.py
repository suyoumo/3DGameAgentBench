#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Test suite for prescreen.py (backfill expectations baked in).

Run either way:
    python3 -I test_prescreen.py
    pytest -q test_prescreen.py

All historical outputs are read read-only; nothing outside
optimization-candidate-prescreener-v1/ is written.
"""

import hashlib
import json
import math
import os
import sys
import tempfile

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


# ------------------------------------------------- C5 severity split (r11-c5)
# beyond-preset-whitelist was downgraded FAIL->WARN: on the full three-group
# replay (284 approved control + 9 Q1 rejected + 59 supplementary rejected)
# it never fired on any review-rejected candidate (0/68) while FAIL-blocking
# the approved T021/H10 control 25x for a full-state reset mirroring the
# source's own serve reset.  behavior-override and unreachable-state-preset
# KEEP FAIL -- both carry real review-rejection precedents.

def test_approved_t021_h10_whitelist_downgraded_to_warn():
    rep = screen("output-minimax-step-recovery-pool-1-v11b/T021/H10")
    assert rep["verdict"] == "WARN"  # r11-c5: was FAIL (the whitelist rule's only approved-control block)
    wl = [f for c in rep["checks"] for f in c["findings"]
          if f["rule"] == "beyond-preset-whitelist"]
    assert wl and all(f["severity"] == "WARN" for f in wl)
    assert not fired_fail(rep)


def test_c5_severity_split_synthetic():
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T991")
        _make_candidate(parent, sources={"index.html": (
            "var S = { hull: 3, panicT: 0, ai: 1 };\n"
            "function tick(dt) { S.panicT += dt; }\n")},
                        prepare_js="S.hull = 5; S.ai = null; S.panicT = -303;")
        spec_path = os.path.join(tmp, "repo-root", "step-specifications", "T991.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump({"detailed_rubrics": {"rubrics": [
                {"criterion_id": "H01", "atoms": [
                    {"id": "a1", "contract": {"cases": ["仅预置舰位/朝向/速度"],
                                              "evidence": []}}]}]}}, fh)
        rep = ps.screen_parent(parent)
        # behavior and unreachable precedents keep their capital charge
        assert ("C5", "behavior-override") in fired_fail(rep)          # S.ai = null
        assert ("C5", "unreachable-state-preset") in fired_fail(rep)   # panicT = -303 vs init-0-only-+=
        # the no-precedent whitelist rule is now a reviewable warning only
        assert ("C5", "beyond-preset-whitelist") in fired_rules(rep)   # hull not in 舰位/朝向/速度 whitelist
        assert ("C5", "beyond-preset-whitelist") not in fired_fail(rep)
        wl = [f for c in rep["checks"] for f in c["findings"]
              if f["rule"] == "beyond-preset-whitelist"]
        assert all(f["severity"] == "WARN" for f in wl)
        assert rep["verdict"] == "FAIL"  # still blocks via the two precedent rules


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


# ------------------------------------------------- spec-unavailable regression (C-P6)
# Generic synthetic fixtures: any new batch task reproduces the channel --
# a spec that is missing / unparseable / lacks this criterion's rubric must
# yield explicit SKIP rows, the SKIPPED_NONVERIFIABLE flag and CLI exit 3,
# never a vacuous all-green report.

def _make_candidate(parent, sources=None, evidence=None, observe_js="return { events: [] };",
                    prepare_js=None):
    os.makedirs(parent, exist_ok=True)
    for rel, text in (sources or {}).items():
        path = os.path.join(parent, "source", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    scenario = {"id": "s1", "observe_js": observe_js,
                "source_evidence": evidence or [],
                "atomic_checks": [{"atom_id": "a1"}]}
    if prepare_js is not None:
        scenario["prepare_js"] = prepare_js
    candidate = {"scenarios": [scenario], "insertions": []}
    with open(os.path.join(parent, "candidate.json"), "w", encoding="utf-8") as fh:
        json.dump(candidate, fh, ensure_ascii=False)


def _make_repo_root(tmp, task_id):
    """Synthetic repo root whose step-specifications/ pins _repo_root()."""
    root = os.path.join(tmp, "repo-root")
    os.makedirs(os.path.join(root, "step-specifications"), exist_ok=True)
    return os.path.join(root, "out-run", task_id, "H01")


def _sev_map(rep):
    return {c["id"]: c["severity"] for c in rep["checks"]}


def test_spec_missing_yields_skip_not_pass():
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T998")
        _make_candidate(parent)  # no step-specifications/T998.json anywhere
        rep = ps.screen_parent(parent)
        sevs = _sev_map(rep)
        assert rep["spec_loaded"] is False
        assert sevs["C4"] == "SKIP" and sevs["C5"] == "SKIP" and sevs["C6"] == "SKIP"
        assert rep["verdict"] == "SKIP"  # NOT PASS: unverifiable is not green
        assert rep["skipped_nonverifiable"] is True
        assert "SKIPPED_NONVERIFIABLE" in rep["flags"]
        reason = rep["spec_unavailable_reason"]
        assert reason.startswith("spec_unavailable:")
        skip_rows = [f for c in rep["checks"] if c["id"] == "C4" for f in c["findings"]]
        assert any("spec_unavailable" in e for f in skip_rows for e in f["evidence"])
        # spec-independent checks keep running
        assert sevs["C1"] in ("PASS", "NOTE") and sevs["C2"] in ("PASS", "NOTE")


def test_spec_parse_failure_yields_skip_not_pass():
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T997")
        _make_candidate(parent)
        spec_path = os.path.join(tmp, "repo-root", "step-specifications", "T997.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            fh.write('{"detailed_rubrics": {"rubrics": [BROKEN JSON')
        rep = ps.screen_parent(parent)
        assert rep["spec_loaded"] is False
        sevs = _sev_map(rep)
        assert sevs["C4"] == "SKIP" and sevs["C5"] == "SKIP" and sevs["C6"] == "SKIP"
        assert "failed to load/parse" in rep["spec_unavailable_reason"]
        assert rep["verdict"] == "SKIP"


def test_spec_without_matching_rubric_yields_skip():
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T996")
        _make_candidate(parent)
        spec_path = os.path.join(tmp, "repo-root", "step-specifications", "T996.json")
        with open(spec_path, "w", encoding="utf-8") as fh:
            json.dump({"detailed_rubrics": {"rubrics": [
                {"criterion_id": "H99", "atoms": [
                    {"id": "a1", "contract": {"evidence": [{"kind": "event"}]}}]}]}}, fh)
        rep = ps.screen_parent(parent)
        sevs = _sev_map(rep)
        assert sevs["C4"] == "SKIP"
        assert "no rubric for criterion" in rep["spec_unavailable_reason"]


def test_cli_exit_code_3_when_unverifiable():
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T995")
        _make_candidate(parent)
        rc = ps.main([parent])
        assert rc == 3  # not 0: SKIP is distinguishable from green at the CLI


# ------------------------------------------------- sha-pin path derivation (C-P1)
# A pin must be verified against the file the evidence references (any
# manifest entry, not a hardcoded index.html), with a source-tree fallback.

def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_sha_pin_verifies_referenced_file_not_hardcoded_index():
    index_html = "<html>entry</html>"
    app_js = "function tick() { return 1; }"
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T994")
        _make_candidate(parent, sources={"index.html": index_html, "assets/app.js": app_js})
        # correct pin of a NON-index asset file, referenced by path -> clean
        c1_ok = _c1_for(parent, ["assets/app.js sha256=%s — pinned asset" % _sha(app_js)])
        assert not [f for f in c1_ok if f["rule"].startswith("sha-pin")]
        # pin references index.html but carries the asset's hash -> FAIL (漏报 closed)
        c1_wrong = _c1_for(parent, ["index.html sha256=%s — wrong file's hash" % _sha(app_js)])
        rules = [f["rule"] for f in c1_wrong if f["rule"].startswith("sha-pin")]
        assert rules == ["sha-pin-mismatch"]
        mismatch = [f for f in c1_wrong if f["rule"] == "sha-pin-mismatch"][0]
        assert any("index.html" in e for e in mismatch["evidence"])
        # unpinned hash matching no supplied file, no path token -> WARN (not silent)
        stranger = hashlib.sha256(b"unrelated-bytes").hexdigest()
        c1_lost = _c1_for(parent, ["sha256=%s — unattributed pin" % stranger])
        assert [f["rule"] for f in c1_lost if f["rule"].startswith("sha-pin")] == ["sha-pin-unresolved"]


def _c1_for(parent, evidence):
    """Re-screen with the given source_evidence, returning C1 findings."""
    with open(os.path.join(parent, "candidate.json"), encoding="utf-8") as fh:
        candidate = json.load(fh)
    candidate["scenarios"][0]["source_evidence"] = evidence
    with open(os.path.join(parent, "candidate.json"), "w", encoding="utf-8") as fh:
        json.dump(candidate, fh, ensure_ascii=False)
    rep = ps.screen_parent(parent)
    return [f for c in rep["checks"] if c["id"] == "C1" for f in c["findings"]]


def test_sha_pin_single_file_source_keeps_fail_on_mismatch():
    index_html = "<html>only entry</html>"
    with tempfile.TemporaryDirectory() as tmp:
        parent = _make_repo_root(tmp, "T993")
        _make_candidate(parent, sources={"index.html": index_html},
                        evidence=["index.html sha256=%s — correct" % _sha(index_html)])
        rep = ps.screen_parent(parent)
        assert not [f for c in rep["checks"] for f in c["findings"]
                    if f["rule"].startswith("sha-pin")]
        wrong = hashlib.sha256(b"not-the-file").hexdigest()
        c1 = _c1_for(parent, ["index.html sha256=%s — stale pin" % wrong])
        assert [f["rule"] for f in c1 if f["rule"].startswith("sha-pin")] == ["sha-pin-mismatch"]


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
