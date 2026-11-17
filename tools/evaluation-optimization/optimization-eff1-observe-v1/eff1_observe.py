#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EFF-1 Tier-A observer: dual-gate queueing-loss measurement (zero-change).

Implements the r10 v103-forensics field plan (eff1-measurement-plan.md) as a
read-only analyzer over a completed (or partially completed) wave:

  fields f1-f10  ->  metrics M1-M6  ->  M6 binding-constraint verdict

The analyzer NEVER modifies a wave directory; it only reads process/request
mtimes, launch-state call ledgers, validation-status wall clocks and
progress.json spans. It is safe to run on a live run (snapshot semantics:
files read once, best effort per file -- a missing file is recorded, never
fatal).

Usage:
    python3 -I eff1_observe.py <wave-output-dir> <prep-dir> [--json OUT]

Output: human summary on stdout + optional machine JSON.

M6 decision tree (pre-registered, ordered):
    rate-limit incident -> provider-limit bound
    M1 >= 0.8           -> rpm bound
    M4 == 1.0 & M3 < gate -> send_gate bound
    M3 ~= 1 & no cross-parent overlap -> parent-serial structural wall
    otherwise           -> provider duration itself (compare v8a priors)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

UNCONTENDED_GATE_MS = 21.5     # r10 measured baseline f3->f2 (v103)
RPM_INTERVAL_S = 1.0           # 60 rpm global cadence (policy 60/min)
LOCAL_BATCH_PREFLIGHT_S = 3.66 # r10 v103 measurement
LOCAL_PER_PARENT_S = 0.32
LOCAL_PER_STOPPED_S = 1.0
RATE_LIMIT_CODES = (1302, 1308)


def mtime_utc(path: Path) -> float:
    return path.stat().st_mtime


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def collect_calls(wave: Path):
    """f1/f2/f3 per model call + rate-limit incidents (f9)."""
    calls = []
    for proc in sorted(wave.rglob("*-process.json")):
        try:
            d = json.loads(proc.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or "started_at" not in d:
            continue
        inv = proc.parent
        req = inv / "request.json"
        t_wire = mtime_utc(req) if req.is_file() else None
        # attempt marker (review/build stages only; judgment has none: gap G1)
        t_attempt = None
        for sib in proc.parent.glob("*-attempt.json"):
            t_attempt = mtime_utc(sib)
            break
        if t_attempt is None:
            for sib in proc.parent.parent.glob("*-attempt.json"):
                t_attempt = mtime_utc(sib)
                break
        started = d.get("started_at")
        finished = d.get("finished_at")
        def parse(x):
            if x is None:
                return None
            try:
                return datetime.fromisoformat(str(x).replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
        t_start, t_end = parse(started), parse(finished)
        duration = d.get("duration_seconds")
        calls.append({
            "process": str(proc), "kind": proc.name.split("-process")[0],
            "t_start": t_start or (t_wire if t_wire else None),
            "t_end": t_end, "duration": duration,
            "t_wire": t_wire, "t_attempt": t_attempt,
        })
    incidents = 0
    for wire in wave.rglob("*response-wire.bin"):
        head = b""
        try:
            with open(wire, "rb") as fh:
                head = fh.read(4096)
        except OSError:
            continue
        if any(str(c).encode() in head for c in RATE_LIMIT_CODES):
            incidents += 1
    return calls, incidents


def load_gate_state(prep: Path):
    state = {}
    ls = prep / "launch-state.json"
    if ls.is_file():
        try:
            d = json.loads(ls.read_text(encoding="utf-8"))
            state["max_in_flight"] = d.get("send_gate_max_in_flight")
            state["ledger"] = d.get("call_ledger") or []
            state["status"] = d.get("status")
        except (OSError, ValueError):
            pass
    return state


def parent_walls(wave: Path):
    out = {}
    for vs in wave.rglob("validation-status.json"):
        try:
            d = json.loads(vs.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        key = "/".join(vs.parts[-3:-1])
        out[key] = d.get("wall_seconds_this_run")
    return out


def run_span(wave: Path):
    p = wave / "progress.json"
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d.get("wall_seconds_this_run")
    except (OSError, ValueError):
        return None


def metrics(calls, incidents, gate_state, walls, span, gate_limit=4):
    m = {"n_calls": len(calls), "n_rate_limit_incidents": incidents}
    wires = sorted(c["t_wire"] for c in calls if c["t_wire"])
    gaps = [b - a for a, b in zip(wires, wires[1:])]
    rpm_locked = sum(1 for g in gaps if 0.99 <= g <= 1.10)
    m["M1_rpm_lockstep_share"] = round(rpm_locked / len(gaps), 3) if gaps else None
    gate_lags = [(c["t_wire"] - c["t_attempt"]) * 1000 for c in calls
                 if c.get("t_attempt") and c.get("t_wire")]
    m["M2_gate_queue_ms_median"] = (round(statistics.median(gate_lags)
                                          - UNCONTENDED_GATE_MS, 1)
                                    if gate_lags else None)
    durs = [c["duration"] for c in calls if c.get("duration")]
    starts = [c["t_start"] for c in calls if c.get("t_start")]
    ends = [c["t_end"] for c in calls if c.get("t_end")]
    if durs and starts and ends and max(ends) > min(starts):
        m["M3_effective_parallelism"] = round(
            sum(durs) / (max(ends) - min(starts)), 3)
    mif = gate_state.get("max_in_flight")
    m["M4_gate_headroom"] = round(mif / gate_limit, 3) if mif else None
    if span and durs:
        local = LOCAL_BATCH_PREFLIGHT_S + LOCAL_PER_PARENT_S * max(1, len(walls))
        structural_rpm = max(0, len(durs) - 1) * RPM_INTERVAL_S
        m["M5_queue_loss_lower_bound_s"] = round(
            max(0.0, span - sum(durs) - local), 1)
        m["M5_non_rpm_loss_s"] = round(
            max(0.0, span - sum(durs) - local - structural_rpm), 1)
    # M6 decision tree
    verdict = []
    if incidents:
        verdict.append("provider-rate-limit-bound")
    if m.get("M1_rpm_lockstep_share") is not None and m["M1_rpm_lockstep_share"] >= 0.8:
        verdict.append("rpm-bound")
    if m.get("M4_gate_headroom") == 1.0 and (m.get("M3_effective_parallelism") or 0) < gate_limit:
        verdict.append("send_gate-bound")
    if (m.get("M3_effective_parallelism") is not None
            and m["M3_effective_parallelism"] < 1.2 and len(walls) > 1):
        verdict.append("parent-serial-structural (not a gate defect)")
    m["M6_binding_constraints"] = verdict or ["provider-duration (check v8a priors)"]
    return m


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("wave", help="wave output dir, e.g. output-p6wave1-v106")
    ap.add_argument("prep", help="prep dir containing launch-state.json")
    ap.add_argument("--json", help="optional machine JSON out path")
    ap.add_argument("--gate-limit", type=int, default=4)
    args = ap.parse_args()

    wave, prep = Path(args.wave), Path(args.prep)
    if not wave.is_dir():
        print("wave dir not found: %s" % wave, file=sys.stderr)
        return 3
    calls, incidents = collect_calls(wave)
    gate_state = load_gate_state(prep)
    walls = parent_walls(wave)
    span = run_span(wave)
    m = metrics(calls, incidents, gate_state, walls, span, args.gate_limit)
    m["f10_parent_walls"] = walls
    m["g7_run_wall_s"] = span
    m["f4_send_gate_max_in_flight"] = gate_state.get("max_in_flight")
    m["f5_ledger_len"] = len(gate_state.get("ledger") or [])

    print("EFF-1 Tier-A observation for %s" % wave.name)
    print("  calls=%d  rate-limit incidents=%d  ledger=%d  gate max-in-flight=%s"
          % (m["n_calls"], m["n_rate_limit_incidents"], m["f5_ledger_len"],
             m["f4_send_gate_max_in_flight"]))
    for k in ("M1_rpm_lockstep_share", "M2_gate_queue_ms_median",
              "M3_effective_parallelism", "M4_gate_headroom",
              "M5_queue_loss_lower_bound_s", "M5_non_rpm_loss_s"):
        if m.get(k) is not None:
            print("  %s = %s" % (k, m[k]))
    print("  M6 binding constraints: %s" % ", ".join(m["M6_binding_constraints"]))
    if args.json:
        Path(args.json).write_text(
            json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        print("  json -> %s" % args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
