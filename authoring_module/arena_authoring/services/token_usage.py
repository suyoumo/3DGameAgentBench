"""Export provider token counts and label local fallback estimates."""

import json
import math
from pathlib import Path


# ZCode and DSH name their terminal trace frames after the turn; MiMo's SSE
# stream names them after the session state instead, so a MiMo row carrying
# usage never says "turn.completed".  Mirrored from ``mimo.TERMINAL_EVENTS``
# rather than imported so this exporter stays a leaf module with no adapter
# (or httpx) dependency; a test asserts the two sets stay equal.
MIMO_TERMINAL_EVENTS = frozenset({"idle", "error", "closed"})
TERMINAL_TRACE_EVENTS = {
    "arena_zcode_trace": frozenset({"turn.completed", "turn.failed"}),
    "arena_dsh_trace": frozenset({"turn.completed", "turn.failed"}),
    "arena_mimo_trace": frozenset({"turn.completed", "turn.failed"}) | MIMO_TERMINAL_EVENTS,
}

# The row name dsh_web labels each step's real usage with.  Mirrored rather than
# imported for the same reason as the set above; a test asserts they stay equal.
DSH_USAGE_EVENT = "usage"

# Consecutive agent deltas during streaming arrive well under a second apart.
# Anything longer is a tool call, a tool result, or retry backoff, so it is not
# generation time. Measured on a finished log, 1.5% of gaps exceed 5 s and they
# account for roughly half of the turn window.
_STREAMING_GAP_MS = 5000

ALIASES = {
    "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokenCount"),
    "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "candidatesTokenCount"),
    "total_tokens": ("total_tokens", "totalTokens", "totalTokenCount"),
    # Anthropic reports "cached*"; DeepSeek (and the gateway in front of it)
    # reports "cache*"; the ACP prompt response spells it "cached_read_tokens".
    # Every spelling has to be listed or a round silently reports
    # cached_input_tokens/cache_write_tokens as null.
    "cached_input_tokens": (
        "cached_input_tokens", "cachedReadTokens", "cacheReadTokens",
        "cache_read_input_tokens", "cached_read_tokens",
    ),
    "cache_write_tokens": (
        "cachedWriteTokens", "cacheWriteTokens", "cache_creation_input_tokens",
        "cached_write_tokens",
    ),
    "reasoning_tokens": (
        "reasoning_tokens", "reasoningTokens", "thoughtTokens", "thoughtsTokenCount",
        "thought_tokens",
    ),
}


def _estimate_text_tokens(text: str) -> int:
    cjk = sum(
        "\u3400" <= character <= "\u9fff"
        or "\u3040" <= character <= "\u30ff"
        or "\uac00" <= character <= "\ud7af"
        for character in text
    )
    non_cjk = sum(not character.isspace() for character in text) - cjk
    return math.ceil(cjk + max(0, non_cjk) / 4)


def estimate_usage(events: list[dict]) -> dict[str, int | None] | None:
    input_text = []
    output_text = []
    reasoning_text = []
    for event in events:
        if event.get("type") == "arena_user_message" and isinstance(event.get("content"), str):
            input_text.append(event["content"])
            continue
        if event.get("type") != "acp_session_update":
            continue
        update = event.get("update")
        content = update.get("content") if isinstance(update, dict) else None
        text = content.get("text") if isinstance(content, dict) else None
        if not isinstance(text, str):
            continue
        update_type = update.get("sessionUpdate")
        if update_type == "user_message_chunk":
            input_text.append(text)
        elif update_type == "agent_thought_chunk":
            reasoning_text.append(text)
        elif update_type == "agent_message_chunk":
            output_text.append(text)
    input_tokens = _estimate_text_tokens("".join(input_text))
    output_tokens = _estimate_text_tokens("".join(output_text))
    reasoning_tokens = _estimate_text_tokens("".join(reasoning_text))
    if input_tokens + output_tokens + reasoning_tokens == 0:
        return None
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens + reasoning_tokens,
        "cached_input_tokens": None,
        "cache_write_tokens": None,
        "reasoning_tokens": reasoning_tokens,
    }


def normalize_usage(raw: dict) -> dict:
    counts = {}
    for field, aliases in ALIASES.items():
        counts[field] = next((raw[key] for key in aliases
                              if type(raw.get(key)) is int and raw[key] >= 0), None)
    for parent, field, key in (
        ("prompt_tokens_details", "cached_input_tokens", "cached_tokens"),
        ("input_tokens_details", "cached_input_tokens", "cached_tokens"),
        ("completion_tokens_details", "reasoning_tokens", "reasoning_tokens"),
    ):
        details = raw.get(parent)
        if isinstance(details, dict) and type(details.get(key)) is int and details[key] >= 0:
            counts[field] = details[key]
    if counts["total_tokens"] is None and all(counts[key] is not None for key in ("input_tokens", "output_tokens")):
        counts["total_tokens"] = counts["input_tokens"] + counts["output_tokens"]
    return counts


def export_token_usage(log_path: Path, **metadata) -> Path:
    """Read the full log (not its bounded tail) and write one JSON per attempt.

    A CLI result supersedes assistant message usage within that invocation.
    ACP prompt responses and Codex turn.completed events describe separate turns.
    Context-window usage updates are deliberately excluded.

    Per-turn timing comes from the ``ts_ms`` stamp the execution layer puts on
    every persisted ACP event: it is measured between the first and the last
    agent delta, so tool execution and retry backoff stay out of the
    tokens-per-second figure.
    """
    records = []
    messages = []
    summary = None
    events = []
    turn_started_ms = None
    first_delta_ms = None
    last_delta_ms = None
    delta_stamps: list[int] = []

    def attach_timing(record: dict) -> None:
        if first_delta_ms is None or last_delta_ms is None:
            return
        window_ms = max(0, last_delta_ms - first_delta_ms)
        # A turn interleaves streaming with tool execution: on a finished
        # multi-round game log roughly half of the first-to-last window is
        # silence while a tool runs. Dividing output tokens by the whole window
        # answers "how fast did this round produce product", not "how fast did
        # the provider stream", so both numbers are reported and labelled.
        gaps = [later - earlier for earlier, later in zip(delta_stamps, delta_stamps[1:])]
        active_ms = sum(gap for gap in gaps if gap <= _STREAMING_GAP_MS)
        timing = {
            "clock": "epoch_ms_on_log_write",
            "observation": "acp_session_updates",
            "turn_started_ms": turn_started_ms,
            "first_generated_delta_ms": first_delta_ms,
            "generation_finish_ms": last_delta_ms,
            "generation_ms": window_ms,
            "active_generation_ms": active_ms,
            "idle_ms": max(0, window_ms - active_ms),
            "streaming_gap_ms": _STREAMING_GAP_MS,
            "time_to_first_delta_ms": (
                None if turn_started_ms is None else first_delta_ms - turn_started_ms
            ),
        }
        output_tokens = record.get("output_tokens")
        if type(output_tokens) is int and window_ms > 0:
            timing["blended_output_tokens_per_second"] = round(output_tokens / (window_ms / 1000), 3)
            if active_ms > 0:
                timing["active_output_tokens_per_second"] = round(output_tokens / (active_ms / 1000), 3)
                timing["output_tokens_per_second"] = timing["active_output_tokens_per_second"]
                timing["rate_definition"] = (
                    "Provider output tokens divided by the sum of inter-delta gaps "
                    f"shorter than {_STREAMING_GAP_MS} ms; longer gaps are tool "
                    "execution and backoff. blended_output_tokens_per_second "
                    "spreads the same tokens over the whole turn instead."
                )
        record["timing"] = timing

    def flush():
        nonlocal summary, turn_started_ms, first_delta_ms, last_delta_ms
        batch = [summary] if summary is not None else messages
        if batch:
            attach_timing(batch[-1])
        records.extend(batch)
        messages.clear()
        summary = None
        turn_started_ms = first_delta_ms = last_delta_ms = None
        delta_stamps.clear()

    with log_path.open(encoding="utf-8") as log:
        for line in log:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            events.append(event)
            kind = event.get("type")
            stamp = event.get("ts_ms")
            if type(stamp) is int:
                if turn_started_ms is None:
                    turn_started_ms = stamp
                if kind == "acp_session_update":
                    update = event.get("update")
                    session_update = update.get("sessionUpdate") if isinstance(update, dict) else None
                    if session_update in {"agent_message_chunk", "agent_thought_chunk"}:
                        if first_delta_ms is None:
                            first_delta_ms = stamp
                        last_delta_ms = stamp
                        delta_stamps.append(stamp)
            if kind == "arena_retry":
                flush()
                continue
            raw = event.get("usage")
            if kind in TERMINAL_TRACE_EVENTS:
                name = event.get("event")
                if name == DSH_USAGE_EVENT and kind == "arena_dsh_trace":
                    # dsh_web records the real per-step usage as ``event="usage"``
                    # rows (see dsh_web._extract_token_usage).  Recognising only
                    # terminal events dropped every one of them and made each
                    # round fall back to the text estimate.  Everything else on a
                    # trace row must stay ignored, so this is name-gated rather
                    # than shape-gated.
                    counts = normalize_usage(raw) if isinstance(raw, dict) else {}
                    if any(value is not None for value in counts.values()):
                        records.append({"source": name, **counts})
                    continue
                if name not in TERMINAL_TRACE_EVENTS[kind]:
                    continue
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw)
                    except ValueError:
                        continue
                kind = "turn.completed"
            if kind == "assistant":
                message = event.get("message")
                raw = message.get("usage") if isinstance(message, dict) else None
            if kind not in {"assistant", "result", "turn.completed", "acp_turn_complete"} or not isinstance(raw, dict):
                continue
            counts = normalize_usage(raw)
            if not any(value is not None for value in counts.values()):
                continue
            record = {"source": kind, **counts}
            if kind == "result":
                summary = record
            elif kind == "assistant":
                messages.append(record)
            else:
                # A terminal turn record closes the turn it belongs to, so its
                # timing window is already complete here. Reset per-turn timing
                # accumulators so subsequent turns in the same attempt do not
                # double-count earlier deltas.
                attach_timing(record)
                records.append(record)
                turn_started_ms = first_delta_ms = last_delta_ms = None
                delta_stamps.clear()
    flush()
    totals = {
        key: sum(record[key] for record in records) if records and all(record[key] is not None for record in records) else None
        for key in ALIASES
    }
    # The reference runs report cache reads as ``cache_read_tokens``; keep that
    # spelling available next to the Anthropic one so a comparison script can
    # read either without knowing which harness produced the row.
    if totals.get("cached_input_tokens") is not None:
        totals["cache_read_tokens"] = totals["cached_input_tokens"]
    timing_totals = _sum_timing(records)
    status = "reported" if records else "unavailable"
    estimation = None
    if not records:
        estimation = estimate_usage(events)
        if estimation is not None:
            totals = estimation
            records = [{"source": "local_estimate", **estimation}]
            status = "estimated"
    destination = log_path.with_suffix(".usage.json")
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({
        "schema_version": 1,
        **metadata,
        "status": status,
        "estimation": (
            {
                "method": "cjk_1_ascii_4_chars_v1",
                "lower_bound": True,
                "limitations": "Provider system prompts, hidden tool schemas, and cache accounting are not observable.",
            }
            if estimation is not None
            else None
        ),
        "totals": totals,
        "timing": timing_totals,
        "records": records,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    return destination


def _sum_timing(records: list[dict]) -> dict | None:
    """Roll per-turn generation windows up into one attempt-level rate."""
    windows = [
        record["timing"] for record in records
        if isinstance(record.get("timing"), dict)
    ]
    if not windows:
        return None
    window_ms = sum(
        window["generation_ms"] for window in windows
        if type(window.get("generation_ms")) is int
    )
    active_ms = sum(
        window["active_generation_ms"] for window in windows
        if type(window.get("active_generation_ms")) is int
    )
    output_tokens = sum(
        record.get("output_tokens") or 0 for record in records
        if isinstance(record.get("timing"), dict) and type(record.get("output_tokens")) is int
    )
    summary = {
        "generation_ms": window_ms,
        "active_generation_ms": active_ms,
        "idle_ms": max(0, window_ms - active_ms),
        "rate_definition": (
            "Provider output tokens divided by the sum of inter-delta gaps "
            f"shorter than {_STREAMING_GAP_MS} ms; longer gaps are tool "
            "execution and backoff. blended_output_tokens_per_second spreads "
            "the same tokens over the whole turn instead."
        ),
    }
    if window_ms > 0:
        summary["blended_output_tokens_per_second"] = round(output_tokens / (window_ms / 1000), 3)
    if active_ms > 0:
        summary["output_tokens_per_second"] = round(output_tokens / (active_ms / 1000), 3)
    first = next(
        (window["time_to_first_delta_ms"] for window in windows
         if type(window.get("time_to_first_delta_ms")) is int),
        None,
    )
    if first is not None:
        summary["time_to_first_delta_ms"] = first
    return summary


def log_time_span(log_path: Path) -> float | None:
    """Wall-clock span of one attempt log, from the first to the last stamp.

    DSH reports its own per-turn elapsed seconds; ACP harnesses report nothing,
    so the only evidence of round duration is the stamp on the events the lane
    already persisted.
    """
    first = None
    last = None
    try:
        with log_path.open(encoding="utf-8") as log:
            for line in log:
                if '"ts_ms"' not in line:
                    continue
                try:
                    stamp = json.loads(line).get("ts_ms")
                except (ValueError, AttributeError):
                    continue
                if type(stamp) is not int:
                    continue
                if first is None:
                    first = stamp
                last = stamp
    except OSError:
        return None
    if first is None or last is None or last < first:
        return None
    return (last - first) / 1000


def aggregate_usage(paths: list[Path]) -> dict:
    attempts = []
    statuses = set()
    totals = {key: 0 for key in ALIASES}
    known = {key: False for key in ALIASES}
    generation_ms = 0
    active_ms = 0
    output_tokens = 0
    timing_known = False
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        status = payload.get("status", "unavailable")
        statuses.add(status)
        counts = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
        for key in totals:
            value = counts.get(key)
            if type(value) is int and value >= 0:
                totals[key] += value
                known[key] = True
        timing = payload.get("timing") if isinstance(payload.get("timing"), dict) else None
        if timing is not None:
            attempt_generation_ms = timing.get("generation_ms")
            if type(attempt_generation_ms) is int:
                generation_ms += attempt_generation_ms
                timing_known = True
            attempt_active_ms = timing.get("active_generation_ms")
            if type(attempt_active_ms) is int:
                active_ms += attempt_active_ms
            attempt_output = counts.get("output_tokens")
            if type(attempt_output) is int:
                output_tokens += attempt_output
        attempts.append({
            "attempt_id": payload.get("attempt_id"),
            "round_position": payload.get("round_position"),
            "status": status,
            "totals": counts,
            "timing": timing,
        })
    available = statuses - {"unavailable"}
    status = (
        "unavailable"
        if not available
        else next(iter(available))
        if len(available) == 1 and "unavailable" not in statuses
        else "mixed"
    )
    totals_out = {
        key: totals[key] if known[key] else None
        for key in totals
    }
    if totals_out.get("cached_input_tokens") is not None:
        totals_out["cache_read_tokens"] = totals_out["cached_input_tokens"]
    timing_out = None
    if timing_known:
        timing_out = {
            "generation_ms": generation_ms,
            "active_generation_ms": active_ms,
            "idle_ms": max(0, generation_ms - active_ms),
            "rate_definition": (
                "Provider output tokens divided by the sum of inter-delta gaps "
                f"shorter than {_STREAMING_GAP_MS} ms; longer gaps are tool "
                "execution and backoff. blended_output_tokens_per_second spreads "
                "the same tokens over the whole turn instead."
            ),
        }
        if generation_ms > 0:
            timing_out["blended_output_tokens_per_second"] = round(
                output_tokens / (generation_ms / 1000), 3
            )
        if active_ms > 0:
            timing_out["output_tokens_per_second"] = round(
                output_tokens / (active_ms / 1000), 3
            )
    return {
        "schema_version": 1,
        "status": status,
        "totals": totals_out,
        "timing": timing_out,
        "attempts": attempts,
    }
