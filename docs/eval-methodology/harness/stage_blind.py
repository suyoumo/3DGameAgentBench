#!/usr/bin/env python3
"""Blind-stage each task's final-round artifacts for judging.

For every task in artifact_index.json, pick candidates (gpt6, opus5, kimik3,
gpt5.6 when they have the final round; other models fill in only when fewer
than two are available), shuffle them per task with a hash of the task key,
and hardlink each candidate's serve_root into stage/<KEY>/<LETTER>/ so judges
see neither model names nor source paths.  Hardlinks cost no disk space and
leave the originals untouched.  The letter→model map goes to _private/.

    stage_blind.py [--round final|<n>] [--tasks T001,U010]
"""
import argparse
import ast
import hashlib
import json
import os
import shutil
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "OUTPUT_DATA" / "sota_eval"
PRIMARY = ["gpt6", "opus5", "kimik3", "gpt5.6"]
FALLBACK = ["deepseek-v4-pro", "qwen3.8max非0902", "deepseek-v4-flash-vision"]
SKIP_DIRS = {"node_modules", "logs", "conversations", "tests", "qa", "screenshots", "__pycache__"}
SKIP_NAMES = {"AGENTS.md", "CLAUDE.md", "README.md", "SCORECARD.md", "checkpoint.json"}


def link_tree(src: Path, dst: Path):
    for directory, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        rel = Path(directory).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in names:
            if name.startswith(".") or name in SKIP_NAMES:
                continue
            s, d = Path(directory) / name, dst / rel / name
            if d.exists():
                continue
            try:
                os.link(s, d)
            except OSError:
                shutil.copy2(s, d)


def stale_rounds(model_info):
    """Rounds whose code equals the previous round's (lost export, not a model result)."""
    note = model_info.get("notes") or ""
    marker = "code identical to previous round"
    if marker not in note:
        return set()
    return set(ast.literal_eval(note[note.index("[", note.index(marker)):note.index("]", note.index(marker)) + 1]))


def final_round(model_info):
    rounds = model_info.get("rounds", {})
    return max(rounds, key=int) if rounds else None


def main(args):
    index = json.loads((OUT / "artifact_index.json").read_text())["tasks"]
    wanted = set(args.tasks.split(",")) if args.tasks else None
    private = OUT / "_private"
    private.mkdir(exist_ok=True)
    map_path = private / "blind_map.json"
    blind = json.loads(map_path.read_text()) if map_path.exists() else {}
    for key, task in sorted(index.items()):
        if wanted and key not in wanted:
            continue
        expected = task.get("rounds_expected")
        target = str(expected) if args.round == "final" and expected else args.round
        models = task["models"]

        def has(m):
            info = models.get(m) or {}
            r = target if target != "final" else final_round(info)
            return r is not None and r in info.get("rounds", {}) and r not in stale_rounds(info)

        chosen = [m for m in PRIMARY if has(m)]
        for m in FALLBACK:
            if len(chosen) >= 2:
                break
            if has(m):
                chosen.append(m)
        if not chosen:
            print(f"{key}: no candidate has round {target}")
            continue
        excluded = [m for m in PRIMARY if (models.get(m) or {}).get("rounds") and not has(m)]
        chosen.sort(key=lambda m: hashlib.sha256(f"{key}:{m}".encode()).hexdigest())
        stage = OUT / "stage" / key
        cands = []
        for letter, m in zip("ABCDEFG", chosen):
            info = models[m]
            r = target if target != "final" else final_round(info)
            e = info["rounds"][r]
            root = Path(e["serve_root"])
            link_tree(root, stage / letter)
            for rel, src in (e.get("asset_overlay") or {}).items():
                link_tree(Path(src), stage / letter / rel)
            cands.append({"letter": letter, "round": int(r),
                          "entry": Path(e["entry"]).relative_to(root).as_posix(),
                          "missing_rounds": info.get("missing_rounds", [])})
            blind.setdefault(key, {})[letter] = m
        (stage / "candidates.json").write_text(json.dumps(
            {"key": key, "rounds_expected": expected, "candidates": cands}, ensure_ascii=False, indent=1))
        blind.setdefault(key, {})["_excluded"] = excluded
        print(key, " ".join(f"{c['letter']}:r{c['round']}" for c in cands), "excluded:", excluded)
    map_path.write_text(json.dumps(blind, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--round", default="final")
    p.add_argument("--tasks")
    main(p.parse_args())
