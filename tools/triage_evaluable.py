"""Which atoms of which artifacts are evaluable, and by which channel -- computed statically.

Why this exists
---------------
Running the full pipeline to discover that an atom is unreachable costs minutes per atom. The
inputs needed to predict it are already on disk:

  * the frozen rubric candidate (what each atom asks about, and what evidence it demands),
  * the artifact's REAL exported state field names (from a headless probe).

So this tool answers "evaluable or not, by which channel, blocked by what" WITHOUT a browser and
WITHOUT a model, for every task at once. Its output is a plan: run the free buckets first, then the
cheap ones, and only then decide whether the expensive ones are worth their cost.

What it does NOT do
-------------------
It is an estimate, not a verdict. It says "the artifact exports a field of this name, so a
state-side predicate is worth planning"; it cannot know whether the game actually implements the
behaviour. Every claim it makes must still be validated by running the channel. It is a filter for
where to spend the run budget, never a source of PASS/FAIL.

Usage:
    python tools/triage_evaluable.py <scan-json> [--out report.json]
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path("/Users/yuanhang.xiao/Desktop/游戏bench评估优化")
SPECS = ROOT / "HardBench_54题_5模型/_local_eval_specs"
FIELD_SPECS = ROOT / "评估器优化/state_field_spec"

# The quantities the field-spec extractor names, mapped to the state-side names an artifact uses.
# Deliberately broad: a false "probably covered" only costs one planning call, while a false
# "uncovered" would skip an atom that could have been decided.
QUANTITY_HINTS = {
    "progress": ("round", "wave", "lap", "stage", "level", "set_", "set_number", "night",
                 "checkpoint", "progress", "stage_number", "round_number"),
    "phase": ("phase", "state", "mode", "status", "stage", "game_state"),
    "position": ("position", "pos", "x", "y", "z", "coord"),
    "timer": ("time", "timer", "elapsed", "clock", "countdown", "remaining", "duration", "tick"),
    "entity_state": ("alive", "health", "hp", "active", "visible", "state", "player", "enemy",
                     "entity", "unit", "ship", "car", "train", "ball"),
    "counters": ("score", "count", "lives", "stamina", "resource", "combo", "total", "points",
                 "ammo", "charge", "level_up", "hits"),
    "input_echo": ("key", "input", "pressed", "held", "control", "intent", "command"),
    "speed": ("speed", "velocity", "vel", "vx", "vy", "vz"),
    "heading": ("heading", "angle", "rotation", "direction", "yaw", "facing"),
    "collision": ("collision", "collide", "contact", "hit", "overlap", "intersect"),
    "height": ("height", "y", "altitude", "elevation"),
    "hud": ("hud", "text", "label", "banner", "display", "message", "prompt"),
    "visibility": ("visible", "visibility", "shown", "rendered", "on_screen"),
}

# Evidence kinds a state-side predicate can satisfy. A plan can only cite what it can read.
STATE_KINDS = {"state", "event"}


def tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9_]+", (text or "").lower()) if t}


def field_names(scan_row: dict) -> set[str]:
    """Every exported leaf name, lowercased, plus its dotted segments."""
    names = set()
    for raw in scan_row.get("state_fields") or []:
        name = str(raw).split("[")[0]
        for part in re.split(r"[.\[]", name):
            if part:
                names.add(part.lower())
    return names


def quantity_covered(quantity: str, names: set[str]) -> bool:
    hints = QUANTITY_HINTS.get(quantity, ())
    return any(h in name for h in hints for name in names)


def classify_atom(atom: dict, exported: set[str], field_spec: dict) -> dict:
    """One atom's evidence demand against this artifact's exported state."""
    contract = atom.get("contract") or {}
    kinds = {e.get("kind") if isinstance(e, dict) else str(e)
             for e in contract.get("evidence") or []}
    text = " ".join(str(contract.get(k) or "") for k in
                    ("conditions", "input_or_trigger", "expected"))
    template = atom.get("template") or {}
    text += " " + str(template.get("observable") or "") + " " + str(template.get("property") or "")

    # Which quantities does this atom ask about? Use the pre-computed per-task field spec when it
    # names this atom, otherwise fall back to the atom's own wording.
    quantities = [q for q, row in (field_spec.get("required_state_fields") or {}).items()
                  if atom.get("id") in (row.get("atoms") or [])]
    if not quantities:
        words = tokens(text)
        quantities = [q for q, hints in QUANTITY_HINTS.items() if words & set(hints)]

    covered = [q for q in quantities if quantity_covered(q, exported)]
    uncovered = [q for q in quantities if q not in covered]

    # A transition the atom itself is about cannot be jumped to; an atom that merely needs a
    # pre-state can. This is the split that made T026 the wrong sample and T021 the right one.
    transition_words = ("clear", "cleared", "victory", "win", "won", "defeat", "gameover",
                        "game over", "通关", "胜利", "横幅", "banner", "转场")
    is_transition = any(w in text.lower() for w in transition_words)

    deep = bool(re.search(r"第[2-9]|night\s*[2-9]|wave\s*[2-9]|round\s*[2-9]|stage\s*[2-9]"
                          r"|boss|关卡|阶段|深处|深层", text, re.I))

    # Precedence matters more than the individual rules. An atom that demands
    # {image, source, state} needs ALL THREE, so matching `source` first would mislabel it as
    # source-only: measured on T013, where that mistake reported 80/80 atoms as F6-decidable when
    # every one of them also requires a screenshot and a state reading.
    rendered = bool(kinds & {"image", "video", "audio"})
    static_only = kinds <= {"source", "code"} and bool(kinds)
    runtime = bool(kinds & STATE_KINDS)

    if static_only:
        channel, why = "F6_static", "source/code evidence only: zero browser needed"
    elif "video" in kinds or "audio" in kinds:
        channel, why = "unwired", "video/audio evidence has no channel yet"
    elif "geometry" in kinds:
        # Before `rendered`: a {image, geometry} atom is rendered AND needs the scene graph, and
        # F3 can only produce frames. Routing it to F3 was how the "pure visual" bucket reached
        # 401 atoms when only 361 are truly frames-only -- the other 40 also demanded geometry,
        # which no channel in this codebase can supply.
        channel, why = "geometry", "needs scene geometry"
    elif rendered and not runtime:
        channel, why = "F3_visual", "rendered evidence only"
    elif rendered and runtime:
        # Both halves are mandatory, so one channel alone cannot decide it. The observing agent
        # does exactly this -- it drives, reads, looks, and cites both -- and was measured on real
        # visual atoms at 4/10 decisive (two at 2/2), so this bucket is now reachable rather than
        # blocked. It is still reported separately because its per-atom model cost is higher.
        channel, why = "state+visual", "needs a state reading AND a screenshot from the same run"
    elif uncovered:
        channel, why = "artifact_gap", "the artifact does not export " + ", ".join(uncovered[:3])
    elif is_transition:
        channel, why = "transition_gap", "the atom IS the transition; jumping would destroy it"
    elif deep:
        channel, why = "arrival", "needs a deep pre-state reached by a controller"
    else:
        channel, why = "state", "exported fields cover what it asks about"

    cost = {"F6_static": 0, "state": 1, "state+visual": 3, "F3_visual": 2, "geometry": 2,
            "arrival": 5, "artifact_gap": 0, "transition_gap": 0, "unwired": 0}.get(channel, 3)
    return {"atom_id": atom.get("id"), "channel": channel, "why": why, "cost": cost,
            "evidence_kinds": sorted(kinds), "quantities": quantities,
            "covered": covered, "uncovered": uncovered}


def load_task_scan(scan_rows: list[dict]) -> dict:
    """task -> {model -> scan row}."""
    out = defaultdict(dict)
    for row in scan_rows:
        out[row["task"]][row["model"]] = row
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scan", type=Path)
    ap.add_argument("--out", type=Path, default=Path("/tmp/triage.json"))
    ap.add_argument("--limit-tasks", type=int, default=0)
    args = ap.parse_args()

    scan = load_task_scan(json.loads(args.scan.read_text(encoding="utf-8")))
    tasks = sorted(scan)[: args.limit_tasks or None]
    rows = []
    for task in tasks:
        field_spec_path = FIELD_SPECS / f"{task}.fields.json"
        field_spec = (json.loads(field_spec_path.read_text(encoding="utf-8"))
                      if field_spec_path.is_file() else {})
        # the largest-state model is the fairest sample of what the task can export
        model = max(scan[task], key=lambda m: scan[task][m].get("state_leaves") or 0)
        exported = field_names(scan[task][model])
        candidates = sorted(SPECS.glob(f"{task}/*/parent_shards/*/prepared/cp*.candidate.json"))
        if not candidates:
            continue
        seen = {}
        for path in candidates:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for parent in (data.get("detailed_rubrics") or {}).get("rubrics") or []:
                for atom in parent.get("atoms") or []:
                    aid = atom.get("id")
                    if aid and aid not in seen:
                        seen[aid] = classify_atom(atom, exported, field_spec)
        if not seen:
            continue
        counts = Counter(row["channel"] for row in seen.values())
        cost = sum(row["cost"] for row in seen.values())
        rows.append({"task": task, "model": model,
                     "exported_fields": len(exported), "state_leaves":
                     scan[task][model].get("state_leaves"),
                     "atoms": len(seen), "channels": dict(counts.most_common()),
                     "estimated_cost_units": cost,
                     # Channels exercised end to end on real atoms. `state` and `F6` were
                     # validated earlier; `state+visual` was validated by the agent experiment
                     # (4/10 decisive, two atoms at 2/2). `arrival` is written but has never
                     # produced a decisive verdict on a real atom, so it is NOT counted.
                     "evaluable_now": (counts["state"] + counts["F6_static"]
                                       + counts["state+visual"]),
                     "evaluable_strict": counts["state"] + counts["F6_static"],
                     "atoms_detail": list(seen.values())})

    rows.sort(key=lambda r: -(r["evaluable_now"] / max(r["atoms"], 1)))
    args.out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    total_atoms = sum(r["atoms"] for r in rows)
    total_now = sum(r["evaluable_now"] for r in rows)
    by_channel = Counter()
    for r in rows:
        by_channel.update(r["channels"])
    print(f"tasks scanned           : {len(rows)}")
    print(f"atoms                   : {total_atoms}")
    strict = sum(r["evaluable_strict"] for r in rows)
    print(f"evaluable, strict channels only (state+F6) : {strict}  "
          f"({100 * strict / max(total_atoms, 1):.1f}%)")
    print(f"evaluable WITH the measured visual channel : {total_now}  "
          f"({100 * total_now / max(total_atoms, 1):.1f}%)")
    # The static count says a channel COULD decide the atom. The measured rate says it actually
    # did, on the sample it was tried on: the agent visual channel produced 4 decisive answers out
    # of 10 attempts (2 atoms at 2/2, 3 that needed skilled play). Reporting only the static
    # number would overstate coverage by exactly that factor, so both are printed.
    MEASURED_VISUAL_RATE = 0.40   # agent visual channel, 5 atoms x 2 repeats -> 4/10 decisive
    projected = strict + int((total_now - strict) * MEASURED_VISUAL_RATE)
    print(f"evaluable projected at the MEASURED visual rate ({MEASURED_VISUAL_RATE:.0%}): "
          f"{projected}  ({100 * projected / max(total_atoms, 1):.1f}%)")
    print(f"  strict  = what a channel could decide (static analysis)")
    print(f"  with    = adding the visual bucket, assuming every atom in it is decided")
    print(f"  projected = the visual bucket scaled by the rate it actually achieved")
    print()
    print("by channel:")
    for channel, n in by_channel.most_common():
        print(f"  {n:5}  {100 * n / max(total_atoms, 1):5.1f}%  {channel}")
    print()
    print(f"{'task':7} {'atoms':>6} {'now':>5} {'now%':>6} {'state':>6} {'F6':>5} "
          f"{'arr':>4} {'trans':>6} {'gap':>5} {'vis':>4}")
    for r in rows[:25]:
        c = r["channels"]
        print(f"{r['task']:7} {r['atoms']:6} {r['evaluable_now']:5} "
              f"{100 * r['evaluable_now'] / r['atoms']:5.1f}% {c.get('state', 0):6} "
              f"{c.get('F6_static', 0):5} {c.get('arrival', 0):4} {c.get('transition_gap', 0):6} "
              f"{c.get('artifact_gap', 0):5} {c.get('F3_visual', 0):4}")
    print(f"\nreport -> {args.out}")


if __name__ == "__main__":
    main()
