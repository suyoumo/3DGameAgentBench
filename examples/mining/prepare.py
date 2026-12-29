"""Prepare the two-turn cube example for offline rubric design and gate checks."""
import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PACK = HERE.parent / "evaluation" / "T001"
sys.path.insert(0, str(HERE.parents[1]))

from app.services.rubric_decomposition.schema import DecompositionRequest
from scripts.prepare_rubric_design import prepare


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New directory for this example")
    out = parser.parse_args().output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    base = json.loads((PACK / "T001.json").read_text(encoding="utf-8"))
    task = base["task_key"]
    requests = out / "requests"
    history = []
    for row in base["rounds"]:
        checkpoint = {
            "checkpoint": row["round"],
            "task_prompt": (PACK / row["prompt_path"]).read_text(encoding="utf-8").strip(),
            "rubrics": [
                {"id": p["parent_id"], "text": p["parent_text"], "weight": p["weight"]}
                for p in row["parents"]
            ],
        }
        request = DecompositionRequest(**checkpoint, history=history)
        save(requests / f"CP{row['round']:02d}.json", request.model_dump(mode="json"))
        history.append(checkpoint)
    prepare(requests, [], out / "design", task)

    # The gate verifies the quote at a resolved, local evidence path.
    mined = json.loads((HERE / "T001.mined.json").read_text(encoding="utf-8"))
    for row in mined["rounds"]:
        for parent in row["hidden_parents"]:
            for ref in parent["would_fail"]["evidence_refs"]:
                ref["file"] = str((HERE / ref["file"]).resolve(strict=True))
    save(out / f"{task}.mined.json", mined)
    save(out / "分工包" / mined["group"] / "提交" / f"{task}.decomposition.json", base)
    print(f"Prepared {len(history)} checkpoints and one proposal under {out}")


if __name__ == "__main__":
    main()
