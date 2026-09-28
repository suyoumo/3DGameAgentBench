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

ALIASES = {
    "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokenCount"),
    "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "candidatesTokenCount"),
    "total_tokens": ("total_tokens", "totalTokens", "totalTokenCount"),
    # Anthropic reports "cached*"; DeepSeek (and the gateway in front of it)
    # reports "cache*". Both spellings have to be listed or a DeepSeek round
    # silently reports cached_input_tokens/cache_write_tokens as null.
    "cached_input_tokens": (
        "cached_input_tokens", "cachedReadTokens", "cacheReadTokens", "cache_read_input_tokens",
    ),
    "cache_write_tokens": (
        "cachedWriteTokens", "cacheWriteTokens", "cache_creation_input_tokens",
    ),
    "reasoning_tokens": (
        "reasoning_tokens", "reasoningTokens", "thoughtTokens", "thoughtsTokenCount",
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
    """
    records = []
    messages = []
    summary = None
    events = []

    def flush():
        nonlocal summary
        records.extend([summary] if summary is not None else messages)
        messages.clear()
        summary = None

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
                records.append(record)
    flush()
    totals = {
        key: sum(record[key] for record in records) if records and all(record[key] is not None for record in records) else None
        for key in ALIASES
    }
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
        "records": records,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    return destination


def aggregate_usage(paths: list[Path]) -> dict:
    attempts = []
    statuses = set()
    totals = {key: 0 for key in ALIASES}
    known = {key: False for key in ALIASES}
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
        attempts.append({
            "attempt_id": payload.get("attempt_id"),
            "round_position": payload.get("round_position"),
            "status": status,
            "totals": counts,
        })
    available = statuses - {"unavailable"}
    status = (
        "unavailable"
        if not available
        else next(iter(available))
        if len(available) == 1 and "unavailable" not in statuses
        else "mixed"
    )
    return {
        "schema_version": 1,
        "status": status,
        "totals": {
            key: totals[key] if known[key] else None
            for key in totals
        },
        "attempts": attempts,
    }
