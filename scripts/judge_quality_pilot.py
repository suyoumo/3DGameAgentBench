"""Judge a captured pilot through the integrated channels with bounded concurrency."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.static_evidence_judge import evaluate_round, write_json
from scripts.native_visual_judge import evaluate_visual
from scripts.runtime_evidence_judge import evaluate_runtime
from scripts.merge_evidence_scores import merge_round, read_channel


def run(root):
    rows = []
    # Sequential channels and variants share a maximum of two live requests.
    for task_dir in sorted(p for p in root.iterdir() if p.is_dir() and (p / "specification.json").exists()):
        for variant in sorted(p for p in task_dir.iterdir() if p.is_dir() and (p / "runtime-config.json").exists()):
            started = time.monotonic()
            channels = {}
            for channel, invoke in (("static", evaluate_round), ("visual", evaluate_visual), ("runtime", evaluate_runtime)):
                config = json.loads((variant / f"{channel}-config.json").read_text())
                workers = config.setdefault("workers", 2)
                if type(workers) is not int or not 1 <= workers <= 2:
                    raise ValueError("Pilot workers must be an integer from one to two")
                result = invoke(config)
                channels[channel] = read_channel(Path(config["output"]) / "result.json")
                print(json.dumps({"task": task_dir.name, "variant": variant.name, "channel": channel,
                                  "atoms": result.get("atom_count"), "verdict_counts": result.get("verdict_counts")}), flush=True)
            spec_raw = (task_dir / "specification.json").read_bytes()
            plan_raw = (task_dir / "evaluation-plan.json").read_bytes()
            merged = merge_round(json.loads(spec_raw), **channels, plan=json.loads(plan_raw),
                                 plan_sha256=hashlib.sha256(plan_raw).hexdigest(),
                                 specification_sha256=hashlib.sha256(spec_raw).hexdigest())
            write_json(variant / "merged.json", merged)
            rows.append({"task": task_dir.name, "variant": variant.name,
                         "elapsed_seconds": round(time.monotonic() - started, 2),
                         "stability": merged["stability"], "definitive_stability": merged["definitive_stability"],
                         "atoms": [{"id": row["atom_id"], "verdict": row["verdict"],
                                    "raw": row["raw_verdicts_by_channel"]} for row in merged["merged_atoms"]]})
            write_json(root / "judgment-summary.json", {"formal_ranking": False, "rows": rows})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    run(parser.parse_args().root.resolve())
