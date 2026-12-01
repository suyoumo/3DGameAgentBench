"""Bind every (task, model) final checkpoint and split it into one shard per parent rubric.

    python scripts/prepare_batch_units.py --archive <6组58题归档> --runs <HardBench_54题_5模型> \
        --spec-root <specs> [--models gpt6-astra ...] [--tasks T003 T009]

Each unit runs the official preflight (`hardbench_results.py run --pruned-authoring-final
--preflight-only`), then `prepare_final_only_shards.prepare` narrows the bound trajectory to one
parent. Units whose preflight fails are recorded, never silently skipped.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from app.services.scene_harness import HARDBENCH_V5_XHIGH_JUDGE_HARNESS  # noqa: E402
from scripts.prepare_final_only_shards import prepare as prepare_shards  # noqa: E402

DEFAULT_MODELS = ("gpt6-astra", "claude-opus-55-1m", "claude-opus-5-1m")
HARNESS = HARDBENCH_V5_XHIGH_JUDGE_HARNESS


def tasks(archive: Path) -> dict[str, Path]:
    """Map task key to its group package directory."""
    found: dict[str, Path] = {}
    for group in sorted(archive.glob("第*组_*题")):
        if not (group / "package.json").is_file():
            continue
        for task_dir in sorted(p for p in group.iterdir() if (p / f"{p.name}.json").is_file()):
            found[task_dir.name] = group
    return found


def model_folder(runs: Path, key: str, model: str) -> Path | None:
    matches = sorted(p for p in runs.glob(f"{key}_*") if (p / model / "package.json").is_file())
    return matches[0] / model if len(matches) == 1 else None


def preflight(result: Path, group: Path, key: str, spec: Path, harness: str) -> subprocess.CompletedProcess:
    argv = [sys.executable, str(REPO / "scripts/hardbench_results.py"), "run", str(result),
            "--package", str(group), "--task", key, "--final-round-only", "--pruned-authoring-final",
            "--preflight-only", "--judge-harness", harness, "--output-dir", str(spec)]
    return subprocess.run(argv, cwd=str(REPO), capture_output=True, text=True, timeout=1800)


def inputs_of(spec: Path) -> Path | None:
    matches = sorted(spec.glob("*/hb5-*/inputs/trajectory.json"))
    return matches[-1].parent if matches else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--spec-root", type=Path, required=True)
    parser.add_argument("--models", nargs="*", default=list(DEFAULT_MODELS))
    parser.add_argument("--tasks", nargs="*")
    parser.add_argument("--harness", default=HARNESS)
    args = parser.parse_args()

    group_of = tasks(args.archive)
    selected = {key: group for key, group in group_of.items() if not args.tasks or key in args.tasks}
    report = []
    for key, group in selected.items():
        for model in args.models:
            result = model_folder(args.runs, key, model)
            unit = args.spec_root / key / model
            row = {"task": key, "model": model, "unit": str(unit)}
            if result is None:
                report.append({**row, "status": "missing-model-folder"})
                continue
            if (unit / "parent_shards").is_dir() and any((unit / "parent_shards").iterdir()):
                report.append({**row, "status": "already-prepared"})
                continue
            done = preflight(result, group, key, unit, args.harness)
            inputs = inputs_of(unit)
            if inputs is None:
                report.append({**row, "status": "preflight-failed", "detail": (done.stdout + done.stderr)[-600:]})
                continue
            try:
                written = prepare_shards(inputs, unit / "parent_shards", harness=args.harness)
            except ValueError as error:
                report.append({**row, "status": "shard-failed", "detail": str(error)})
                continue
            count = len(written)
            report.append({**row, "status": "prepared", "shards": count})
            print(json.dumps(report[-1], ensure_ascii=False), flush=True)
    (args.spec_root / "_prepare_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
