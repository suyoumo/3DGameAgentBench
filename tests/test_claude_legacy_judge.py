"""Claude Code legacy-judge preset: registration, description and Codex-only boundaries.

No billed CLI is spawned: the argv composition is tested through `_judge_argv` and the
score paths are only asserted where they refuse the preset before any I/O.
"""
import asyncio
import copy
import inspect
import json

import pytest

from app.config import (
    HARNESS_PRESETS, EvaluationProfile, get_harness_definition, get_harness_spec,
)
from app.services.deprecated import checkpoint_judge
from app.services.deprecated import judge
from app.services.scoring import JudgeUnmeasurable

CLAUDE = "claudecode+opus-5.5"
CLAUDE_ARGS = (
    "-p", "--dangerously-skip-permissions", "--model", "claude-opus-5-5",
    "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
    "--disable-slash-commands",
)
ISOLATION_FLAGS = (
    "--dangerously-skip-permissions", "--strict-mcp-config",
    "--no-session-persistence", "--disable-slash-commands",
)


def test_claude_legacy_judge_preset_resolves_binary_args_and_name():
    spec = get_harness_spec(CLAUDE)

    assert spec is not None
    assert spec.display_name == "Claude Code + Opus 5.5 (judge agent)"
    assert spec.binary == "claude"
    assert spec.args_template == CLAUDE_ARGS
    assert spec.stdin_prompt is False
    assert spec.cwd_arg is None
    assert spec.session_start_flag is None
    assert spec.session_resume_flag is None


def test_claude_preset_is_not_evaluator_only_and_has_no_dead_evaluator_variant():
    preset = HARNESS_PRESETS[CLAUDE]

    assert preset.get("evaluator_only") is not True
    assert "judgment_chars" not in preset
    assert "judgment_image_bytes" not in preset
    # The scene evaluator chain is Codex-only, so an evaluator-only Claude preset
    # would never run.
    assert "claude+opus-5.5" not in HARNESS_PRESETS


@pytest.mark.parametrize("harness_id", [h for h in HARNESS_PRESETS if h != CLAUDE])
def test_preset_helper_keeps_optional_metadata_off_existing_presets(harness_id):
    allowed = {"display_name", "binary", "args_template", "stdin_prompt", "cwd_arg",
               "session_start_flag", "session_resume_flag"}
    preset = HARNESS_PRESETS[harness_id]

    assert set(preset) <= allowed
    assert "evaluator_only" not in preset
    assert "judgment_chars" not in preset
    assert "judgment_image_bytes" not in preset


def test_judge_model_id_reads_the_long_model_flag():
    assert judge._judge_model_id(get_harness_spec(CLAUDE), CLAUDE) == "claude-opus-5-5"
    # `-m` still wins for the presets that use it.
    assert judge._judge_model_id(
        get_harness_spec("qwencli+qwen3.7-plus"), "qwencli+qwen3.7-plus") == "qwen3.7-plus"


def test_harness_definition_reports_the_claude_prompt_flag():
    definition = get_harness_definition(CLAUDE)

    assert definition is not None
    assert definition.binary == "claude"
    assert definition.evaluation.prompt_flag == "-p"
    assert definition.evaluation.prompt_transport == "argv_after_flag"
    assert definition.evaluation.cwd_binding == "workspace"
    assert definition.evaluation.argv == CLAUDE_ARGS


@pytest.mark.parametrize("harness_id,profile", [
    ("qwencli+qwen3.7-plus", EvaluationProfile(
        argv=("-p", "-m", "qwen3.7-plus", "-o", "stream-json"),
        prompt_transport="argv_after_flag", prompt_flag="-p")),
    ("qwencli+qwen3-coder-plus", EvaluationProfile(
        argv=("-p", "-m", "qwen3-coder-plus", "-o", "stream-json"),
        prompt_transport="argv_after_flag", prompt_flag="-p")),
    ("codex+gpt-5.6-sol", EvaluationProfile(
        argv=("exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check",
              "-m", "gpt-5.6-sol"),
        prompt_transport="argv_append")),
    ("qodercli+qwen3.8-max-1m", EvaluationProfile(
        argv=("--print", "--dangerously-skip-permissions", "-m", "Qwen3.8-Max",
              "--context-window", "1000000", "--"),
        prompt_transport="argv_append",
        session_start_flag="--session-id", session_resume_flag="-r")),
    ("opencode+glm-5.2", EvaluationProfile(
        argv=("run", "--dangerously-skip-permissions", "-m",
              "zhipuai-coding-plan/glm-5.2", "--"),
        prompt_transport="argv_append", cwd_binding="argument", cwd_flag="--dir")),
    ("kimi+kimi-k3", EvaluationProfile(
        argv=("-p",), prompt_transport="argv_after_flag", prompt_flag="-p")),
    ("grokbuild+grok-4.6", EvaluationProfile(
        argv=("-p", "--always-approve", "--permission-mode", "bypassPermissions",
              "--disable-web-search", "--no-plan", "-m", "grok-4.6"),
        prompt_transport="argv_after_flag", prompt_flag="-p")),
])
def test_existing_definitions_are_unchanged(harness_id, profile):
    assert get_harness_definition(harness_id).evaluation == profile


def test_judge_argv_places_prompt_after_p_and_keeps_isolation_flags():
    harness = get_harness_spec(CLAUDE)
    args = judge._judge_argv(harness, "JUDGE-PROMPT")

    assert args[args.index("-p") + 1] == "JUDGE-PROMPT"
    assert args.count("JUDGE-PROMPT") == 1
    for flag in ISOLATION_FLAGS:
        assert flag in args
    assert args[args.index("--model") + 1] == "claude-opus-5-5"
    assert args[args.index("--setting-sources") + 1] == ""
    assert tuple(args) == CLAUDE_ARGS[:1] + ("JUDGE-PROMPT",) + CLAUDE_ARGS[1:]


def test_judge_argv_preserves_existing_transports():
    codex = judge._judge_argv(get_harness_spec("codex+gpt-5.6-sol"), "P")
    assert codex[-1] == "P"

    qwen = judge._judge_argv(get_harness_spec("qwencli+qwen3.7-plus"), "P")
    assert qwen[:2] == ["-p", "P"]
    assert qwen.count("P") == 1

    qoder = judge._judge_argv(get_harness_spec("qodercli+qwen3.8-max-1m"), "P")
    assert qoder[-1] == "P"
    assert qoder.count("P") == 1


def test_judge_run_composes_its_argv_through_the_tested_helper():
    source = inspect.getsource(judge.judge_run)

    assert "_judge_argv(harness, judge_prompt)" in source
    # No second, divergent insertion site such as a bare args.index("-p").
    assert 'args.index("-p")' not in source


def test_check_judge_harness_accepts_the_claude_legacy_judge():
    checkpoint_judge.check_judge_harness(CLAUDE)


def test_check_judge_harness_still_rejects_evaluator_only_presets(monkeypatch):
    original = copy.deepcopy(HARNESS_PRESETS)
    HARNESS_PRESETS["claude+opus-5.5"] = {
        "display_name": "Claude Code + Opus 5.5", "binary": "claude",
        "args_template": ["--model", "claude-opus-5-5"], "stdin_prompt": False,
        "evaluator_only": True,
    }
    try:
        with pytest.raises(ValueError, match="evaluator-only"):
            checkpoint_judge.check_judge_harness("claude+opus-5.5")
    finally:
        HARNESS_PRESETS.clear()
        HARNESS_PRESETS.update(original)

    assert HARNESS_PRESETS == original


def test_harness_list_ui_exposes_the_claude_legend():
    from fastapi.testclient import TestClient
    from app.main import app

    rows = TestClient(app).get("/api/harnesses").json()
    by_id = {row["id"]: row for row in rows}

    assert by_id[CLAUDE]["display_name"] == "Claude Code + Opus 5.5 (judge agent)"
    assert by_id[CLAUDE]["binary"] == "claude"
    assert by_id[CLAUDE]["generation_parameters"] == {}
    assert list(by_id) == list(HARNESS_PRESETS)


def _rubric_manifest(tmp_path, harness):
    root = tmp_path / "games"
    (root / "cp1").mkdir(parents=True)
    (root / "cp1" / "index.html").write_text("<html>game</html>", encoding="utf-8")
    (tmp_path / "round1_prompt.md").write_text("Prepared prompt 1", encoding="utf-8")
    (tmp_path / "cp1.json").write_text(
        json.dumps([{"id": "r1", "description": "Requirement 1"}]), encoding="utf-8")
    manifest = {
        "scoring_protocol": "rubric_cp_v1", "title": "Prepared game", "root": str(root),
        "judge_harness": harness, "progress_harness": harness,
        "decomposition_harness": harness,
        "rounds": [{"checkpoint": 1, "entry": "cp1/index.html",
                    "prompt_file": "round1_prompt.md", "criteria_file": "cp1.json"}],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


@pytest.mark.parametrize("key", ["judge_harness", "progress_harness", "decomposition_harness"])
def test_rubric_cp_v1_preflight_still_rejects_a_claude_harness(tmp_path, key):
    from scripts import run_folder_trajectory as runner

    path = _rubric_manifest(tmp_path, runner.DEFAULT_RUBRIC_HARNESS)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec[key] = CLAUDE
    path.write_text(json.dumps(spec), encoding="utf-8")

    with pytest.raises(ValueError,
                       match=f"rubric_cp_v1 requires a Codex.*for {key}"):
        runner.prepare(path)


def test_scene_evaluator_still_refuses_a_claude_binary(tmp_path):
    from app.services.scene_harness import invoke_json

    with pytest.raises(JudgeUnmeasurable, match="requires a Codex judge preset"):
        asyncio.run(invoke_json(tmp_path, "p", "judgment", CLAUDE, 60))
