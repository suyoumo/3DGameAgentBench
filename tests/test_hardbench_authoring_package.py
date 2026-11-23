"""Offline coverage for official package roots and explicit builds in place."""
import asyncio
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from arena_authoring.services import authoring_checkpoints, authoring_execution, authoring_packages
from arena_authoring.services.attempt_logs import iter_log_lines
from scripts import hardbench_results as hb
from test_hardbench_results import example, source_fixture  # noqa: F401


@pytest.fixture
def exported(example, tmp_path, monkeypatch):
    pack, _, work = example
    monkeypatch.setattr(authoring_packages.settings, "sandbox_dir", str(tmp_path))
    prompts = ["Player is visible.", "Player is visible."]
    draft_id = str(uuid4())
    draft = NS(id=draft_id, title="T001_example", revision=1, validation_status="ready",
               created_at=None, updated_at=None, rounds=[], lane_sets=[])
    lane = NS(id="lane-1", ordinal=1, label="Selected", adapter_id="codex-test", adapter_version="1",
              adapter_snapshot_json={"id": "codex-test", "selected_model_id": "model-a",
                                     "acp_model_id": "model-a", "acp_thought_level": "xhigh"},
              generation_parameters_json={}, environment_policy_id="fixture", attempts=[], checkpoints=[],
              manual_review_cells=[], execution=NS(status="succeeded", next_round_position=3,
                                                   blocking_reason_code=None, state_generation=4))
    snapshot = {"id": draft_id, "title": draft.title, "revision": 1, "round_count": 2,
                "rounds": [{"id": f"r{i}", "prompt": prompt} for i, prompt in enumerate(prompts, 1)]}
    lane_set = NS(id=str(uuid4()), lanes=[lane], created_at=None, draft_revision=1,
                  initialization_state="ready", frozen_snapshot_json=snapshot)
    draft.lane_sets.append(lane_set)
    workspace, checkpoints = authoring_execution._lane_paths(lane_set.id, lane.ordinal)
    workspace.mkdir(parents=True)
    (workspace / ".env").write_text("fixture exclusion")
    predecessor = None
    for cp in (1, 2):
        game = workspace / f"rounds/cp{cp}"
        game.mkdir(parents=True, exist_ok=True)
        (game / "index.html").write_text(f"<html>real game {cp}</html>")
        attempt = NS(id=str(uuid4()), round_position=cp, attempt_ordinal=1, status="succeeded",
                     predecessor_checkpoint_id=predecessor,
                     prompt_sha256=sha256(f"execution wrapper {cp}\n{prompts[cp - 1]}".encode()).hexdigest(),
                     adapter_id=lane.adapter_id, adapter_version=lane.adapter_version,
                     generation_parameters_json={}, environment_policy_id=lane.environment_policy_id,
                     log_tail_json=[], log_line_count=0, log_byte_count=0, log_truncated=False,
                     exit_code=0, terminal_reason=None, created_at=None, started_at=None, finished_at=None, events=[])
        lane.attempts.append(attempt)
        published = authoring_checkpoints.publish_checkpoint(workspace, checkpoints, attempt, lane.id)
        lane.checkpoints.append(NS(id=published.id, attempt_id=attempt.id, lane_id=lane.id,
                                   predecessor_checkpoint_id=predecessor, round_position=cp,
                                   prompt_sha256=attempt.prompt_sha256, manifest_sha256=published.manifest_sha256,
                                   artifact_sha256=published.artifact_sha256, entry_path=published.entry_path,
                                   file_count=published.file_count, publish_state="ready", published_at=None))
        predecessor = published.id

    async def load(*_):
        return draft

    monkeypatch.setattr(authoring_packages, "_load_task", load)
    return pack, work, draft


def export():
    return Path(asyncio.run(authoring_packages.export_task_package(None, "fixture"))["folder_path"])


def _convert_to_v1(root):
    for conversation_path in root.glob("builds/*/conversations/round-*/attempt-*.json"):
        build = conversation_path.parents[2]
        conversation = json.loads(conversation_path.read_bytes())
        log_path = build / conversation["history"].pop("log_path")
        with log_path.open(encoding="utf-8") as log:
            lines = list(iter_log_lines(log))
        log_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        conversation["events"] = [json.loads(line) for line in lines]
        conversation["invalid_lines"] = []
        conversation_path.write_text(json.dumps(conversation), encoding="utf-8")
    for name in ("package.json", authoring_packages.MARKER_NAME, authoring_packages.MANIFEST_NAME):
        path = root / name
        data = json.loads(path.read_bytes())
        data["version"] = 1
        for item in data.get("files", []):
            content = (root / item["path"]).read_bytes()
            item.update(size=len(content), sha256=sha256(content).hexdigest())
        path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("explicit_build", [False, True])
def test_official_export_binds_frozen_prompt_and_real_game(exported, explicit_build):
    pack, workspace, _ = exported
    root = export()
    build, = (root / "builds").iterdir()
    supplied = build if explicit_build else root
    receipt = hb.model_binding(supplied)
    assert receipt["kind"] == "authoring_package_build"
    assert receipt["model"] == "model-a" and receipt["thought_level"] == "xhigh"
    assert receipt["execution_prompt_hashes"] != [sha256(b"Player is visible.").hexdigest()] * 2
    assert [entry for _, entry, _ in hb.game_files(supplied, 2)] == [
        "cp01/rounds/cp1/index.html", "cp02/rounds/cp2/index.html"]
    work, run_id = hb.bind(pack, supplied, None, workspace)
    assert (work / "game/cp02/rounds/cp2/index.html").read_text() == "<html>real game 2</html>"
    assert not (work / "game/cp02/index.html").exists()
    assert not (work / "game/cp02/.env").exists()
    assert hb.read(work / "result-binding.json")["identity"]["result"] == str(build.resolve())
    assert hb.bind(pack, build if supplied == root else root, None, workspace) == (work, run_id)


@pytest.mark.parametrize("explicit_build", [False, True])
def test_legacy_v1_package_binds_and_passes_manifest_diagnostic(exported, explicit_build):
    from scripts.inspect_authoring_package import inspect

    pack, workspace, _ = exported
    root = export()
    _convert_to_v1(root)
    build, = (root / "builds").iterdir()
    supplied = build if explicit_build else root
    assert hb.model_binding(supplied)["kind"] == "authoring_package_build"
    work, _ = hb.bind(pack, supplied, None, workspace)
    assert (work / "game/cp02/rounds/cp2/index.html").read_text() == "<html>real game 2</html>"
    report = inspect(root)
    assert report["header_matches"] and report["manifest_matches"]


def test_cli_shares_resume_and_lock_between_root_and_build(exported, monkeypatch, capsys):
    pack, output, _ = exported
    root = export()
    build, = (root / "builds").iterdir()
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        report_dir = Path(command[command.index("--report-dir") + 1])
        run_id = command[command.index("--id") + 1]
        hb.atomic_write_json(report_dir / f"{run_id}.json", {
            "source_unchanged": True, "summary": {"complete": True},
        })
        return NS(returncode=0)

    def main(supplied):
        monkeypatch.setattr(sys, "argv", ["hardbench_results.py", "run", str(supplied),
                                         "--package", str(pack), "--output-dir", str(output)])
        return hb.main()

    monkeypatch.setattr(hb.subprocess, "run", run)
    assert main(root) == 0
    lock, = output.glob(".*.lock")
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(SystemExit) as error:
            main(build)
        assert error.value.code == 2
    assert "Another process is evaluating this result" in capsys.readouterr().err
    assert len(commands) == 1
    assert main(build) == 0
    assert commands[1] == [*commands[0], "--resume"]
    assert list(output.glob(".*.lock")) == [lock]


@pytest.mark.parametrize("subdirectory", [False, True])
def test_cli_rejects_output_inside_official_package_without_writes(exported, monkeypatch, capsys, subdirectory):
    pack, _, _ = exported
    root = export()
    build, = (root / "builds").iterdir()
    output = root / "evaluation" if subdirectory else root
    before = set(root.rglob("*"))
    monkeypatch.setattr(sys, "argv", ["hardbench_results.py", "run", str(build),
                                     "--package", str(pack), "--output-dir", str(output)])
    with pytest.raises(SystemExit) as error:
        hb.main()
    assert error.value.code == 2
    assert "Keep work outside" in capsys.readouterr().err
    assert set(root.rglob("*")) == before


def test_multiple_builds_require_explicit_selection(exported):
    from copy import deepcopy

    pack, workspace, draft = exported
    lane_set, = draft.lane_sets
    lane = deepcopy(lane_set.lanes[0])
    # A different frozen lane can coexist with the completed one, even if it has not run.
    lane.id, lane.ordinal, lane.adapter_id = "lane-2", 2, "unused"
    lane.attempts, lane.checkpoints, lane.execution = [], [], None
    lane_set.lanes.append(lane)
    root = export()
    with pytest.raises(ValueError, match="exactly one build"):
        hb.bind(pack, root, None, workspace)
    selected = sorted((root / "builds").iterdir())[0]
    assert hb.model_binding(selected)["run_id"] == "lane-1"
    hb.bind(pack, selected, None, workspace)
    with pytest.raises(ValueError, match="Incomplete"):
        hb.model_binding(sorted((root / "builds").iterdir())[1])


def test_manifest_diagnostic_never_waives_game_or_log_changes(exported):
    from scripts.inspect_authoring_package import inspect

    pack, work, _ = exported
    root = export()
    report = inspect(root)
    assert report["manifest_matches"] and report["usable_for_ranking"] is False
    build, = (root / "builds").iterdir()
    game = build / "checkpoints/cp1/game/rounds/cp1/index.html"
    game.write_text("different game")
    (root / "task.json").unlink()
    (root / "round-01.tar.zst").write_bytes(b"not extracted")
    (root / "linked").symlink_to(root.parent, target_is_directory=True)
    report = inspect(root)
    assert report == {"diagnostic_only": True, "usable_for_ranking": False, "header_matches": True,
                      "manifest_matches": False, "changed": [game.relative_to(root).as_posix()],
                      "missing": ["task.json"], "unlisted": ["round-01.tar.zst"], "unsafe": ["linked"]}
    with pytest.raises(ValueError):
        hb.bind(pack, build, None, work)


@pytest.mark.parametrize("batch", [False, True])
def test_authoring_prompt_conflicts_and_official_batch_wrapper(exported, batch):
    from arena_authoring.services.authoring_batch import _effective_prompt

    pack, workspace, draft = exported
    rounds = draft.lane_sets[0].frozen_snapshot_json["rounds"]
    original = "Player is visible." if batch else "Player is invisible."
    source = NS(game_key=draft.title, manifest_json={})
    rounds[1]["prompt"] = _effective_prompt(source, 2, original, ["earlier context"])
    root = export()
    if batch:
        work, _ = hb.bind(pack, root, None, workspace)
        assert hb.read(work / "result-binding.json")["identity"]["run"]["prompt_verification"] == [
            "frozen_task_text", "batch_original_round_request"]
    else:
        with pytest.raises(ValueError, match="different frozen prompt text"):
            hb.bind(pack, root, None, workspace)


@pytest.mark.parametrize("defect", ["game_bytes", "missing_manifest", "rebuilt_manifest_entry", "attempt_hash"])
def test_authoring_package_fails_closed(exported, defect):
    pack, workspace, _ = exported
    root = export()
    build, = (root / "builds").iterdir()
    checkpoint = build / "checkpoints/cp1/checkpoint.json"
    manifest = root / "manifest.json"
    if defect == "missing_manifest":
        manifest.unlink()
    elif defect == "game_bytes":
        (checkpoint.parent / "game/rounds/cp1/index.html").write_text("modified")
    else:
        file = checkpoint if defect == "rebuilt_manifest_entry" else build / "build.json"
        data = hb.read(file)
        if defect == "rebuilt_manifest_entry":
            data["entry_path"] = "index.html"  # The export redirect is not in game/.
        else:
            data["attempts"][0]["prompt_sha256"] = "f" * 64
        payload = authoring_packages._canonical_json(data)
        file.write_bytes(payload)
        index = hb.read(manifest)
        item = next(item for item in index["files"] if item["path"] == file.relative_to(root).as_posix())
        item.update(size=len(payload), sha256=sha256(payload).hexdigest())
        manifest.write_bytes(authoring_packages._canonical_json(index))
    with pytest.raises(ValueError, match="package_|source checkpoint|checkpoint or attempt"):
        hb.bind(pack, build, None, workspace)
