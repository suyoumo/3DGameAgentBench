import asyncio
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import scene_harness
from app.services.executor import build_harness_invocation
from app.services.local_judge_record import verify_local_record
from app.services.scene_adaptive import _model_settings
from app.services.scoring import JudgeUnmeasurable
from app.services.start_mapping import binding_file
from scripts import run_folder_trajectory as runner
from test_folder_trajectory_runner import artifact_for, checkpoint_manifest
from test_hardbench_v5_adapter import package


@pytest.mark.parametrize("base", ["codex+gpt-6.1-sol", "codex+gpt-6.1-terra", "codex+gpt-6.2-sol"])
@pytest.mark.parametrize("effort", ["medium", "xhigh"])
def test_folder_judge_selector_reaches_codex_and_receipt(tmp_path, monkeypatch, effort, base):
    harness = base + scene_harness.CODEX_XHIGH_SUFFIX if effort == "xhigh" else base
    manifest_path = checkpoint_manifest(tmp_path)
    manifest = json.loads(manifest_path.read_text())
    manifest_path.write_text(json.dumps({**manifest, "judge_harness": harness}))
    data = runner.prepare(manifest_path)
    item = data["rounds"][0]
    item["rubric_specification"] = artifact_for(item["decomposition_request"])
    payload = runner.submission_payload(SimpleNamespace(id="test"), data, item)
    request = runner.FolderEvalRequest.model_validate(payload)
    assert request.judge_harness == harness
    assert request.progress_harness == data["decomposition_harness"] == runner.DEFAULT_RUBRIC_HARNESS

    monkeypatch.delenv("ARENA_JUDGE_TRANSPORT", raising=False)
    monkeypatch.setattr(scene_harness.shutil, "which", lambda _: "codex")
    (tmp_path / "source").mkdir()
    (tmp_path / "source" / "index.html").write_text("<html>Game</html>")
    (tmp_path / "request.json").write_text(json.dumps({"entry": "index.html"}))

    async def communicate(prompt):
        (tmp_path / "judgment.json").write_text('{"ok":true}')

    tree = SimpleNamespace(pid=1234, terminate_tree=AsyncMock(return_value={}),
                           process=SimpleNamespace(pid=1234, returncode=0, communicate=communicate))
    launch = AsyncMock(return_value=tree)
    monkeypatch.setattr(scene_harness, "start_model_process", launch)
    assert asyncio.run(scene_harness.invoke_json(
        tmp_path, "Return JSON", "judgment", request.judge_harness, 5)) == {"ok": True}
    argv = launch.await_args.args
    assert argv[argv.index("-m") + 1] == base.removeprefix("codex+")
    assert "--ignore-user-config" in argv
    assert argv[argv.index("-c") + 1] == f'model_reasoning_effort="{effort}"'
    process = json.loads((tmp_path / "judgment-process.json").read_text())
    assert verify_local_record(tmp_path / "invocations" / process["invocation_id"]) == process
    assert process["reasoning_effort"] == effort
    assert process["configured_parameters"] == {"reasoning_effort": effort}


def test_resume_fingerprints_keep_xhigh_distinct_from_medium(tmp_path):
    path = checkpoint_manifest(tmp_path)
    manifest = json.loads(path.read_text())
    path.write_text(json.dumps({**manifest, "judge_harness": "codex+gpt-6.1-terra"}))
    medium = runner.prepare(path)
    harness = scene_harness.HARDBENCH_V5_XHIGH_JUDGE_HARNESS
    path.write_text(json.dumps({**manifest, "judge_harness": harness}))
    xhigh = runner.prepare(path)
    assert xhigh["judge_harness"] == "codex+gpt-6.1-terra@xhigh"
    assert runner.check_resume(json.loads(json.dumps(xhigh)), runner.prepare(path)) is None
    assert xhigh["input_hashes"] != medium["input_hashes"]
    with pytest.raises(ValueError, match="input_hashes"):
        runner.check_resume(medium, xhigh)
    with pytest.raises(ValueError, match="judge_harness"):
        runner.check_resume({**medium, "input_hashes": xhigh["input_hashes"]}, xhigh,
                            accept_evaluation_code_change=True)


@pytest.mark.parametrize("key", ["progress_harness", "decomposition_harness"])
def test_xhigh_selector_is_validated_and_fingerprinted_for_each_role(tmp_path, key):
    path = checkpoint_manifest(tmp_path)
    manifest = json.loads(path.read_text())
    path.write_text(json.dumps({**manifest, key: "codex+gpt-6.1-terra"}))
    base = runner.prepare(path)
    harness = scene_harness.HARDBENCH_V5_XHIGH_JUDGE_HARNESS
    path.write_text(json.dumps({**manifest, key: harness}))
    opt_in = runner.prepare(path)
    assert opt_in[key] == harness
    assert runner.check_resume(json.loads(json.dumps(opt_in)), runner.prepare(path)) is None
    with pytest.raises(ValueError, match=key):
        runner.check_resume({**opt_in, key: base[key]}, opt_in, accept_evaluation_code_change=True)
    path.write_text(json.dumps({**manifest, key: "qwencli+qwen3.7-plus@xhigh"}))
    with pytest.raises(ValueError, match=key):
        runner.prepare(path)


def test_progress_xhigh_changes_adaptive_receipt_and_start_mapping_identity(tmp_path):
    harness = scene_harness.HARDBENCH_V5_XHIGH_JUDGE_HARNESS
    base = harness.removesuffix(scene_harness.CODEX_XHIGH_SUFFIX)
    for selector, effort in ((harness, "xhigh"), (base, "medium")):
        assert _model_settings(selector)["configured_parameters"] == {"reasoning_effort": effort}
    plugin = {"plugin_id": "plugin"}
    items = [{"id": "case"}]
    original = binding_file(tmp_path, plugin, items, harness_id=base, prompt_sha256="prompt")
    assert original == binding_file(tmp_path, plugin, items)
    assert original != binding_file(tmp_path, plugin, items, harness_id=harness, prompt_sha256="prompt")


@pytest.mark.parametrize("harness", ["codex+gpt-6.1-sol@xhigh", "codex+gpt-6.1-terra@xhigh"])
def test_v5_semantic_review_uses_xhigh_data_only_transport(tmp_path, monkeypatch, package, harness):
    from scripts.prepare_hardbench_v5 import prepare_trajectory

    source, _, bindings = package
    keys = ("judge_harness", "progress_harness", "decomposition_harness")
    bindings_path = tmp_path / "bindings.json"
    bindings_path.write_text(json.dumps({**bindings, **dict.fromkeys(keys, harness)}))
    manifest = prepare_trajectory(source, bindings_path, tmp_path / "inputs")
    data = runner.prepare(manifest)
    assert all(data[key] == harness for key in keys)
    item = data["rounds"][0]
    monkeypatch.setattr(scene_harness.shutil, "which", lambda _: "codex")

    async def launch(*argv, cwd, **kwargs):
        assert argv[argv.index("-m") + 1] == harness.removeprefix("codex+").removesuffix("@xhigh")
        assert argv[argv.index("-c") + 1] == 'model_reasoning_effort="xhigh"'
        assert not (Path(cwd) / "source").exists()

        async def communicate(prompt):
            assert b"original_request" in prompt and b"candidate" in prompt
            output = Path(argv[argv.index("--output-last-message") + 1])
            output.write_text(json.dumps({"rubrics": [
                {"criterion_id": row["id"], "issues": []}
                for row in item["decomposition_request"]["rubrics"]
            ]}))

        return SimpleNamespace(pid=1234, terminate_tree=AsyncMock(return_value={}),
                               process=SimpleNamespace(pid=1234, returncode=0, communicate=communicate))

    monkeypatch.setattr(scene_harness, "start_model_process", launch)
    report = tmp_path / "report.json"
    artifact = asyncio.run(runner.freeze_specification(item, data, report))
    assert artifact["harness"] == harness
    saved = Path(item["rubric_specification_path"]).parent
    process = json.loads((saved / "review-process.json").read_text())
    assert process["reasoning_effort"] == "xhigh"
    assert runner.check_resume(json.loads(report.read_text()), runner.prepare(manifest)) is None


def test_terra_is_a_scene_only_selector_not_a_generation_preset(tmp_path):
    from app.config import HARNESS_PRESETS

    for harness in ("codex+gpt-6.1-terra", "codex+gpt-6.1-terra@xhigh"):
        assert scene_harness.scene_codex_model(harness, allow_xhigh=True) == "gpt-6.1-terra"
    assert scene_harness.scene_codex_model("codex+gpt-6.1-terra@xhigh") is None
    assert scene_harness.scene_codex_model("deepseek-api+gpt-6.1-terra", allow_xhigh=True) is None
    assert scene_harness.scene_codex_reasoning_effort("codex+gpt-6.1-terra@xhigh") == "xhigh"
    assert _model_settings("codex+gpt-6.1-terra@xhigh")["configured_parameters"] == {"reasoning_effort": "xhigh"}
    assert "codex+gpt-6.1-terra" not in HARNESS_PRESETS
    with pytest.raises(ValueError, match="Unknown harness"):
        build_harness_invocation("codex+gpt-6.1-terra", "Generate game", tmp_path / "game")


def test_xhigh_does_not_fall_back_to_external_judge(tmp_path, monkeypatch):
    monkeypatch.setenv("ARENA_JUDGE_TRANSPORT", "zcode-agent")
    with pytest.raises(JudgeUnmeasurable, match="requires the Codex CLI"):
        asyncio.run(scene_harness.invoke_json(
            tmp_path, "Return JSON", "judgment", "codex+gpt-6-astra@xhigh", 5))


def test_archive_codex_inherits_isolated_home_not_scene_selector(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    home.mkdir()
    config = home / "config.toml"
    config.write_text('model_reasoning_effort = "xhigh"\n')
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(shutil, "which", lambda *args, **kw: "/bin/codex")
    harness = "codex+gpt-6-astra"
    invocation = build_harness_invocation(harness, "Generate game", tmp_path / "game")
    assert invocation.env["CODEX_HOME"] == str(home)
    assert "--ignore-user-config" not in invocation.args
    assert not any("model_reasoning_effort" in arg for arg in invocation.args)
    assert config.read_text() == 'model_reasoning_effort = "xhigh"\n'
    with pytest.raises(ValueError, match="Unknown harness"):
        build_harness_invocation(harness + "@xhigh", "Generate game", tmp_path / "game")
