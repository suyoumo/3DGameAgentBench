import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import hardbench_results as hb, run_folder_trajectory as runner
from test_hardbench_v5_adapter import package as source_fixture


@pytest.fixture
def example(tmp_path, source_fixture):
    json_path, _, _ = source_fixture
    doc = hb.read(json_path)
    group = tmp_path / "group"
    group.mkdir()
    assignments = tmp_path / "assignments"
    doc["group"] = "1组"
    for row in doc["rounds"]:
        for fld, directory in (("prompt_path", "prompts"), ("rubric_path", "评分点")):
            rel = f"题目源文件/T001_example/{directory}/round-{row['round']:02d}.md"
            path = assignments / "1组" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Player is visible." if fld == "prompt_path" else "OLD-SCORE-PRIVATE")
            row[fld] = rel if row["round"] == 1 else f"分工包/1组/{rel}"
    (group / "T001.json").write_text(json.dumps(doc))
    result = tmp_path / "new-model"
    for cp in (1, 2):
        game = result / f"checkpoints/cp{cp}/game"
        game.mkdir(parents=True)
        (game / "index.html").write_text(f"checkpoint {cp}")
    meta = {"game_name": "T001_example", "run_id": "r", "adapter_id": "a",
            "status": "completed", "completed_rounds": [1, 2], "total_rounds": 2,
            "harness_run": {"model": "new-model", "acp_thought_level": "low"}}
    (result / "run.json").write_text(json.dumps(meta))
    return hb.build(group, assignments, tmp_path / "pack"), result, tmp_path / "work"


def test_result_only_binding_and_native_request(example):
    pack, result, workspace = example
    work, report_id = hb.bind(pack, result, None, workspace)
    data = runner.prepare(work / "inputs/trajectory.json")
    item = data["rounds"][0]
    # The submission builder accepts only a frozen specification in production.
    payload = runner.submission_payload(SimpleNamespace(id=report_id), data, {**item, "rubric_specification": {}})
    assert Path(payload["root"]) == work / "game/cp01"
    assert payload["entries"] == ["index.html"]
    assert {p.name for p in Path(payload["root"]).iterdir()} == {"index.html"}
    assert "OLD-SCORE-PRIVATE" not in json.dumps(data)
    assert data["progress_harness"] == data["decomposition_harness"] == data["judge_harness"] == hb.HARDBENCH_V5_XHIGH_JUDGE_HARNESS
    identity = hb.read(work / "result-binding.json")["identity"]
    assert identity["evaluator_sha256"] == data["evaluator_sha256"] == payload["evaluator_sha256"]
    assert identity["run"]["thought_level"] == "low"
    assert identity["run"]["model"] == "new-model"
    assert hb.bind(pack, result, None, workspace) == (work, report_id)
    (work / "game/cp01/extra.js").write_text("changed")
    with pytest.raises(ValueError, match="snapshot changed"):
        hb.bind(pack, result, None, workspace)


def test_launcher_rejects_checkout_without_identity(example, tmp_path):
    pack, result, work = example
    old_checkout = tmp_path / "old-checkout"
    (old_checkout / "scripts").mkdir(parents=True)
    (old_checkout / "scripts/hardbench_results.py").write_text('raise AssertionError("unsupported entry ran")')
    completed = subprocess.run([pack / "evaluate", result, "--output-dir", work, "--preflight-only"],
                               cwd=hb.REPO, env={**os.environ, "PYTHONPATH": "", "BENCH_REPO": str(old_checkout),
                                    "BENCH_PYTHON": sys.executable}, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 2 and "evaluator identity unavailable" in completed.stderr
    assert not work.exists()


def test_refresh_launcher_selects_checkout_without_build_time_pin(example, tmp_path):
    pack, result, work = example
    pack = pack.rename(tmp_path / "private pack")
    result = result.rename(tmp_path / "new result")
    launcher = pack / "evaluate"
    inputs = {p: p.read_bytes() for p in pack.rglob("*") if p.is_file() and p != launcher}
    launcher.unlink()
    launcher.symlink_to(pack / "package.json")
    hb.write_launcher(pack)
    assert not launcher.is_symlink()
    assert {p: p.read_bytes() for p in pack.rglob("*") if p.is_file() and p != launcher} == inputs

    checkout = tmp_path / "selected checkout"
    (checkout / "scripts").mkdir(parents=True)
    (checkout / "app/services").mkdir(parents=True)
    (checkout / "app/__init__.py").touch()
    digest = "1" * 64
    assert digest != hb.LOADED_EVALUATOR_SHA256
    (checkout / "app/services/trajectory_evaluator.py").write_text(
        f"LOADED_EVALUATOR_SHA256 = {digest!r}\n"
        "def require_loaded_evaluator(expected):\n"
        "    assert expected == LOADED_EVALUATOR_SHA256\n")
    (checkout / "scripts/hardbench_results.py").write_text(
        "import json, sys\n"
        "from app.services.trajectory_evaluator import LOADED_EVALUATOR_SHA256\n"
        "print(json.dumps([LOADED_EVALUATOR_SHA256, sys.argv[1:]]))\n")
    args = [result.name, "--output-dir", work.name, "--preflight-only"]
    completed = subprocess.run(
        [launcher, *args], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(hb.REPO), "BENCH_REPO": checkout.name, "BENCH_PYTHON": sys.executable},
        capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(completed.stdout) == [digest, ["run", "--package", str(pack.resolve()), *args]]


def test_frozen_launcher_cli_still_rejects_wrong_evaluator(example, monkeypatch, capsys):
    pack, result, work = example
    monkeypatch.setattr(sys, "argv", ["hardbench_results.py", "--expected-evaluator", "0" * 64,
                                     "run", str(result), "--package", str(pack), "--output-dir", str(work),
                                     "--preflight-only"])
    with pytest.raises(SystemExit, match="2"):
        hb.main()
    assert "Evaluator code mismatch" in capsys.readouterr().err
    assert not work.exists()


def test_judge_harness_selector_is_bound_into_run_identity(example, monkeypatch):
    pack, result, workspace = example
    terra, sol = "codex+gpt-6.1-terra@xhigh", "codex+gpt-6.2-sol@xhigh"
    keys = ("judge_harness", "decomposition_harness", "progress_harness")
    default = hb.bind(pack, result, None, workspace)
    assert hb.bind(pack, result, None, workspace, judge_harness=terra) == default
    selected = hb.bind(pack, result, None, workspace, judge_harness=sol)
    assert selected[0] != default[0] and selected[1] != default[1]
    for (work, run_id), harness in ((default, terra), (selected, sol)):
        identity = hb.read(work / "result-binding.json")["identity"]
        assert set(identity) == {"task", "result", "run", "package_hash", "source_hashes", "harnesses",
                                 "evaluator_sha256", "evaluation_policy"}
        assert identity["harnesses"] == dict.fromkeys(keys, harness)
        assert run_id == f"hb5-T001-{hb.object_sha256(identity)[:20]}"
        bindings = hb.read(work / "bindings.json")
        data = runner.prepare(work / "inputs/trajectory.json")
        assert all(bindings[key] == data[key] == harness for key in keys)
        assert data["evaluation_policy"] == bindings["evaluation_policy"] == identity["evaluation_policy"]
    for key in keys:
        with pytest.raises(ValueError, match=key):
            runner.check_resume({**data, key: terra}, data)
    # The evaluation method is part of the identity: a report cannot resume under another policy.
    with pytest.raises(ValueError, match="evaluation_policy"):
        runner.check_resume({**data, "evaluation_policy": hb.evaluation_policy.resolve("T001", requested="legacy-v5")}, data)
    calls = []
    monkeypatch.setattr(hb.subprocess, "run", lambda command, **_: calls.append(command) or SimpleNamespace(returncode=1))
    (default[0] / f"{default[1]}.json").write_text("{}")
    args = ["evaluate", "run", "--package", str(pack), str(result), "--output-dir", str(workspace)]
    for extra in ([], ["--judge-harness", terra], ["--judge-harness", sol]):
        monkeypatch.setattr(hb.sys, "argv", args + extra)
        assert hb.main() == 1
    assert [(c[c.index("--id") + 1], "--resume" in c) for c in calls] == [
        (default[1], True), (default[1], True), (selected[1], False)]
    for invalid in ("codex+gpt-6.1-terra", "deepseek-api+gpt-6.1-terra", "qwencli+qwen3.7-plus@xhigh"):
        monkeypatch.setattr(hb.sys, "argv", args + ["--judge-harness", invalid])
        with pytest.raises(SystemExit, match="2"):
            hb.main()
    assert len(calls) == 3
    assert sorted(p.name for p in (workspace / "T001").iterdir()) == sorted([default[1], selected[1]])
    (selected[0] / "bindings.json").write_text(json.dumps({**bindings, "judge_harness": terra}))
    with pytest.raises(ValueError, match="Prepared input changed"):
        hb.bind(pack, result, None, workspace, judge_harness=sol)


def test_final_round_only_scope_is_bound_into_run_identity(example, monkeypatch):
    pack, result, workspace = example
    full = hb.bind(pack, result, None, workspace)
    final = hb.bind(pack, result, None, workspace, final_round_only=True)
    assert final[0] != full[0] and final[1] != full[1]
    identity = hb.read(final[0] / "result-binding.json")["identity"]
    assert identity["evaluation_scope"] == "final_checkpoint"
    assert final[1] == f"hb5-T001-{hb.object_sha256(identity)[:20]}"
    for name in ("result-binding.json", "bindings.json", "inputs/trajectory.json"):
        assert "evaluation_scope" not in json.dumps(hb.read(full[0] / name))
    assert hb.read(final[0] / "bindings.json")["evaluation_scope"] == "final_checkpoint"
    full_data = runner.prepare(full[0] / "inputs/trajectory.json")
    data = runner.prepare(final[0] / "inputs/trajectory.json")
    assert [r["checkpoint"] for r in full_data["rounds"]] == [1, 2]
    assert data["evaluation_scope"] == "final_checkpoint" and [r["checkpoint"] for r in data["rounds"]] == [2]

    calls = []
    monkeypatch.setattr(hb.subprocess, "run", lambda command, **_: calls.append(command) or SimpleNamespace(returncode=1))
    (full[0] / f"{full[1]}.json").write_text("{}")
    args = ["evaluate", "run", "--package", str(pack), str(result), "--output-dir", str(workspace)]
    for extra in ([], ["--final-round-only"]):
        monkeypatch.setattr(hb.sys, "argv", args + extra)
        assert hb.main() == 1
    # The final-only run never resumes the full report under another scope.
    assert [(c[c.index("--id") + 1], "--resume" in c) for c in calls] == [(full[1], True), (final[1], False)]


def test_cp_completeness_and_identity(example):
    pack, result, workspace = example
    with pytest.raises(ValueError, match="conflicting task"):
        hb.bind(pack, result, "T999", workspace)
    (result / "checkpoints/cp2").rename(result / "checkpoints/final")
    with pytest.raises(ValueError, match="Expected checkpoints"):
        hb.bind(pack, result, None, workspace)


def test_new_model_or_changed_game_preserves_other_runs_under_the_same_task(example):
    pack, result, workspace = example
    first, _ = hb.bind(pack, result, None, workspace)
    receipt = result / "run.json"
    meta = hb.read(receipt)
    meta["harness_run"]["model"] = "second-model"
    receipt.write_text(json.dumps(meta))
    second, _ = hb.bind(pack, result, None, workspace)
    (result / "checkpoints/cp1/game/index.html").write_text("updated game")
    third, _ = hb.bind(pack, result, None, workspace)
    assert len({first, second, third}) == 3
    assert {p.parent for p in (first, second, third)} == {workspace / "T001"}
    assert (first / "game/cp01/index.html").read_text() == (second / "game/cp01/index.html").read_text() == "checkpoint 1"
    assert (third / "game/cp01/index.html").read_text() == "updated game"


def test_immutable_rubric_source(example):
    pack, result, workspace = example
    (pack / "T001/T001.json").write_text("{}")
    with pytest.raises(ValueError, match="package input hash mismatch"):
        hb.bind(pack, result, None, workspace)


def test_legacy_root_preserves_asset_urls_not_scores_or_identity(example):
    pack, _, workspace = example
    root = workspace.parent / "T001"
    (root / "assets").mkdir(parents=True)
    (root / "assets/game.js").write_text("0")
    for i in (1, 2):
        cp = root / f"rounds/cp{i}"
        cp.mkdir(parents=True)
        (cp / "index.html").write_text('<script src="../../assets/game.js"></script>')
        (cp / "evaluation.md").write_text("OLD-SCORE-PRIVATE")
    (root / "past-scores.json").write_text("{}")
    work, _ = hb.bind(pack, root, None, workspace)
    payload = hb.read(work / "result-binding.json")["identity"]
    assert payload["run"] == {"kind": "unattributed_snapshot"}
    directory = work / "game/cp01"
    assert {str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file()} == {
        "assets/game.js", "rounds/cp1/index.html"}


@pytest.mark.parametrize("selector", [None, "--output-dir", "--work-root"])
def test_per_task_output_preflight_and_resume(example, monkeypatch, selector):
    from app.config import settings

    pack, result, workspace = example
    default = Path.home() / "Desktop" / "3DGameAgentBench_DataSet" / "正式提交"
    assert hb.DEFAULT_OUTPUT_DIR == default
    monkeypatch.setattr(hb, "DEFAULT_OUTPUT_DIR", workspace if selector is None else workspace / "unused")
    work, report_id = hb.bind(pack, result, None, workspace)
    assert work == workspace / "T001" / report_id
    report = work / (report_id + ".json")
    server_data = workspace.parent / "unused-server-data"
    monkeypatch.setattr(settings, "data_dir", server_data)
    monkeypatch.chdir(pack)
    args = ["evaluate", "run", "--package", str(pack), str(result)]
    if selector is not None:
        args += [selector, str(workspace)]
    calls = []

    async def fake_execute(args, data, path):
        assert path == report
        data.update(source_unchanged=True, summary={"complete": args.resume})
        runner.save(path, data)

    def invoke(command, *, cwd, check):
        calls.append(command)
        assert cwd == hb.REPO
        with monkeypatch.context() as cli:
            cli.setattr(hb.sys, "argv", command[1:])
            runner.main()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runner, "execute", fake_execute)
    monkeypatch.setattr(hb.subprocess, "run", invoke)
    monkeypatch.setattr(hb.sys, "argv", args + ["--preflight-only"])
    assert hb.main() == 0
    assert not report.exists()
    monkeypatch.setattr(hb.sys, "argv", args)
    assert hb.main() == 3
    assert hb.main() == 0
    assert "--resume" not in calls[1] and "--resume" in calls[2]
    assert hb.read(report)["summary"]["complete"] is True
    assert not server_data.exists()


def test_archive_requires_actual_checkpoint_and_prompt_receipts(example, tmp_path):
    from app.services.archive_package_v3 import publish_checkpoint

    pack, _, workspace = example
    root = tmp_path / "builds/new"
    rows, prompts = [], []
    task = hb.read(pack / "T001/T001.json")
    for r in task["rounds"]:
        cp = r["round"]
        source = tmp_path / f"game-{cp}"
        source.mkdir()
        (source / "start.html").write_text(f"round {cp}")
        verified = publish_checkpoint(source, root / f"checkpoints/cp{cp:02d}", "game", entry_path="start.html")
        prompts.append({"round": cp, "sha256": hb.sha(pack / "T001" / r["prompt_path"])})
        rows.append({"round": cp, "status": "complete", "checkpoint": {"manifest_sha256": verified["manifest_sha256"]}})
    receipt = {"status": "complete", "harness": "new", "build_id": "b", "rounds": rows}
    (root / "task.json").write_text(json.dumps({"task": "T001", "prompts": prompts}))
    (root / "build.json").write_text(json.dumps(receipt))
    work, _ = hb.bind(pack, root, None, workspace)
    assert sorted((work / "game/cp01").iterdir()) == [work / "game/cp01/start.html"]
    assert hb.read(work / "inputs/trajectory.json")["rounds"][0]["entry"] == "cp01/start.html"
    receipt["rounds"][0]["checkpoint"]["manifest_sha256"] = "f" * 64
    (root / "build.json").write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="accepted archive receipt"):
        hb.bind(pack, root, None, workspace)
    prompts[0]["sha256"] = "1" * 64
    (root / "task.json").write_text(json.dumps({"task": "T001", "prompts": prompts}))
    with pytest.raises(ValueError, match="different prompt bytes"):
        hb.bind(pack, root, None, workspace)
