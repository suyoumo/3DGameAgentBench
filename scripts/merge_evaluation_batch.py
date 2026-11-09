"""Merge all completed static rounds with optional visual/runtime channels and frozen plans."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.merge_evidence_scores import merge_round, read_channel


def merge_batch(static_root, output_root, visual_root=None, runtime_root=None, plan_root=None):
    outputs = []
    for static_path in sorted(Path(static_root).glob("*/cp*/result.json")):
        static = read_channel(static_path)
        task, checkpoint = static["task"], static["checkpoint"]
        cp = f"cp{checkpoint:02d}"
        config_path = static_path.parent / "config.json"
        config = json.loads(config_path.read_text())
        spec_path = Path(config["specification"])
        spec_raw = spec_path.read_bytes()
        spec = json.loads(spec_raw.decode("utf-8-sig"))
        plan = plan_sha256 = None
        if plan_root:
            plan_path = Path(plan_root) / f"{task}-{cp}.plan.json"
            plan_raw = plan_path.read_bytes()
            plan = json.loads(plan_raw)
            if plan.get("spec_sha256") != hashlib.sha256(spec_raw).hexdigest():
                raise ValueError(f"plan/specification mismatch for {task} {cp}")
            plan_sha256 = hashlib.sha256(plan_raw).hexdigest()
        visual = runtime = None
        if visual_root:
            visual_path = Path(visual_root) / task / cp / "result.json"
            visual = read_channel(visual_path) if visual_path.exists() else None
        if runtime_root:
            runtime_path = Path(runtime_root) / task / cp / "result.json"
            runtime = read_channel(runtime_path) if runtime_path.exists() else None
        result = merge_round(spec, static, visual, runtime, plan, plan_sha256, hashlib.sha256(spec_raw).hexdigest())
        output = Path(output_root) / task / cp / "result.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        outputs.append(result)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static-root", type=Path, required=True)
    parser.add_argument("--visual-root", type=Path)
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--plan-root", type=Path)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    results = merge_batch(args.static_root, args.output_root, args.visual_root,
                          args.runtime_root, args.plan_root)
    print(json.dumps({"merged_rounds": len(results),
                      "tasks": sorted({row["task"] for row in results})}, ensure_ascii=False))


if __name__ == "__main__":
    main()
