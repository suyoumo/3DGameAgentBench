"""assert_engine.py — Deterministic assertion executor (Phase 2 Task 2.1).

Executes assertions against a live Playwright page by:
1. Running setup actions (key hold/press, wait, click)
2. Sampling window.__arena_state per the sampling strategy
3. Evaluating the operator against the sampled value

Returns three-state verdict: PASS / FAIL / UNVERIFIED.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

STATE_READ_JS = "()=>{try{return JSON.parse(JSON.stringify(window.__arena_state||{}))}catch(e){return{}}}"
FPS_READ_JS = """()=>{
    return new Promise(resolve=>{
        let frames=0; const t0=performance.now();
        function tick(){frames++;if(performance.now()-t0<1000){requestAnimationFrame(tick)}else{resolve(frames)}}
        requestAnimationFrame(tick);
    })
}"""


def _resolve_field(state: dict, field_path: str) -> Any:
    """Resolve a dot-path like 'player_position.x' from the state dict."""
    parts = field_path.split(".")
    obj = state
    for p in parts:
        if isinstance(obj, dict) and p in obj:
            obj = obj[p]
        else:
            return None  # field not present
    return obj


async def _execute_setup(page, setup: list[dict]) -> None:
    """Execute a sequence of setup actions on the page."""
    for action in setup:
        atype = action.get("type")
        if atype == "hold_key":
            key = action["key"]
            ms = action.get("ms", 1000)
            await page.keyboard.down(key)
            await page.wait_for_timeout(ms)
            await page.keyboard.up(key)
        elif atype == "press_key":
            key = action["key"]
            await page.keyboard.down(key)
            await page.wait_for_timeout(50)
            await page.keyboard.up(key)
            await page.wait_for_timeout(100)
        elif atype == "click":
            x = action.get("x", 400)
            y = action.get("y", 300)
            await page.mouse.click(x, y)
            await page.wait_for_timeout(200)
        elif atype == "wait":
            ms = action.get("ms", 1000)
            await page.wait_for_timeout(ms)
        elif atype == "agent_action":
            # Agent actions are not executed by the deterministic engine.
            # They are placeholders for the LLM judge to handle.
            pass


async def _sample_state(page, sampling: str, setup: list[dict], field: str) -> dict:
    """Sample state according to strategy. Returns {value, fps, samples}."""
    result = {"value": None, "fps": None, "samples": []}

    if sampling == "final":
        await _execute_setup(page, setup)
        state = await page.evaluate(STATE_READ_JS)
        result["value"] = _resolve_field(state, field) if state else None

    elif sampling == "max_during":
        # Poll at 10Hz during the setup window
        values = []
        # Execute setup with interleaved sampling
        for action in setup:
            atype = action.get("type")
            if atype in ("hold_key", "wait"):
                key = action.get("key")
                total_ms = action.get("ms", 1000)
                if key:
                    await page.keyboard.down(key)
                # Poll during the hold/wait
                elapsed = 0
                while elapsed < total_ms:
                    await page.wait_for_timeout(100)
                    elapsed += 100
                    state = await page.evaluate(STATE_READ_JS)
                    v = _resolve_field(state, field) if state else None
                    if v is not None:
                        values.append(v)
                if key:
                    await page.keyboard.up(key)
            else:
                await _execute_setup(page, [action])
                state = await page.evaluate(STATE_READ_JS)
                v = _resolve_field(state, field) if state else None
                if v is not None:
                    values.append(v)
        result["samples"] = values
        numeric_vals = [v for v in values if isinstance(v, (int, float))]
        result["value"] = max(numeric_vals) if numeric_vals else (values[-1] if values else None)

    elif sampling == "delta":
        # Read before, execute setup, read after
        state_before = await page.evaluate(STATE_READ_JS)
        val_before = _resolve_field(state_before, field) if state_before else None
        await _execute_setup(page, setup)
        state_after = await page.evaluate(STATE_READ_JS)
        val_after = _resolve_field(state_after, field) if state_after else None
        result["value"] = (val_before, val_after)
        result["samples"] = [val_before, val_after]

    elif sampling == "sustained":
        # Poll at 10Hz during setup, record all values
        values = []
        for action in setup:
            atype = action.get("type")
            if atype in ("hold_key", "wait"):
                key = action.get("key")
                total_ms = action.get("ms", 1000)
                if key:
                    await page.keyboard.down(key)
                elapsed = 0
                while elapsed < total_ms:
                    await page.wait_for_timeout(100)
                    elapsed += 100
                    state = await page.evaluate(STATE_READ_JS)
                    v = _resolve_field(state, field) if state else None
                    values.append(v)
                if key:
                    await page.keyboard.up(key)
            else:
                await _execute_setup(page, [action])
        result["samples"] = values
        result["value"] = values  # evaluation handles the list

    # Measure FPS (non-blocking, 1s window)
    try:
        result["fps"] = await asyncio.wait_for(page.evaluate(FPS_READ_JS), timeout=3.0)
    except Exception:
        result["fps"] = None

    return result


def _evaluate_op(op: str, sampled_value: Any, target_value: Any, tolerance: Any) -> bool | None:
    """Evaluate the operator. Returns True/False/None (None = cannot determine)."""
    if op == "exists":
        return sampled_value is not None

    if op == "is_number":
        return isinstance(sampled_value, (int, float))

    if op == "is_true":
        return sampled_value is True

    if op == "is_false":
        return sampled_value is False

    if sampled_value is None:
        return None  # UNVERIFIED — field missing

    if op == "increases":
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if before is None or after is None:
                return None
            return isinstance(after, (int, float)) and isinstance(before, (int, float)) and after > before
        return None

    if op == "decreases":
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if before is None or after is None:
                return None
            return isinstance(after, (int, float)) and isinstance(before, (int, float)) and after < before
        return None

    if op == "delta_gt":
        if isinstance(sampled_value, tuple) and len(sampled_value) == 2:
            before, after = sampled_value
            if before is None or after is None:
                return None
            if isinstance(before, dict) and isinstance(after, dict):
                # Vector delta
                dx = (after.get("x", 0) or 0) - (before.get("x", 0) or 0)
                dy = (after.get("y", 0) or 0) - (before.get("y", 0) or 0)
                dz = (after.get("z", 0) or 0) - (before.get("z", 0) or 0)
                return (dx*dx + dy*dy + dz*dz) ** 0.5 > (target_value or 0)
            return abs(after - before) > (target_value or 0)
        return None

    if op == "matches_regex":
        if not isinstance(sampled_value, str) or not isinstance(target_value, str):
            return None
        return bool(re.search(target_value, sampled_value))

    # Numeric comparisons
    if not isinstance(sampled_value, (int, float)) or not isinstance(target_value, (int, float)):
        return None

    if op == ">":
        return sampled_value > target_value
    if op == ">=":
        return sampled_value >= target_value
    if op == "<":
        return sampled_value < target_value
    if op == "<=":
        return sampled_value <= target_value
    if op == "==":
        if tolerance is not None:
            return abs(sampled_value - target_value) <= tolerance
        return sampled_value == target_value
    if op == "!=":
        if tolerance is not None:
            return abs(sampled_value - target_value) > tolerance
        return sampled_value != target_value

    return None


async def run_assertion(page, assertion: dict) -> dict:
    """Execute a single deterministic assertion. Returns verdict dict."""
    a_id = assertion.get("id", "unknown")
    mode = assertion.get("mode")

    if mode != "deterministic":
        return {"assertion_id": a_id, "verdict": "SKIP", "reason": "agent mode, not executed by engine"}

    field = assertion.get("field")
    op = assertion.get("op")
    value = assertion.get("value")
    tolerance = assertion.get("tolerance")
    sampling = assertion.get("sampling", "final")
    setup = assertion.get("setup", [])
    fps_floor = assertion.get("fps_floor", 15)

    if not field or not op:
        return {"assertion_id": a_id, "verdict": "UNVERIFIED", "reason": "missing field or op"}

    try:
        sample = await _sample_state(page, sampling, setup, field)
    except Exception as e:
        return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                "reason": f"sampling_error: {type(e).__name__}: {e}"}

    fps = sample.get("fps")
    sampled_value = sample.get("value")

    # FPS floor check for time-sensitive samplings
    # Only downgrade FAIL→UNVERIFIED at low fps (physics may not have had enough frames).
    # A PASS at low fps is still valid — the value exceeded the threshold even with few frames.
    if fps_floor and fps is not None and fps < fps_floor and sampling in ("max_during", "sustained"):
        # Evaluate first to see if it would pass
        preliminary = _evaluate_op(op, sampled_value, value, tolerance)
        if preliminary is not True:
            return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                    "reason": f"fps_too_low: measured {fps} < floor {fps_floor}",
                    "fps": fps, "sampled_value": sampled_value}
        # Would have passed — keep going, don't downgrade

    # Field missing check
    if sampled_value is None and op not in ("exists",):
        return {"assertion_id": a_id, "verdict": "UNVERIFIED",
                "reason": "probe_missing: field not in state",
                "fps": fps, "sampled_value": None}

    # Evaluate
    result = _evaluate_op(op, sampled_value, value, tolerance)

    if result is None:
        verdict = "UNVERIFIED"
        reason = "evaluation_inconclusive"
    elif result:
        verdict = "PASS"
        reason = None
    else:
        verdict = "FAIL"
        reason = f"op_failed: {sampled_value} {op} {value}"

    return {
        "assertion_id": a_id,
        "verdict": verdict,
        "reason": reason,
        "sampled_value": sampled_value,
        "target_value": value,
        "op": op,
        "fps": fps,
        "samples": sample.get("samples", []),
    }


async def run_criterion_assertions(page, criterion: dict) -> dict:
    """Run all deterministic assertions for a criterion. Returns aggregated verdict."""
    assertions = criterion.get("assertions", [])
    if not assertions:
        return {"criterion_id": criterion["id"], "verdict": "SKIP",
                "reason": "no assertions defined", "sub_verdicts": []}

    sub_verdicts = []
    for a in assertions:
        if a.get("mode") == "deterministic":
            v = await run_assertion(page, a)
            sub_verdicts.append(v)

    if not sub_verdicts:
        return {"criterion_id": criterion["id"], "verdict": "SKIP",
                "reason": "no deterministic assertions", "sub_verdicts": []}

    # Aggregate: any FAIL → FAIL; all PASS → PASS; no FAIL but has UNVERIFIED → UNVERIFIED
    verdicts = [s["verdict"] for s in sub_verdicts]
    if "FAIL" in verdicts:
        agg = "FAIL"
    elif all(v == "PASS" for v in verdicts):
        agg = "PASS"
    else:
        agg = "UNVERIFIED"

    return {
        "criterion_id": criterion["id"],
        "verdict": agg,
        "sub_verdicts": sub_verdicts,
    }
