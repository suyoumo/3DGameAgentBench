import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest


source = Path(__file__).resolve().parents[1] / "scripts/prepare_rubric_cp_inputs.py"
spec = importlib.util.spec_from_file_location("rubric_cp_inputs", source)
inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inputs)

GAMES = {
    game: {
        "title": f"Demo {game}", "built_folder": game, "prompt_folder": game,
        "prompt_pattern": "round{cp}_prompt.md", "entry_pattern": "game/cp{cp}/index.html",
        "checkpoints": count, "rubric_count": rubrics,
    }
    for game, count, rubrics in (("garden", 7, 44), ("race", 6, 38), ("cafe", 7, 46))
}
GAMES["race"].update(rubric_pattern="scores/c{cp}.md", model_label="demo")


TABLE = """| # | 评分点 | 怎么算对 | 人工得分 | 备注 |
|---|---|---|---|---|
| 1 | 耐心条倒计时 120s | 入座后约 60 秒耗尽 | 不对 | 人工秘密结论 |
"""


def test_preserves_title_conflicts_without_human_scores():
    criteria, sources = inputs.table_rows(TABLE, "cafe", 1)
    assert criteria == [{"id": "cafe.cp1.r1", "description": "评分点：耐心条倒计时 120s\n判定标准：入座后约 60 秒耗尽", "weight": 1}]
    assert sources == [{"criterion_id": "cafe.cp1.r1", "line": 3,
                        "title": "耐心条倒计时 120s", "judgment": "入座后约 60 秒耗尽"}]
    assert "人工" not in json.dumps([criteria, sources], ensure_ascii=False)


def test_only_original_cp_tables_are_extracted():
    text = "## 1. 简介\n" + TABLE + "\n## 2. 逐轮内容\n### 第 1 轮\n" + TABLE
    text += "\n### 第 2 轮\n" + TABLE.replace("约 60 秒", "约 40 秒")
    text += "\n## 3. 末轮复核\n### 第 3 轮\n" + TABLE.replace("约 60 秒", "追加规则")
    rows = inputs.document_rounds(text, "cafe", 2)
    assert list(rows) == [1, 2]
    assert [len(criteria) for criteria, _ in rows.values()] == [1, 1]
    assert "40 秒" in rows[2][0][0]["description"]
    assert "追加规则" not in json.dumps(rows, ensure_ascii=False)
    for _, sources in rows.values():
        assert text.splitlines()[sources[0]["line"] - 1].startswith("| 1 |")


@pytest.mark.parametrize("text", [TABLE.replace("| 1 |", "| 2 |"), TABLE + TABLE, "no scoring table"])
def test_rejects_missing_or_misnumbered_rubrics(text):
    with pytest.raises(ValueError):
        inputs.table_rows(text, "cafe", 1)


def fixture_tasks(tmp_path):
    (tmp_path / "games.json").write_text(json.dumps(GAMES), encoding="utf-8")
    for game, config in GAMES.items():
        root = tmp_path / "Built_Games" / config["built_folder"]
        prompt_root = tmp_path / "Task Prompts" / config["prompt_folder"]
        root.mkdir(parents=True)
        prompt_root.mkdir(parents=True)
        sections = ["# Source model labels\n## 2. 逐轮内容\n"]
        for cp in range(1, config["checkpoints"] + 1):
            count = config["rubric_count"] // config["checkpoints"] + (cp <= config["rubric_count"] % config["checkpoints"])
            table = "| # | 评分点 | 怎么算对 | 人工得分 | 备注 |\n|---|---|---|---|---|\n"
            table += "".join(f"| {row} | 标题 {row} | 原文 {game} {cp} {row} | 对 | 人工秘密结论 |\n"
                             for row in range(1, count + 1))
            sections.append(f"### 第 {cp} 轮\n{table}\n")
            if "rubric_pattern" in config:
                table_path = root / config["rubric_pattern"].format(cp=cp)
                table_path.parent.mkdir(exist_ok=True)
                table_path.write_text(table, encoding="utf-8")
            (prompt_root / config["prompt_pattern"].format(cp=cp)).write_text(f"Original {game} prompt CP{cp}\n", encoding="utf-8")
            entry = root / config["entry_pattern"].format(cp=cp)
            entry.parent.mkdir(parents=True)
            entry.write_text("<html>Existing game</html>", encoding="utf-8")
        if "rubric_pattern" not in config:
            (root / "供题文档.md").write_text("".join(sections) + "## 3. 追加规则\n" + TABLE, encoding="utf-8")


def test_prepares_all_twenty_cps_and_128_rubrics_without_rewriting_prompts(tmp_path):
    fixture_tasks(tmp_path)
    output = tmp_path / "new-inputs"
    summary = inputs.prepare(tmp_path, output)
    assert summary["checkpoints"] == 20
    assert summary["rubrics"] == 128
    assert summary["game_execution"] is False
    for game, config in GAMES.items():
        manifest = json.loads((output / f"{game}.json").read_text(encoding="utf-8"))
        assert manifest["scoring_protocol"] == "rubric_cp_v1"
        assert len(manifest["rounds"]) == config["checkpoints"]
        assert sum(len(item["criteria"]) for item in manifest["rounds"]) == config["rubric_count"]
        assert "人工秘密结论" not in json.dumps(manifest, ensure_ascii=False)
        for cp, item in enumerate(manifest["rounds"], 1):
            assert item["checkpoint"] == cp
            prompt = Path(item["prompt_file"])
            assert "Task Prompts" in prompt.parts
            assert prompt.read_text(encoding="utf-8") == f"Original {game} prompt CP{cp}\n"
            assert item["source_provenance"]["prompt"] == inputs.file_source(prompt)
            assert all(set(row) == {"id", "description", "weight"} for row in item["criteria"])
            assert all(f".cp{cp}." in row["id"] for row in item["criteria"])
            request = json.loads((output / "requests" / game / f"CP{cp:02d}.json").read_text(encoding="utf-8"))
            assert request["task_prompt"] == prompt.read_text(encoding="utf-8")
            assert [r["checkpoint"] for r in request["history"]] == list(range(1, cp))
            assert [r["id"] for r in request["rubrics"]] == [c["id"] for c in item["criteria"]]
            assert "人工秘密结论" not in json.dumps(request, ensure_ascii=False)
    cafe = json.loads((output / "cafe.json").read_text(encoding="utf-8"))
    assert cafe["model_label"] is None
    assert cafe["model_identity_status"] == "unknown"
    with pytest.raises(FileExistsError, match="already exists"):
        inputs.prepare(tmp_path, output)


def test_invalid_source_does_not_write_partial_manifests(tmp_path):
    fixture_tasks(tmp_path)
    config = GAMES["cafe"]
    document = tmp_path / "Built_Games" / config["built_folder"] / "供题文档.md"
    document.write_text(document.read_text(encoding="utf-8").replace("### 第 7 轮", "### 第 8 轮"), encoding="utf-8")
    with pytest.raises(ValueError, match="consecutive CP1"):
        inputs.prepare(tmp_path, tmp_path / "new-inputs")
    assert not (tmp_path / "new-inputs").exists()


def test_cli_custom_games_mapping_feeds_design_requests(tmp_path):
    fixture_tasks(tmp_path)
    mapping = tmp_path / "selection.json"
    mapping.write_text(json.dumps({"race": GAMES["race"]}), encoding="utf-8")
    output = tmp_path / "inputs"
    subprocess.run([sys.executable, str(source), "--tasks-root", str(tmp_path),
                    "--games", str(mapping), "--output", str(output)], check=True)
    manifest = json.loads((output / "race.json").read_text(encoding="utf-8"))
    assert manifest["model_identity_status"] == "declared_label"
    assert manifest["source_provenance"]["model_label_source"] == inputs.file_source(mapping)
    assert not (output / "cafe.json").exists()
    subprocess.run([sys.executable, str(source.with_name("prepare_rubric_design.py")),
                    "--task-id", "T901", "--requests", str(output / "requests" / "race"),
                    "--output", str(tmp_path / "design")], check=True)
    request = json.loads((tmp_path / "design" / "request.json").read_text(encoding="utf-8"))
    assert len(request["rounds"]) == GAMES["race"]["checkpoints"]


@pytest.mark.parametrize("name", ["../escape", "summary", "Summary", "nested/file"])
def test_rejects_invalid_output_names(tmp_path, name):
    (tmp_path / "games.json").write_text(json.dumps({name: GAMES["race"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="game ID"):
        inputs.prepare(tmp_path, tmp_path / "inputs")
    assert not (tmp_path / "inputs").exists()
