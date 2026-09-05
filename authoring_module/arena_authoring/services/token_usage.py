"""Export provider-reported token counts, without estimating missing usage."""

import json
from pathlib import Path


ALIASES = {
    "input_tokens": ("input_tokens", "inputTokens", "prompt_tokens", "promptTokenCount"),
    "output_tokens": ("output_tokens", "outputTokens", "completion_tokens", "candidatesTokenCount"),
    "total_tokens": ("total_tokens", "totalTokens", "totalTokenCount"),
    "cached_input_tokens": ("cached_input_tokens", "cachedReadTokens", "cache_read_input_tokens"),
    "cache_write_tokens": ("cachedWriteTokens", "cache_creation_input_tokens"),
    "reasoning_tokens": ("reasoning_tokens", "thoughtTokens", "thoughtsTokenCount"),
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
            kind = event.get("type")
            if kind == "arena_retry":
                flush()
                continue
            raw = event.get("usage")
            if kind in {"arena_zcode_trace", "arena_dsh_trace"}:
                if event.get("event") not in {"turn.completed", "turn.failed"}:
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
    destination = log_path.with_suffix(".usage.json")
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({
        "schema_version": 1,
        **metadata,
        "status": "reported" if records else "unavailable",
        "totals": totals,
        "records": records,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    return destination
