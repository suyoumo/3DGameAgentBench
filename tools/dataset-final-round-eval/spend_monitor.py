"""Observe retained judge receipts or a historical JSONL ledger. No model calls."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
import os
from pathlib import Path


def money(value):
    if type(value) not in (int, Decimal) or not Decimal(value).is_finite() or value < 0:
        raise ValueError("expected a finite nonnegative amount")
    return Decimal(value)


def load_rates(path):
    rates = json.loads(path.read_bytes(), parse_float=Decimal)
    if not isinstance(rates, dict) or not isinstance(rates.get("model"), str) or not rates["model"]:
        raise ValueError("rates must name one model")
    tiers = ["standard"]
    if "long" in rates or "long_above_prompt_tokens" in rates:
        threshold = rates.get("long_above_prompt_tokens")
        if type(threshold) is not int or threshold < 0:
            raise ValueError("long tier needs a nonnegative integer long_above_prompt_tokens")
        tiers.append("long")
    for tier in tiers:
        prices = rates.get(tier)
        if not isinstance(prices, dict) or prices.keys() != {"input", "cached", "write", "output"}:
            raise ValueError(f"{tier} needs input, cached, write and output rates per million tokens")
        rates[tier] = {key: money(value) for key, value in prices.items()}
    return rates


def token_counts(usage):
    if not isinstance(usage, dict):
        return None
    details = usage.get("prompt_tokens_details")
    if details is None:
        details = {}
    if not isinstance(details, dict):
        return None
    counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"),
              details.get("cached_tokens", 0), details.get("cache_write_tokens", 0))
    if any(type(n) is not int or n < 0 for n in counts):
        return None
    prompt, output, cached, written = counts
    return counts if cached + written <= prompt else None


def cost(counts, rates):
    prompt, output, cached, written = counts
    tier = "long" if "long" in rates and prompt > rates["long_above_prompt_tokens"] else "standard"
    p = rates[tier]
    return ((prompt - cached - written) * p["input"] + cached * p["cached"] +
            written * p["write"] + output * p["output"]) / 1_000_000


def receipts(root, rates):
    if not root.is_dir():
        raise ValueError("expected an artifact run directory")
    parents = defaultdict(Counter)
    seen = {}

    def fail(error):
        raise error

    for directory, dirs, files in os.walk(root, onerror=fail):
        path = Path(directory)
        parts = path.relative_to(root).parts
        if len(parts) >= 2:
            dirs[:] = [d for d in dirs if d not in {"source", "game"}]
        if len(parts) < 4 or parts[-2] != "invocations" or "process.json" not in files:
            continue
        file = path / "process.json"
        if file.is_symlink():
            raise ValueError("refusing a symlinked process receipt")
        record = json.loads(file.read_bytes())
        if not isinstance(record, dict):
            raise ValueError("expected a process object")
        if record.get("schema") != "judge-invocation/v1":
            continue
        identity = record.get("invocation_id")
        if identity != parts[-1]:
            raise ValueError("receipt ID differs from directory name")
        parent = parts[:2]
        model = record.get("actual_model") or record.get("model")
        usage = record.get("usage")
        signature = (parent, model, usage)
        if identity in seen:
            if seen[identity] != signature:
                raise ValueError("conflicting copies or owners of one invocation")
            continue
        seen[identity] = signature
        row = parents[parent]
        row["calls"] += 1
        counts = token_counts(usage)
        if counts is None:
            row["calls_without_supported_usage"] += 1
            continue
        for field, value in zip(("prompt_tokens", "completion_tokens", "cached_tokens", "write_tokens"), counts):
            row[field] += value
        if rates and rates["model"] == model:
            row["priced_calls"] += 1
            row["estimated_usd_known"] += cost(counts, rates)

    def summary(row):
        fields = ("calls", "calls_without_supported_usage", "prompt_tokens", "completion_tokens",
                  "cached_tokens", "write_tokens", "priced_calls")
        return {**{key: row[key] for key in fields},
                "estimated_usd_known": row["estimated_usd_known"] if row["priced_calls"] else None}

    total = Counter()
    for row in parents.values():
        total.update(row)
    return {"scope": "unique retained API receipts, not incremental charges", "total": summary(total),
            "parents": [{"task": t, "parent": p, **summary(row)} for (t, p), row in sorted(parents.items())]}


def ledger(path):
    """Observe recorded estimates, without repricing or attributing them to any run."""
    rows = refused = missing = reserves = with_usage = 0
    known = Decimal(0)
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, parse_float=Decimal)
                if not isinstance(row, dict):
                    raise ValueError("expected an object")
                rows += 1
                if row.get("status") == "refused_hard_cap":
                    refused += 1
                elif row.get("cost_basis") == "reserve_usage_missing":
                    known += money(row.get("cost_usd"))
                    reserves += 1
                elif token_counts(row.get("usage")) is not None and row.get("cost_usd") is not None:
                    known += money(row["cost_usd"])
                    with_usage += 1
                else:
                    missing += 1
            except ValueError as exc:
                raise ValueError(f"invalid ledger row {line_number}: {exc}") from exc
    return {"scope": "whole ledger, recorded estimates including reserves; not a bill", "rows": rows,
            "refused_before_send": refused, "cost_rows_with_usage": with_usage,
            "reserve_rows": reserves, "unknown_cost_rows": missing,
            "recorded_estimate_usd": known if reserves or with_usage else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    scan = modes.add_parser("receipts", help="per-parent usage under one artifact run")
    scan.add_argument("root", type=Path)
    scan.add_argument("--rates", type=Path, help="local single-model USD rates (see README)")
    modes.add_parser("ledger", help="whole-ledger estimate").add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        report = (ledger(args.file) if args.mode == "ledger" else
                  receipts(args.root, load_rates(args.rates) if args.rates else None))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
