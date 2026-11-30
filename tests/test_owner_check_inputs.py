import copy
import json

import pytest

from scripts.prepare_owner_check_inputs import prepare
from scripts.run_folder_trajectory import prepare as preflight
from app.services.scene_harness import HARDBENCH_V5_XHIGH_JUDGE_HARNESS
from test_rubric_specification import specification, parent_criteria


def package(tmp_path):
    root = tmp_path / "package"
    spec = specification()
    # The preflight requires the frozen specification's harness to equal the manifest's
    # decomposition_harness, which defaults to the released HardBench v5 judge. The shared
    # fixture predates that default, so it names the historical one explicitly here.
    spec["harness"] = HARDBENCH_V5_XHIGH_JUDGE_HARNESS
    spec["input"]["checkpoint"] = spec["detailed_rubrics"]["checkpoint"] = 1
    for atom in spec["detailed_rubrics"]["rubrics"][0]["atoms"]:
        for ref in atom["source_refs"]:
            ref["checkpoint"] = 1
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    write(root / "rubrics-latest-complete/CP01.json", spec)
    for model in ["first", "second"]:
        write(root / f"scoring-manifests-original/{model}/cp01.json", {
            "scoring_protocol": "rubric_cp_v1", "root": "/another/machine",
            "rounds": [{"checkpoint": 1, "entry": "cp1/index.html",
                        "prompt_file": "/another/machine/prompt.md",
                        "criteria": parent_criteria(spec)}],
        })
        entry = root / f"game-source/{model}/cp1/index.html"
        entry.parent.mkdir(parents=True)
        entry.write_text("<html>native game</html>")
    prompt = root / "game-source/first/prompts/round-01.md"
    prompt.parent.mkdir()
    prompt.write_text("# Batch authoring infrastructure\nTransport instructions\n\n# Original round request\n\n" + spec["input"]["task_prompt"])
    return root, spec


def test_rebases_paths_and_reuses_exact_shared_specs_without_changing_source(tmp_path):
    root, spec = package(tmp_path)
    before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    output = tmp_path / "inputs"
    summary = prepare(root, output)
    assert summary["models"] == ["first", "second"]
    for model in summary["models"]:
        data = preflight(output / f"{model}.json")
        assert data["rounds"][0]["rubric_specification"] == spec
        assert data["rounds"][0]["decomposition_request"] == spec["input"]
    assert before == {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(FileExistsError):
        prepare(root, output)


@pytest.mark.parametrize("corruption", ["prompt", "criterion", "entry", "duplicate_manifest"])
def test_corrupt_package_does_not_publish_partial_inputs(tmp_path, corruption):
    root, _ = package(tmp_path)
    path = root / "scoring-manifests-original/first/cp01.json"
    manifest = json.loads(path.read_text())
    if corruption == "prompt":
        (root / "game-source/first/prompts/round-01.md").write_text("Different task")
    elif corruption == "criterion":
        manifest["rounds"][0]["criteria"][0]["description"] = "Different rubric"
        path.write_text(json.dumps(manifest))
    elif corruption == "entry":
        (root / "game-source/second/cp1/index.html").unlink()
    else:
        other = copy.deepcopy(manifest)
        other["rounds"][0]["entry"] = "different.html"
        path.with_name("cp02.json").write_text(json.dumps(other))
    output = tmp_path / "inputs"
    with pytest.raises(ValueError):
        prepare(root, output)
    assert not output.exists()
