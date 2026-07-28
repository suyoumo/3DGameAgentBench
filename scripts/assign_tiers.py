#!/usr/bin/env python3
"""Assign difficulty_tier to the 60 suites that lack one (Task B).

Idempotent. Run from the repo root:  .venv/bin/python scripts/assign_tiers.py [--apply]

Without --apply it only reports what it would change.

Design decision (locked): the 60 asset-bearing 3D suites are a structurally homogeneous
cohort (almost all carry 4 GLB assets, criteria density ~8.3, constraint length even exceeding
the expert tier). They have NO machine-verifiable internal gradient signal, so splitting them
into easy/medium/expert would fabricate data. All 60 become difficulty_tier="hard". Difficulty
is NOT inferred from scores (that would be circular — most have only one harness run).

An audit field `difficulty_tier_basis` records how each tier was assigned and flags that the
hard tier is structural, not empirically anchored (needs >=2 harnesses per suite).

This script NEVER touches the `criteria` field (total must stay 660) and preserves JSON format.
"""

import argparse
import difflib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCHMARKS = ROOT / "benchmarks"

TIER_ORDER = ["easy", "medium", "hard", "expert"]

# The 5 suites already labelled expert (kept as-is).
EXPERT_SUITES = {"card_roguelike", "open_world_rpg", "roguelike_dungeon", "rts_strategy", "survival_craft"}

BASIS_HARD = "structural: asset-bearing 3D suite, not empirically anchored (needs >=2 harnesses per suite)"
BASIS_ASSETLESS = "structural: asset-less 2D/DOM suite"
BASIS_EXPERT = "pre-existing, basis unrecorded"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    ap.add_argument("--diff", metavar="SUITE", help="print unified diff for one suite")
    args = ap.parse_args()

    changed, untouched = 0, 0
    tier_counts = {t: 0 for t in TIER_ORDER}
    total_criteria = 0

    for d in sorted(BENCHMARKS.iterdir()):
        path = d / "suite.json"
        if not (d.is_dir() and path.exists()):
            continue
        name = d.name
        raw = path.read_text()
        suite = json.loads(raw)

        # count criteria (must be preserved)
        total_criteria += sum(len(p.get("criteria", [])) for p in suite.get("prompts", []))

        existing_tier = suite.get("difficulty_tier")
        existing_basis = suite.get("difficulty_tier_basis")

        # decide tier + basis
        if existing_tier:
            tier = existing_tier  # keep existing tier
            if existing_basis:
                basis = existing_basis  # keep existing basis
            elif name.startswith("ez_") or name.startswith("md_"):
                basis = BASIS_ASSETLESS
            elif name in EXPERT_SUITES:
                basis = BASIS_EXPERT
            else:
                basis = BASIS_HARD
        else:
            # missing tier → hard (structural cohort)
            if name.startswith("ez_"):
                tier, basis = "easy", BASIS_ASSETLESS
            elif name.startswith("md_"):
                tier, basis = "medium", BASIS_ASSETLESS
            elif name in EXPERT_SUITES:
                tier, basis = "expert", BASIS_EXPERT
            else:
                tier, basis = "hard", BASIS_HARD

        if tier not in TIER_ORDER:
            print(f"!! {name}: unknown tier '{tier}' — skipped")
            continue
        tier_counts[tier] += 1

        needs_tier = existing_tier != tier
        needs_basis = existing_basis != basis
        if not needs_tier and not needs_basis:
            untouched += 1
            continue

        changed += 1
        suite["difficulty_tier"] = tier
        suite["difficulty_tier_basis"] = basis
        notes = []
        if needs_tier:
            notes.append(f"difficulty_tier: {existing_tier!r} → {tier!r}")
        if needs_basis:
            notes.append(f"difficulty_tier_basis: {existing_basis!r} → {basis!r}")
        print(f"\n{name}")
        for n in notes:
            print(f"   {n}")

        out = json.dumps(suite, indent=2, ensure_ascii=False) + ("\n" if raw.endswith("\n") else "")
        if args.diff == name:
            print("\n".join(difflib.unified_diff(
                raw.split("\n"), out.split("\n"), fromfile=f"{name}/old", tofile=f"{name}/new", lineterm="")))
        if args.apply:
            path.write_text(out)

    print(f"\n── tier distribution ──")
    for t in TIER_ORDER:
        print(f"  {t:8s}: {tier_counts[t]}")
    print(f"total criteria across all suites: {total_criteria} (must be 660)")

    verb = "rewrote" if args.apply else "would rewrite"
    print(f"\n{verb} {changed} suite(s); {untouched} needed nothing")
    if not args.apply:
        print("dry run — re-run with --apply to write")
    return 0


if __name__ == "__main__":
    sys.exit(main())
