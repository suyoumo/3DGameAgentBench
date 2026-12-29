#!/usr/bin/env python3
"""Blind-stage each task's final-round artifacts for judging.

For every task in artifact_index.json, pick candidates (gpt6, opus5, kimik3,
gpt5.6 when they have the final round; other models fill in only when fewer
than two are available), shuffle them per task with a hash of the task key,
and copy each candidate's serve_root into stage/<KEY>/<LETTER>/ so judges
see neither model names nor source paths. Reuse only identical snapshots.
The letter→model map goes to _private/.

    stage_blind.py [--round final|<n>] [--tasks T001,U010]
"""
import argparse
import ast
import filecmp
import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime import OUTPUT_ROOT

OUT = OUTPUT_ROOT
PRIMARY = ["gpt6", "opus5", "kimik3", "gpt5.6"]
FALLBACK = ["deepseek-v4-pro", "qwen3.8max非0902", "deepseek-v4-flash-vision"]
SKIP_DIRS = {"node_modules", "logs", "conversations", "tests", "qa", "screenshots", "__pycache__"}
SKIP_NAMES = {"AGENTS.md", "CLAUDE.md", "README.md", "SCORECARD.md", "checkpoint.json"}


def inventory(src, rel, *, filtered):
    """Include directories so empty, missing and unexpected paths also count."""
    if src.is_symlink():
        raise ValueError(f"Symlinks are not allowed in a blind snapshot: {src}")
    if src.is_file():
        yield rel, src
        return
    if not src.is_dir():
        raise ValueError(f"Missing or unsupported path: {src}")
    yield rel, None
    for item in src.iterdir():
        if filtered and (item.name.startswith(".") or item.name in (SKIP_DIRS if item.is_dir() else SKIP_NAMES)):
            continue
        yield from inventory(item, rel / item.name, filtered=filtered)


def stage_task(stage, files, manifest, mapping, blind, map_path):
    key = manifest["key"]
    if stage.exists() or stage.is_symlink() or key in blind:
        current = dict(inventory(stage, Path(), filtered=False))
        current.pop(Path(), None)
        metadata = current.pop(Path("candidates.json"), None)
        if (not metadata or json.loads(metadata.read_text(encoding="utf-8")) != manifest
                or blind.get(key) != mapping or files.keys() != current.keys()):
            raise ValueError(f"{key}: staged candidates, round, or file list changed")
        for rel, source in files.items():
            existing = current[rel]
            if source is None and existing is None:
                continue
            if (not source or not existing or source.samefile(existing)
                    or not filecmp.cmp(source, existing, shallow=False)):
                raise ValueError(f"{key}: conflicting staged file {rel}")
        return

    stage.parent.mkdir(exist_ok=True)
    map_path.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=OUT) as tmp:
        snapshot = Path(tmp) / "snapshot"
        for rel, source in files.items():
            destination = snapshot / rel
            if source is None:
                destination.mkdir(parents=True, exist_ok=True)
            else:
                shutil.copy2(source, destination)
        (snapshot / "candidates.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        blind[key] = mapping
        updated = Path(tmp) / "blind_map.json"
        updated.write_text(json.dumps(blind, ensure_ascii=False, indent=1), encoding="utf-8")
        snapshot.rename(stage)
        updated.replace(map_path)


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
    index = json.loads((OUT / "artifact_index.json").read_text(encoding="utf-8"))["tasks"]
    wanted = set(args.tasks.split(",")) if args.tasks else None
    private = OUT / "_private"
    map_path = private / "blind_map.json"
    if any(path.is_symlink() for path in (private, map_path, OUT / "stage")):
        raise ValueError("Staging and private maps must not be symlinks")
    blind = json.loads(map_path.read_text(encoding="utf-8")) if map_path.exists() else {}
    missing = (wanted or set(blind)) - index.keys()
    if missing:
        raise ValueError(f"Tasks missing from the artifact index: {sorted(missing)}")
    for key, task in sorted(index.items()):
        if wanted and key not in wanted:
            continue
        if not key or Path(key).name != key or key == "..":
            raise ValueError(f"Invalid task key: {key}")
        stage = OUT / "stage" / key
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
            if key in blind or stage.exists() or stage.is_symlink():
                raise ValueError(f"{key}: staged task has no current candidate for round {target}")
            print(f"{key}: no candidate has round {target}")
            continue
        excluded = [m for m in PRIMARY if (models.get(m) or {}).get("rounds") and not has(m)]
        chosen.sort(key=lambda m: hashlib.sha256(f"{key}:{m}".encode()).hexdigest())
        cands, files, mapping = [], {}, {"_excluded": excluded}
        for letter, m in zip("ABCDEFG", chosen):
            info = models[m]
            r = target if target != "final" else final_round(info)
            e = info["rounds"][r]
            root = Path(e["serve_root"])
            entry = Path(e["entry"]).relative_to(root)
            if not root.is_dir() or OUT.is_relative_to(root.resolve()):
                raise ValueError(f"Invalid or overlapping serve root: {root}")
            files.update(inventory(root, Path(letter), filtered=True))
            if not files.get(Path(letter) / entry):
                raise ValueError(f"Missing or excluded game entry: {entry}")
            for rel, src in (e.get("asset_overlay") or {}).items():
                if not rel or Path(rel).name != rel or rel == ".." or OUT.is_relative_to(Path(src).resolve()):
                    raise ValueError(f"Invalid asset overlay: {rel}")
                for path, source in inventory(Path(src), Path(letter) / rel, filtered=True):
                    files.setdefault(path, source)  # Overlays only fill gaps in the game tree.
            cands.append({"letter": letter, "round": int(r),
                          "entry": entry.as_posix(),
                          "missing_rounds": info.get("missing_rounds", [])})
            mapping[letter] = m
        manifest = {"key": key, "rounds_expected": expected, "candidates": cands}
        stage_task(stage, files, manifest, mapping, blind, map_path)
        print(key, " ".join(f"{c['letter']}:r{c['round']}" for c in cands), "excluded:", excluded)
    if not map_path.exists():
        private.mkdir(exist_ok=True)
        map_path.write_text("{}", encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--round", default="final")
    p.add_argument("--tasks")
    try:
        main(p.parse_args())
    except (OSError, ValueError, KeyError) as error:
        p.exit(1, f"Cannot stage candidates: {error}. Check inputs and choose a fresh SOTA_EVAL_OUTPUT_ROOT.\n")
