import asyncio
import hashlib
import json
from copy import deepcopy

import pytest

from app.services import folder_eval
from app.services import scene_harness
from scripts.prepare_hardbench_v5 import PROJECTION_SCHEMA, prepare_trajectory
from scripts.run_folder_trajectory import InvalidDecomposition, freeze_specification, prepare


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def package(tmp_path):
    root = tmp_path / "game"
    source = {"schema_version": "rubric-decomposition/v1", "task_key": "T001",
              "title": "Game", "rounds": []}
    bindings = {"root": "game", "isolated_checkpoints": True, "rounds": []}
    for cp, entry in [(1, "cp01/index.html"), (2, "cp02/rounds/cp2/index.html")]:
        page = root / entry
        page.parent.mkdir(parents=True)
        page.write_text("<html></html>", encoding="utf-8")
        prompt = tmp_path / f"prompt-{cp}.txt"
        prompt.write_text("Player is visible.", encoding="utf-8")
        pid = f"C{cp}#1"
        atom = {"atom_id": f"T001.cp{cp}.{pid}.a01", "parent_id": pid,
                "text": "Player is visible.", "check": "Look for the player.", "when": "After loading.",
                "do": "Open the game.", "expect": "Player is visible.", "evidence": ["image"],
                "source_quote": "Player is visible."}
        source["rounds"].append({"round": cp, "parents": [
            {"parent_id": pid, "parent_text": "Player is visible.", "weight": 2, "atoms": [atom]}
        ], "hidden_parents": []})
        bindings["rounds"].append({"checkpoint": cp, "entry": entry, "prompt_file": prompt.name})
    return write_json(tmp_path / "source.json", source), root, bindings


def test_isolated_checkpoints_apply_resource_cap_per_checkpoint(tmp_path, package, monkeypatch):
    source, root, bindings = package
    monkeypatch.setattr(folder_eval, "MAX_BYTES", len("<html></html>"))
    path = write_json(tmp_path / "bindings.json", bindings)
    output = tmp_path / "inputs"

    manifest = json.loads(prepare_trajectory(source, path, output).read_text(encoding="utf-8"))

    assert manifest["isolated_checkpoints"] is True
    assert manifest["root"] == str(root)
    assert [item["entry"] for item in manifest["rounds"]] == [
        item["entry"] for item in bindings["rounds"]]
    assert all((output / item["rubric_candidate_file"]).is_file() for item in manifest["rounds"])
    report = json.loads((output / "import-audit.json").read_text(encoding="utf-8"))
    assert report["semantic_review"] == report["evidence_capture"] == "NOT_RUN"
    assert report["formal_ranking"] is False

    del bindings["isolated_checkpoints"]
    write_json(path, bindings)
    with pytest.raises(ValueError, match="2 GiB"):
        prepare_trajectory(source, path, tmp_path / "shared-inputs")

    (root / "cp01" / "asset.js").write_text("0", encoding="utf-8")
    bindings["isolated_checkpoints"] = True
    write_json(path, bindings)
    with pytest.raises(ValueError, match="2 GiB"):
        prepare_trajectory(source, path, tmp_path / "oversized-inputs")


@pytest.mark.parametrize(("entry", "message"), [
    ("cp02/rounds/cp2/index.html", "own cp01/"),
    ("cp01/../cp02/rounds/cp2/index.html", "missing actual game entry"),
    ("cp01/missing.html", "missing actual game entry"),
])
def test_isolated_checkpoints_require_entry_inside_own_directory(tmp_path, package, entry, message):
    source, _, bindings = package
    bindings["rounds"][0]["entry"] = entry
    path = write_json(tmp_path / "bindings.json", bindings)
    output = tmp_path / "inputs"

    with pytest.raises(ValueError, match=message):
        prepare_trajectory(source, path, output)
    assert not output.exists()


def test_isolated_checkpoints_do_not_follow_symlinked_checkpoint_root(tmp_path, package):
    source, root, bindings = package
    original = root / "cp01"
    outside = original.rename(tmp_path / "outside")
    original.symlink_to(outside, target_is_directory=True)
    path = write_json(tmp_path / "bindings.json", bindings)

    with pytest.raises(ValueError, match="own cp01/"):
        prepare_trajectory(source, path, tmp_path / "inputs")


def test_shared_checkpoint_root_remains_default(tmp_path, package):
    source, root, bindings = package
    del bindings["isolated_checkpoints"]
    (root / "index.html").write_text("<html></html>", encoding="utf-8")
    for item in bindings["rounds"]:
        item["entry"] = "index.html"
    path = write_json(tmp_path / "bindings.json", bindings)

    manifest = json.loads(prepare_trajectory(source, path, tmp_path / "inputs").read_text(encoding="utf-8"))
    assert "isolated_checkpoints" not in manifest
    assert [item["entry"] for item in manifest["rounds"]] == ["index.html", "index.html"]


@pytest.mark.parametrize("defect", [None, "missing", "digest", "history", "field", "clean", "unknown"])
def test_private_projection_only_rewrites_bound_historical_fields(tmp_path, package, defect):
    source, _, bindings = package
    original = json.loads(source.read_text(encoding="utf-8"))
    atom = original["rounds"][0]["parents"][0]["atoms"][0]
    atom["do"] = "Synthetic historical entry: GPT-99 would_fail."
    if defect == "clean":
        atom["do"] = "Open the page."
    write_json(source, original)
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    replacement = {"do": "Open the page."}
    if defect == "history":
        replacement["do"] = "GPT-99 scored it."
    if defect == "field":
        replacement["expect"] = "Some other outcome."
    replacements = {atom["atom_id"]: replacement}
    if defect == "unknown":
        replacements["inactive.fixture.atom"] = {"do": "Open the page."}
    projection = write_json(tmp_path / "private.json", {
        "schema": PROJECTION_SCHEMA, "tasks": {
            "T001": {"source_sha256": "mismatch" if defect == "digest" else source_sha,
                     "replacements": replacements},
        },
    })
    if defect != "missing":
        bindings["projection_file"] = projection.name
    path = write_json(tmp_path / "bindings.json", bindings)
    output = tmp_path / "inputs"

    if defect:
        with pytest.raises(ValueError):
            prepare_trajectory(source, path, output)
        assert not output.exists()
        return
    manifest = json.loads(prepare_trajectory(source, path, output).read_text(encoding="utf-8"))
    assert "projection_file" not in manifest
    candidate = (output / manifest["rounds"][0]["rubric_candidate_file"]).read_text(encoding="utf-8")
    assert "GPT-99" not in candidate
    assert '"input_or_trigger": "Open the page."' in candidate
    audit = json.loads((output / "import-audit.json").read_text(encoding="utf-8"))
    assert audit["projection_sha256"] == hashlib.sha256(projection.read_bytes()).hexdigest()
    assert audit["rounds"][0]["atoms"][0]["rewritten_fields"] == ["do"]


@pytest.mark.parametrize(("notes", "reason"), [
    ("判负须附代码佐证", "Conditional source proof for FAIL"),
    ("proposed method: source-only, awaiting authorization", "Source-only method is explicitly proposed"),
])
def test_unresolved_evidence_policy_keeps_parent_and_atom_accountable(tmp_path, package, notes, reason):
    source, _, bindings = package
    original = json.loads(source.read_text(encoding="utf-8"))
    parent = original["rounds"][0]["parents"].pop()
    original["rounds"][0]["hidden_parents"].append(parent)
    atom = parent["atoms"][0]
    atom["notes"] = notes
    write_json(source, original)

    path = write_json(tmp_path / "bindings.json", bindings)
    output = tmp_path / "inputs"
    manifest = json.loads(prepare_trajectory(source, path, output).read_text(encoding="utf-8"))
    round_spec = manifest["rounds"][0]
    assert round_spec["criteria"] == [{
        "id": parent["parent_id"], "description": parent["parent_text"],
        "weight": parent["weight"], "rubric_track": "hidden",
    }]
    candidate = json.loads((output / round_spec["rubric_candidate_file"]).read_text(encoding="utf-8"))
    rubric = candidate["detailed_rubrics"]["rubrics"][0]
    assert rubric["atoms"] == rubric["requirements"] == []
    assert len(rubric["unresolved"]) == 1
    assert rubric["unresolved"][0]["reason"].startswith(f"{atom['atom_id']}: {reason}")
    audit = json.loads((output / "import-audit.json").read_text(encoding="utf-8"))
    assert audit["rounds"][0]["counts"] == {"UNRESOLVED_EVIDENCE_POLICY": 1}
    assert audit["rounds"][0]["atoms"][0]["atom_id"] == atom["atom_id"]


def test_candidate_freeze_requires_review_and_reuses_retained_response(tmp_path, package, monkeypatch):
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    report = tmp_path / "report.json"
    calls = []
    parent = item["criteria"][0]
    review = {"rubrics": [{"criterion_id": parent["id"], "issues": [{
        "kind": "OMITTED_REQUIREMENT", "atom_ids": [], "source_quote": parent["description"],
        "explanation": "Synthetic advisory finding.", "counterexample": "Synthetic counterexample.",
    }]}]}

    async def offline_review(work, prompt, name, harness, timeout, *, data_only):
        assert name == "review" and data_only is True
        assert (work / "request.json").is_file()
        calls.append(work)
        return {"rubrics": []} if len(calls) == 1 else deepcopy(review)

    monkeypatch.setattr(scene_harness, "invoke_json", offline_review)
    # A malformed response is asked for again inside the same freeze instead of failing it.
    artifact = asyncio.run(freeze_specification(item, prepared, report))
    assert len(calls) == 2 and calls[0] == calls[1]
    retries = json.loads((calls[0] / "review-retries.json").read_text())
    assert "must cover every requested rubric" in retries["invalid_responses"][0]["error"]
    assert artifact["assurance_mode"] == "advisory_audit"
    assert artifact["semantic_audit"] == review
    assert asyncio.run(freeze_specification(item, prepared, report)) == artifact
    assert len(calls) == 2

    changed_candidate = deepcopy(item["rubric_candidate"])
    changed_candidate["source"]["sha256"] = "1" * 64
    saved_candidate = item["rubric_candidate"]
    item["rubric_candidate"] = changed_candidate
    with pytest.raises(ValueError, match="differs from the imported candidate"):
        asyncio.run(freeze_specification(item, prepared, report))
    item["rubric_candidate"] = saved_candidate
    write_json(calls[-1] / "response.json", {"rubrics": []})
    with pytest.raises(ValueError, match="differs from the retained review"):
        asyncio.run(freeze_specification(item, prepared, report))
    assert len(calls) == 2


def test_candidate_freeze_fails_only_after_repeated_malformed_reviews(tmp_path, package, monkeypatch):
    from scripts.prepare_hardbench_v5 import SPEC_REVIEW_ATTEMPTS
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    calls = []

    async def malformed(work, prompt, name, harness, timeout, *, data_only):
        calls.append(prompt)
        return {"rubrics": []}

    monkeypatch.setattr(scene_harness, "invoke_json", malformed)
    with pytest.raises(InvalidDecomposition, match="must cover every requested rubric"):
        asyncio.run(freeze_specification(item, prepared, tmp_path / "report.json"))
    assert len(calls) == SPEC_REVIEW_ATTEMPTS
    assert "failed host validation" in calls[-1] and "failed host validation" not in calls[0]
    assert "rubric_specification" not in item


def test_candidate_freeze_stops_at_once_on_exhausted_credit(tmp_path, package, monkeypatch):
    from app.services.scoring import JudgeUnmeasurable
    source, _, bindings = package
    path = write_json(tmp_path / "bindings.json", bindings)
    prepared = prepare(prepare_trajectory(source, path, tmp_path / "inputs"))
    item = prepared["rounds"][0]
    calls = []

    async def exhausted(work, prompt, name, harness, timeout, *, data_only):
        calls.append(prompt)
        raise JudgeUnmeasurable("quota", "insufficient balance")

    monkeypatch.setattr(scene_harness, "invoke_json", exhausted)
    with pytest.raises(InvalidDecomposition, match="quota"):
        asyncio.run(freeze_specification(item, prepared, tmp_path / "report.json"))
    assert len(calls) == 1
