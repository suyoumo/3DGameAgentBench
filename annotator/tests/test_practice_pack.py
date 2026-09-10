import json
from pathlib import Path


PRACTICE_ROOT = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "annotation_packs"
    / "practice-trial"
)
TASK_ROOT = PRACTICE_ROOT / "practice-trial"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_exactly_one_builtin_practice_pack_is_shipped():
    packs_root = PRACTICE_ROOT.parent
    builtins = [
        path
        for path in packs_root.iterdir()
        if path.is_dir()
        and (path / ".annotation-pack.json").is_file()
        and read_json(path / ".annotation-pack.json").get("builtin") is True
    ]
    assert builtins == [PRACTICE_ROOT]
    marker = read_json(PRACTICE_ROOT / ".annotation-pack.json")
    assert marker["id"] == "practice-trial"
    assert marker["original_filename"] == "内置试标练习题"


def test_practice_pack_has_two_models_two_rounds_and_24_coordinates():
    package = read_json(TASK_ROOT / "package.json")
    task = read_json(TASK_ROOT / "task.json")
    rounds = read_json(TASK_ROOT / "rounds-and-scoring.json")["rounds"]

    assert task == {"id": "practice-trial", "title": "试标练习题（Tideglass 前两轮）"}
    assert len(package["builds"]) == 2
    assert [(item["position"], len(item["scoring_points"])) for item in rounds] == [(0, 6), (1, 6)]
    assert sum(len(item["scoring_points"]) for item in rounds) * len(package["builds"]) == 24

    for build in package["builds"]:
        assert build["rounds"] == 2
        assert build["checkpoints"] == 2
        checkpoint_root = TASK_ROOT / build["path"] / "checkpoints"
        assert sorted(path.name for path in checkpoint_root.iterdir()) == ["cp1", "cp2"]
        for number in (1, 2):
            checkpoint = read_json(checkpoint_root / f"cp{number}" / "checkpoint.json")
            assert checkpoint == {
                "entry_path": f"rounds/cp{number}/index.html",
                "round_position": number,
            }
            html = checkpoint_root / f"cp{number}" / "game" / checkpoint["entry_path"]
            assert html.is_file()
            assert html.stat().st_size > 500_000
            assert "WebGLRenderer" in html.read_text(encoding="utf-8", errors="ignore")
