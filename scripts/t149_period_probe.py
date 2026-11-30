"""Calibrate T149's period measurement. Does not publish or change benchmark scores."""
from __future__ import annotations

import argparse
import asyncio
import json
from itertools import groupby
from math import isfinite
from pathlib import Path


MIN_PERIOD_MS = 3500
MAX_PERIOD_MS = 4500
MAX_SAMPLE_GAP_MS = 200
OBSERVE = """(() => {
    const s = window.__arena_state;
    return {
        phase: s.gameState, wind: s.windActive,
        bridgeLoad: s.bridge2Load ?? (s.totalLoadOnBridge === 0 ? 0 : null),
        z: s.bridge2Particles?.[5]?.z
    };
})()"""


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _clock(obj, field):
    return (obj.get(field) or {}).get("monotonic_ms")


def measure_period(row: dict) -> dict:
    def unknown(reason, **details):
        return {"status": "UNKNOWN", "reason": reason, **details}

    prep = row.get("preparation") or {}
    if prep.get("expression") != "null" or prep.get("validated") is not True:
        return unknown("unverified_preparation")
    if row.get("errors") or row.get("console_errors"):
        return unknown("capture_errors")
    actions = row.get("actions", [])
    if (len(actions) != 2 or actions[0].get("action", {}).get("kind") != "press"
            or actions[0].get("action", {}).get("key") != "Enter"
            or actions[1].get("action", {}).get("kind") != "wait"):
        return unknown("missing_native_start_or_wait")
    start, end = (_clock(actions[1], field) for field in ("host_start", "host_end"))
    if not (_number(start) and _number(end) and start < end):
        return unknown("invalid_window_clock")

    points = []
    for index, sample in enumerate(row.get("samples", [])):
        if sample.get("stage") != "sample" or sample.get("action_index") != 1:
            return unknown("unexpected_sample_scope")
        state = sample.get("state") or {}
        if state.get("phase") != "playing" or state.get("wind") is not True:
            return unknown("wind_or_playing_window_not_established")
        load = state.get("bridgeLoad")
        if not _number(load) or load != 0:
            return unknown("unloaded_bridge_not_established")
        z = state.get("z")
        if not _number(z):
            return unknown("missing_particle_z")
        interval = (sample.get("capture") or {}).get("observation") or {}
        lo, hi = (_clock(interval, field) for field in ("host_start", "host_end"))
        if not (_number(lo) and _number(hi) and start <= lo <= hi <= end
                and (not points or points[-1][2] < lo)):
            return unknown("invalid_sample_clock")
        points.append((index, lo, hi, z))
    if len(points) < 3:
        return unknown("insufficient_samples")
    # Include query duration and the edges of the wait, not just sample-to-sample midpoints.
    max_gap = max(points[0][2] - start, end - points[-1][1],
                  *(right[2] - left[1] for left, right in zip(points, points[1:])))
    if max_gap > MAX_SAMPLE_GAP_MS:
        return unknown("sampling_gap", max_gap_ms=round(max_gap, 3))

    # Equal adjacent maxima count once. Do not promote an endpoint into a peak.
    runs = [list(group) for _, group in groupby(points, key=lambda point: point[3])]
    peaks = [
        (i, current[0][0], current[-1][0], left[-1][1], right[0][2], current[0][3])
        for i, (left, current, right) in enumerate(zip(runs, runs[1:], runs[2:]), start=1)
        if left[0][3] < current[0][3] > right[0][3]
    ]
    if len(peaks) < 3:
        return unknown("insufficient_peaks", peak_count=len(peaks))

    # Small reversals in an otherwise large swing make the peak detector ambiguous.
    span = max(point[3] for point in points) - min(point[3] for point in points)
    for left, right in zip(peaks, peaks[1:]):
        trough = min(run[0][3] for run in runs[left[0] + 1:right[0]])
        if min(left[-1], right[-1]) - trough < span * 0.1:
            return unknown("ambiguous_peaks", peak_count=len(peaks))
    first, last = peaks[0], peaks[-1]
    cycles = len(peaks) - 1
    # The mean of all adjacent peak intervals telescopes to (last - first) / cycles.
    low = (last[3] - first[4]) / cycles
    high = (last[4] - first[3]) / cycles
    status = "UNKNOWN"
    if MIN_PERIOD_MS <= low <= high <= MAX_PERIOD_MS:
        status = "PASS"
    elif high < MIN_PERIOD_MS or low > MAX_PERIOD_MS:
        status = "FAIL"
    return {
        "status": status,
        "reason": "period_bounds_overlap_threshold" if status == "UNKNOWN" else "period_measured",
        "peak_sample_ranges": [[first_sample, last_sample] for _, first_sample, last_sample, *_ in peaks],
        "mean_period_ms": round((low + high) / 2, 3),
        "period_bounds_ms": [round(low, 3), round(high, 3)],
        "max_gap_ms": round(max_gap, 3),
    }


async def capture(game, output, *, no_enter=False):
    from app.services.scene_harness import Plan, execute_plan, validate_captured_runtime

    plan = Plan.model_validate({
        "version": 1, "summary": "T149 period diagnostic", "insertions": [],
        "scenarios": [{
            "id": "wind", "criterion_id": "C5#R06", "goal": "Measure unloaded bridge 2",
            "tests": "Observe center particle z during the native wind", "dimension": "behavior",
            "forbidden": ["No state writes or clock controls"], "source_evidence": ["index.html"],
            "transport": "http", "boot_js": "window.__arena_state != null",
            "prepare_js": "null", "ready_js": "true", "observe_js": OBSERVE,
            "actions": ([{"kind": "press", "key": "Enter"}] if not no_enter else [])
            + [{"kind": "wait", "ms": 2000 if no_enter else 16000}],
            "sample_interval_ms": 65,
        }],
    })
    output.mkdir(parents=True, exist_ok=False)
    (output / "plan.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    runtime = await execute_plan(game.resolve(), "index.html", plan, output, record_video=False)
    validate_captured_runtime(plan, runtime, output, record_video=False)
    return runtime


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="command", required=True)
    replay = command.add_parser("replay")
    replay.add_argument("runtime", type=Path)
    live = command.add_parser("capture")
    live.add_argument("game", type=Path)
    live.add_argument("output", type=Path)
    live.add_argument("--no-enter", action="store_true")
    args = parser.parse_args()
    if args.command == "capture":
        rows = asyncio.run(capture(args.game, args.output, no_enter=args.no_enter))
    else:
        rows = json.loads(args.runtime.read_text(encoding="utf-8"))
    print(json.dumps(measure_period(rows[0]), indent=2))


if __name__ == "__main__":
    main()
