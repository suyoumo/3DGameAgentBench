"""Prepare rubric_cp_v1 manifests and per-checkpoint authoring inputs offline.

Reuse Task Prompts verbatim and extract only the title and acceptance criterion
from each CP's original scoring table. Human scores and later reviews are excluded.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.trajectory_eval import compile_rubric_rounds


EXAMPLE = """Example games.json
{
  "demo": {
    "title": "Demo",
    "built_folder": "demo",
    "prompt_folder": "demo",
    "prompt_pattern": "round{cp}_prompt.md",
    "entry_pattern": "cp{cp}/index.html",
    "checkpoints": 2,
    "rubric_count": 3
  }
}

Built_Games/demo contains the game files and 供题文档.md. Section ## 2.
of that document must have one ### 第 N 轮 heading for each checkpoint.
For separate tables, set "rubric_pattern" to "scores/c{cp}.md" instead.
The first three table headers are #, 评分点 and 怎么算对. Prompt files
are relative to Task Prompts/demo. An optional model_label is caller-supplied.

The output includes demo.json, summary.json and requests/demo/CP01.json
through CP02.json. Pass the CP files to author_atomic_rubrics.py or their
directory to prepare_rubric_design.py.
"""


def source_path(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError(f"Expected a relative path inside {root}: {name}")
    return path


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


def build_manifest(tasks_root: Path, game: str, config: dict, games_file: Path) -> dict:
    if not isinstance(config, dict):
        raise ValueError(f"{game}: expected a JSON object")
    for key in ("title", "built_folder", "prompt_folder", "prompt_pattern", "entry_pattern"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"{game}: expected nonempty {key}")
    for key in ("rubric_pattern", "model_label"):
        if config.get(key) is not None and (not isinstance(config[key], str) or not config[key].strip()):
            raise ValueError(f"{game}: expected nonempty text or null for {key}")
    for key in ("checkpoints", "rubric_count"):
        if type(config.get(key)) is not int or config[key] < 1:
            raise ValueError(f"{game}: expected a positive integer for {key}")
    label = config.get("model_label")
    root = source_path(tasks_root / "Built_Games", config["built_folder"])
    prompt_root = source_path(tasks_root / "Task Prompts", config["prompt_folder"])
    pattern = config.get("rubric_pattern")
    if not pattern:
        document = source_path(root, "供题文档.md")
        original_rounds = document_rounds(document.read_text(encoding="utf-8-sig"), game,
                                          config["checkpoints"])
    rounds = []
    for checkpoint in range(1, config["checkpoints"] + 1):
        prompt = source_path(prompt_root, config["prompt_pattern"].format(cp=checkpoint))
        if not prompt.read_text(encoding="utf-8-sig").strip():
            raise ValueError(f"Empty prompt: {prompt}")
        entry = config["entry_pattern"].format(cp=checkpoint)
        if pattern:
            rubric_file = source_path(root, pattern.format(cp=checkpoint))
            criteria, rubric_sources = table_rows(rubric_file.read_text(encoding="utf-8-sig"), game, checkpoint)
        else:
            rubric_file = document
            criteria, rubric_sources = original_rounds[checkpoint]
        rounds.append({
            "checkpoint": checkpoint,
            "entry": entry,
            "prompt_file": str(prompt),
            "criteria": criteria,
            "source_provenance": {
                "prompt": file_source(prompt),
                "rubric_table": {**file_source(rubric_file), "rows": rubric_sources},
                "game_entry": file_source(source_path(root, entry)),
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
        "model_label": label,
        "model_identity_status": "unknown" if label is None else "declared_label",
        "source_provenance": {
            "scope": "Only each CP's original scoring table; history is context, not additional criteria.",
            "rubric_columns": ["评分点", "怎么算对"],
            "weights": "No source weights; each original rubric has weight 1.",
            "model_label_source": file_source(games_file) if label else None,
            "model_identity_note": "Generation model is not recorded for this trajectory."
                                   if label is None else "Label declared in the input mapping.",
        },
        "rounds": rounds,
    }


def prepare(tasks_root: Path, output: Path, games_file: Path | None = None) -> dict:
    """Validate every input before writing a new, immutable preparation directory."""
    if output.exists():
        raise FileExistsError(f"Output already exists; choose a new directory: {output}")
    games_file = (games_file or tasks_root / "games.json").resolve()
    games = json.loads(games_file.read_text(encoding="utf-8-sig"))
    if not isinstance(games, dict) or not games:
        raise ValueError("Expected a nonempty JSON mapping from game IDs to settings")
    seen = {"summary"}
    manifests, requests = {}, {}
    for game, config in games.items():
        if not re.fullmatch(r"\w[\w.-]*", game) or game.casefold() in seen:
            raise ValueError(f"Invalid or conflicting game ID: {game}")
        seen.add(game.casefold())
        manifest = build_manifest(tasks_root, game, config, games_file)
        manifests[game] = manifest
        rounds = [{**row, "prompt": Path(row["prompt_file"]).read_text(encoding="utf-8-sig")}
                  for row in manifest["rounds"]]
        requests[game] = compile_rubric_rounds({"rounds": rounds})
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
    for game, rounds in requests.items():
        directory = output / "requests" / game
        directory.mkdir(parents=True)
        for row in rounds:
            path = directory / f"CP{row['checkpoint']:02d}.json"
            path.write_text(json.dumps(row["frozen_rubric_input"], ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tasks-root", type=Path, required=True, help="Legacy Built_Games and Task Prompts tree")
    parser.add_argument("--games", type=Path, help="Game mapping JSON, default <tasks-root>/games.json")
    parser.add_argument("--output", type=Path, required=True, help="New directory for manifests and CP requests")
    args = parser.parse_args()
    try:
        summary = prepare(args.tasks_root, args.output.resolve(), args.games)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
