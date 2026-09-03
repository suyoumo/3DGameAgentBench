import importlib.util
import json
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "scripts" / "convert_asset_pack.py"
SPEC = importlib.util.spec_from_file_location("convert_asset_pack", MODULE_PATH)
converter = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(converter)


def write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_detect_supported_formats(tmp_path):
    cafe = tmp_path / "cafe"
    (cafe / "rouds").mkdir(parents=True)
    assert converter.detect_format(cafe) == "cafe"

    l4d = tmp_path / "l4d"
    (l4d / "models").mkdir(parents=True)
    (l4d / "rounds" / "assets").mkdir(parents=True)
    assert converter.detect_format(l4d) == "l4d"

    corner = tmp_path / "corner"
    (corner / "validation-runs").mkdir(parents=True)
    assert converter.detect_format(corner) == "corner"

    selfcontained = tmp_path / "selfcontained"
    write(selfcontained / "rounds" / "cp1" / "index.html", "<canvas></canvas>")
    write(selfcontained / "kimi" / "rounds" / "cp1" / "index.html", "<canvas></canvas>")
    assert converter.detect_format(selfcontained) == "selfcontained"


def test_markdown_table_scoring_points():
    text = """
| ID | 类型 | 严格通过条件 |
| --- | --- | --- |
| R1-01 | 新增 | 游戏可以打开 |
| R1-02 | 移除 | 旧按钮不再出现 |
"""
    points = converter.score_points_from_markdown(text, 1)
    assert [point["point_id"] for point in points] == ["R1-01", "R1-02"]
    assert points[0]["expected_result"] == "游戏可以打开"
    assert points[1]["category"] == "remove"


def test_bilingual_scoring_prefers_chinese_and_preserves_english():
    warnings = []
    text = """
## 中文评分标准
| # | 评分点 | 怎么算对 |
|---|---|---|
| 1 | 顾客展示 | 顾客头顶展示气泡 |
| 2 | 收费计数 | 金额正确累加 |

## English Evaluation Criteria
| # | Criterion | Pass condition |
|---|---|---|
| 1 | Customer display | Bubble appears above customer |
| 2 | Payment counter | Payment total increments correctly |
"""
    points = converter.score_points_from_markdown(text, 1, warnings)
    assert [point["point_id"] for point in points] == ["1", "2"]
    assert [point["operation"] for point in points] == ["顾客展示", "收费计数"]
    assert points[0]["operation_en"] == "Customer display"
    assert points[0]["expected_result_en"] == "Bubble appears above customer"
    assert warnings == [
        "round 1: matching bilingual scoring tables detected; selected Chinese criteria (2 points) and preserved English text"
    ]


def test_duplicate_point_ids_are_disambiguated_and_reported(tmp_path):
    source = tmp_path / "cafe"
    write(source / "rouds" / "cp1" / "index.html", "<canvas></canvas>")
    write(source / "kimi_k3" / "rouds" / "cp1" / "index.html", "<canvas></canvas>")
    write(source / "c1_evaluation.md", """
## 中文评分标准
| # | 评分点 | 怎么算对 |
|---|---|---|
| 1 | 首个检查 | 首个结果正确 |
| 1 | 第二个检查 | 第二个结果正确 |
""")
    task_dir = converter.convert(source, tmp_path / "output", "cafe")
    rounds = json.loads((task_dir / "rounds-and-scoring.json").read_text())
    assert [point["point_id"] for point in rounds["rounds"][0]["scoring_points"]] == ["1", "1#2"]
    report = json.loads((task_dir / "conversion-report.json").read_text())
    assert any("duplicate point_id values were disambiguated (1->1#2)" in warning for warning in report["warnings"])
    assert any("duplicate point_id values were disambiguated" in warning for warning in report["rounds"][0]["warnings"])


def test_task_slug_is_readable_and_stable():
    assert converter.task_slug("求生之路") == "left-4-dead"
    assert converter.task_slug("另一个中文题目").startswith("task-")
    assert converter.task_slug("another_game") == "another_game"


def test_cumulative_points_are_split_by_round(tmp_path):
    source = tmp_path / "selfcontained"
    write(source / "final_cumulative_evaluation_bilingual.md", """
| Criterion | 功能域 / Capability | Model A | Model B |
|---|---|---:|---:|
| `c1_scene` | 首帧场景正确 | ✅ | ✅ |
| `c1_move` | 移动正确 | ✅ | ✅ |
| `c2_build` | 建造正确 | ✅ | ❌ |
| `c2_cost` | 扣费正确 | ✅ | ✅ |
""")
    points, path, confidence = converter.scoring_for(source, "selfcontained", 1)
    assert [point["point_id"] for point in points] == ["c1_scene", "c1_move"]
    assert path == "final_cumulative_evaluation_bilingual.md"
    assert confidence == "high-cumulative"


def test_alternate_index_is_normalized_and_reported(tmp_path):
    source = tmp_path / "cafe"
    write(source / "rouds" / "cp1" / "index copy.html", "<canvas></canvas>")
    write(source / "kimi_k3" / "rouds" / "cp1" / "index.html", "<canvas></canvas>")
    write(source / "c1_evaluation_bilingual.md", """
| # | 评分点 | 怎么算对 |
|---|---|---|
| 1 | 能打开 | canvas 出现 |
| 2 | 能操作 | 按键有效 |
""")
    task_dir = converter.convert(source, tmp_path / "output", "cafe")
    assert (task_dir / "builds" / "001-gpt-5.6-sol" / "checkpoints" / "cp1" / "game" / "rounds" / "cp1" / "index.html").is_file()
    report = json.loads((task_dir / "conversion-report.json").read_text())
    assert report["entry_fallbacks"] == [{
        "model": "gpt-5.6-sol", "round": 1,
        "source_entry": "index copy.html", "normalized_entry": "index.html",
    }]
    assert report["round_sets_consistent"] is True


def test_l4d_conversion_repairs_asset_paths(tmp_path):
    source = tmp_path / "求生之路"
    html = '<script src="../../three.min.js"></script><script>loader.load("../../assets/zombie.glb")</script>'
    write(source / "models" / "three.min.js", "window.THREE = {}")
    write(source / "models" / "GLTFLoader.js", "window.GLTFLoader = function(){}")
    write(source / "models" / "model-a" / "cp1" / "index.html", html)
    write(source / "rounds" / "assets" / "zombie.glb", "asset")
    write(source / "scores" / "score_model-a.md", """
## 第 1 轮（build）
| # | 评分点 | 怎么算对 | 本轮结果 | 备注 |
|---|---|---|---|---|
| 1 | 场景打开 | 2 秒内看到场景 | 对 | |
""")
    output = tmp_path / "converted"
    task_dir = converter.convert(source, output, "auto")
    game = task_dir / "builds" / "001-model-a" / "checkpoints" / "cp1" / "game"
    assert (game / "rounds" / "cp1" / "index.html").is_file()
    assert (game / "three.min.js").is_file()
    asset = game / "assets" / "zombie.glb"
    assert asset.is_file()
    assert not (game / "rounds" / "cp1" / "zombie.glb").exists()
    rounds = json.loads((task_dir / "rounds-and-scoring.json").read_text())
    point = rounds["rounds"][0]["scoring_points"][0]
    assert point["operation"] == "场景打开"
    assert point["expected_result"] == "2 秒内看到场景"
    report = json.loads((task_dir / "conversion-report.json").read_text())
    assert report["storage"]["glb_references"] == 1
    assert report["storage"]["glb_unique_entities"] == 1
    assert report["storage"]["product_allocated_bytes"] > 0


def test_repeated_asset_references_share_one_physical_entity(tmp_path):
    source = tmp_path / "求生之路"
    html = '<script>loader.load("../../assets/zombie.glb")</script>'
    write(source / "models" / "model-a" / "cp1" / "index.html", html)
    write(source / "models" / "model-a" / "cp2" / "index.html", html)
    write(source / "models" / "model-b" / "cp1" / "index.html", html)
    write(source / "models" / "model-b" / "cp2" / "index.html", html)
    write(source / "rounds" / "assets" / "zombie.glb", "asset-data")
    task_dir = converter.convert(source, tmp_path / "converted", "l4d")
    assets = list(task_dir.rglob("zombie.glb"))
    assert len(assets) == 4
    assert len({(path.stat().st_dev, path.stat().st_ino) for path in assets}) == 1
    assert all(path.stat().st_nlink >= 4 for path in assets)
    report = json.loads((task_dir / "conversion-report.json").read_text())
    assert report["storage"]["glb_references"] == 4
    assert report["storage"]["glb_unique_entities"] == 1
    assert report["storage"]["deduplicated_references"] >= 3
