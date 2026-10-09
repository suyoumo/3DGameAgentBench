"""Prepare the three existing games for rubric_cp_v1 without running models.

Reuse Task Prompts verbatim and extract only the title and acceptance criterion
from each CP's original scoring table. Human scores and later reviews are excluded.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re


GAMES = {
    "dirge": {
        "title": "地下挽歌",
        "built_folder": "3drpg_地下挽歌（难度要求不达标）",
        "prompt_folder": "817_1_3drpg_地下挽歌",
        "prompt_pattern": "round{cp}_prompt.md",
        "entry_pattern": "cursor_opus_5/cp{cp}/index.html",
        "checkpoints": 7,
        "rubric_count": 44,
        "model_label": "Cursor + Opus 5",
    },
    "gun": {
        "title": "未来感枪战",
        "built_folder": "3D未来感枪战Game",
        "prompt_folder": "817_2_3D未来感枪战Game",
        "prompt_pattern": "c{cp}_model_input.md",
        "entry_pattern": "opus5_rounds/cp{cp}/index.html",
        "checkpoints": 6,
        "rubric_count": 38,
        "model_label": "Claude Opus 5",
    },
    "cafe": {
        "title": "猫咖",
        "built_folder": "cat_cafe_manager_3d（难度要求不达标）",
        "prompt_folder": "817_4_cat_cafe_manager_3d",
        "prompt_pattern": "round{cp}_prompt.md",
        "entry_pattern": "rounds/cp{cp}/index.html",
        "checkpoints": 7,
        "rubric_count": 46,
        "model_label": None,
    },
}


def file_source(path: Path) -> dict:
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def table_rows(text: str, game: str, checkpoint: int, line_offset: int = 0) -> tuple[list, list]:
    """Copy original table fields, preserving conflicting title/criterion values."""
    criteria, sources = [], []
    in_table = False
    for line_number, line in enumerate(text.splitlines(), line_offset + 1):
        if not line.strip().startswith("|"):
            in_table = False
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if cells[:3] == ["#", "评分点", "怎么算对"]:
            in_table = True
            continue
        if not in_table or not cells[0].isdigit():
            continue
        if len(cells) < 3 or not cells[1] or not cells[2]:
            raise ValueError(f"{game} cp{checkpoint}: incomplete rubric on line {line_number}")
        if int(cells[0]) != len(criteria) + 1:
            raise ValueError(f"{game} cp{checkpoint}: rubric row numbers must start at 1 and be consecutive")
        criterion_id = f"{game}.cp{checkpoint}.r{cells[0]}"
        criteria.append({
            "id": criterion_id,
            "description": f"评分点：{cells[1]}\n判定标准：{cells[2]}",
            "weight": 1,
        })
        sources.append({"criterion_id": criterion_id, "line": line_number,
                        "title": cells[1], "judgment": cells[2]})
    if not criteria:
        raise ValueError(f"{game} cp{checkpoint}: original scoring table is empty or missing")
    return criteria, sources


def document_rounds(text: str, game: str, checkpoints: int) -> dict:
    """Select only section 2, before later revisions, reviews, and score summaries."""
    start = re.search(r"^##\s+2\.", text, re.M)
    if start is None:
        raise ValueError(f"{game}: original round section is missing")
    next_section = re.search(r"^##\s+", text[start.end():], re.M)
    end = start.end() + next_section.start() if next_section else len(text)
    original = text[start.start():end]
    headings = list(re.finditer(r"^### 第\s*(\d+)\s*轮[^\n]*", original, re.M))
    if [int(heading.group(1)) for heading in headings] != list(range(1, checkpoints + 1)):
        raise ValueError(f"{game}: expected consecutive CP1–{checkpoints} in original round section")
    result = {}
    for index, heading in enumerate(headings):
        section_start = start.start() + heading.end()
        section_end = start.start() + headings[index + 1].start() if index + 1 < len(headings) else end
        result[index + 1] = table_rows(text[section_start:section_end], game, index + 1,
                                       text[:section_start].count("\n"))
    return result


def build_manifest(tasks_root: Path, game: str) -> dict:
    config = GAMES[game]
    root = tasks_root.resolve() / "Built_Games" / config["built_folder"]
    prompt_root = tasks_root.resolve() / "Task Prompts" / config["prompt_folder"]
    document = root / "供题文档.md"
    original_rounds = None
    if game != "gun":
        original_rounds = document_rounds(document.read_text(encoding="utf-8-sig"), game,
                                          config["checkpoints"])
    rounds = []
    for checkpoint in range(1, config["checkpoints"] + 1):
        prompt = prompt_root / config["prompt_pattern"].format(cp=checkpoint)
        if not prompt.read_text(encoding="utf-8-sig").strip():
            raise ValueError(f"Empty prompt: {prompt}")
        entry = config["entry_pattern"].format(cp=checkpoint)
        rubric_file = root / f"opus5_scores/c{checkpoint}.md" if game == "gun" else document
        criteria, rubric_sources = (table_rows(rubric_file.read_text(encoding="utf-8-sig"), game, checkpoint)
                                    if game == "gun" else original_rounds[checkpoint])
        rounds.append({
            "checkpoint": checkpoint,
            "entry": entry,
            "prompt_file": str(prompt),
            "criteria": criteria,
            "source_provenance": {
                "prompt": file_source(prompt),
                "rubric_table": {**file_source(rubric_file), "rows": rubric_sources},
                "game_entry": file_source(root / entry),
            },
        })
    count = sum(len(item["criteria"]) for item in rounds)
    if count != config["rubric_count"]:
        raise ValueError(f"{game}: expected {config['rubric_count']} original rubrics, found {count}")
    return {
        "scoring_protocol": "rubric_cp_v1",
        "title": config["title"],
        "game_id": game,
        "root": str(root),
        "model_label": config["model_label"],
        "model_identity_status": "unknown" if config["model_label"] is None else "documented_label",
        "source_provenance": {
            "scope": "Only each CP's original scoring table; history is context, not additional criteria.",
            "rubric_columns": ["评分点", "怎么算对"],
            "weights": "No source weights; each original rubric has weight 1.",
            "model_label_source": file_source(document) if config["model_label"] else None,
            "model_identity_note": "Generation model is not recorded for this trajectory."
                                   if config["model_label"] is None else "Label copied from the source document.",
        },
        "rounds": rounds,
    }


def prepare(tasks_root: Path, output: Path) -> dict:
    """Validate every input before writing a new, immutable preparation directory."""
    if output.exists():
        raise FileExistsError(f"Output already exists; choose a new directory: {output}")
    manifests = {game: build_manifest(tasks_root, game) for game in GAMES}
    summary = {
        "scoring_protocol": "rubric_cp_v1",
        "game_execution": False,
        "games": [{"game": game, "manifest": f"{game}.json", "checkpoints": len(manifest["rounds"]),
                   "rubrics": sum(len(item["criteria"]) for item in manifest["rounds"]),
                   "model_label": manifest["model_label"]} for game, manifest in manifests.items()],
        "checkpoints": sum(len(manifest["rounds"]) for manifest in manifests.values()),
        "rubrics": sum(len(item["criteria"]) for manifest in manifests.values() for item in manifest["rounds"]),
    }
    output.mkdir(parents=True)
    for name, data in {**manifests, "summary": summary}.items():
        (output / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks-root", type=Path, default=Path("C:/Github/3dgamebench_tasks"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.tasks_root, args.output.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
