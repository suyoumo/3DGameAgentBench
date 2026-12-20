"""The Codex CLI judge transport of the HardBench release pipeline, driven by a fake ``codex``."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = REPO_ROOT / "scripts" / "hardbench_release"
for _path in (str(REPO_ROOT), str(RELEASE_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import codex_llm_caller as codex_caller  # noqa: E402
from codex_llm_caller import (  # noqa: E402
    BROWSE_PREAMBLE,
    JUDGE_INSTRUCTIONS,
    JSON_REMINDER,
    PROMPT_PREAMBLE,
    TOOL_REMINDER,
    CodexCallError,
    channel_configured,
    codex_effort,
    codex_login_problem,
    make_channel_llm_caller,
    make_codex_llm_caller,
)

FAKE_CODEX = r'''
import json, os, sys, time
from pathlib import Path

argv = sys.argv[1:]
if argv[:2] == ["login", "status"]:
    print(os.environ.get("FAKE_CODEX_LOGIN", "Logged in using ChatGPT"), file=sys.stderr)
    sys.exit(0 if "Logged in" in os.environ.get("FAKE_CODEX_LOGIN", "Logged in") else 1)
state = Path(os.environ["FAKE_CODEX_STATE"])
steps = json.loads(Path(os.environ["FAKE_CODEX_STEPS"]).read_text())
calls = sorted(state.glob("call-*.json"))
step = steps[min(len(calls), len(steps) - 1)]
prompt = sys.stdin.read()
files = {str(path): path.read_text() for path in sorted(Path(".").rglob("*")) if path.is_file()}
(state / f"call-{len(calls):03d}.json").write_text(json.dumps({"argv": argv, "cwd": os.getcwd(),
    "cwd_entries": os.listdir("."), "cwd_files": files, "prompt": prompt}))
output = Path(argv[argv.index("--output-last-message") + 1])

def emit(event):
    print(json.dumps(event), flush=True)

emit({"type": "thread.started", "thread_id": "t"})
emit({"type": "turn.started"})
kind = step["kind"]
if kind == "sleep":
    time.sleep(60)
if kind in {"answer", "command_then_answer", "browse_then_answer", "web_search_then_answer"}:
    if kind == "command_then_answer":
        emit({"type": "item.completed", "item": {"id": "i0", "type": "command_execution", "command": "ls"}})
    if kind == "browse_then_answer":
        emit({"type": "item.completed", "item": {"id": "i0", "type": "command_execution",
              "command": "/bin/zsh -lc 'rg -n jump .'", "exit_code": 0,
              "aggregated_output": "./js/main.js:1:function jump() {}"}})
        emit({"type": "item.completed", "item": {"id": "i2", "type": "command_execution",
              "command": "/bin/zsh -lc 'cat /etc/passwd ../x'", "exit_code": 1,
              "aggregated_output": "cat: ../x: Operation not permitted"}})
    if kind == "web_search_then_answer":
        emit({"type": "item.completed", "item": {"id": "i0", "type": "web_search", "query": "game"}})
    emit({"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": step["text"]}})
    emit({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 800,
                                              "output_tokens": 50, "reasoning_output_tokens": 30}})
    output.write_text(step["text"])
    sys.exit(0)
messages = {
    "usage_limit": "You've hit your usage limit. Visit https://example.invalid to purchase more credits "
                   "or try again in 3 minutes.",
    "auth": "unexpected status 401 Unauthorized: Missing bearer or basic authentication in header",
    "rate_limit": "stream error: exceeded retry limit, last status: 429 Too Many Requests",
    "crash": "panic: something unexpected",
}
emit({"type": "error", "message": messages[kind]})
emit({"type": "turn.failed", "error": {"message": messages[kind]}})
print(f"Error: {messages[kind]}", file=sys.stderr)
sys.exit(1)
'''


@pytest.fixture
def fake_codex(tmp_path):
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text(f"#!{sys.executable}\n{FAKE_CODEX}")
    binary.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    steps_path = tmp_path / "steps.json"
    environ = {**os.environ, "FAKE_CODEX_STATE": str(state), "FAKE_CODEX_STEPS": str(steps_path)}
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    def build(steps, **options):
        steps_path.write_text(json.dumps(steps))
        options.setdefault("record_dir", tmp_path / "records")
        options.setdefault("sleep", fake_sleep)
        return make_codex_llm_caller(model="gpt-6.1-terra", binary=str(binary), env=environ, **options)

    def calls():
        return [json.loads(path.read_text()) for path in sorted(state.glob("call-*.json"))]

    build.calls = calls
    build.sleeps = sleeps
    build.records = tmp_path / "records"
    build.binary = binary
    return build


def run(caller, **kwargs):
    kwargs.setdefault("system_prompt", "You are a strict judge.")
    kwargs.setdefault("user_text", "Atom A1: the ball bounces.")
    return asyncio.run(caller(**kwargs))


def test_a_call_runs_codex_exec_like_the_scene_judge_and_returns_the_json_answer(fake_codex, tmp_path):
    image = tmp_path / "frame.png"
    image.write_bytes(b"\x89PNG fake")
    caller = fake_codex([{"kind": "answer", "text": '```json\n{"verdict": "PASS"}\n```'}], keep_prompts=True)

    parsed, usage = run(caller, images=[image], effort="max", timeout=30, max_tokens=999)

    assert parsed == {"verdict": "PASS"}
    assert usage["prompt_tokens"] == 1000 and usage["completion_tokens"] == 50
    assert usage["cached_input_tokens"] == 800 and usage["reasoning_tokens"] == 30
    assert usage["completion_tokens_details"] == {"reasoning_tokens": 30}
    assert usage["transport"] == "codex-cli" and usage["reasoning_effort"] == "xhigh"
    (call,) = fake_codex.calls()
    argv = call["argv"]
    assert argv[:2] == ["exec", "--json"] and argv[-1] == "-"
    for flag in ("--ignore-user-config", "--ephemeral", "--skip-git-repo-check"):
        assert flag in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("-m") + 1] == "gpt-6.1-terra"
    assert 'model_reasoning_effort="xhigh"' in argv
    assert argv[argv.index("--image") + 1] == str(image.resolve())
    assert call["prompt"].startswith(PROMPT_PREAMBLE)
    assert "You are a strict judge." in call["prompt"] and "Atom A1: the ball bounces." in call["prompt"]
    # The agent starts in an empty folder outside the records (and any repository), removed afterwards.
    assert call["cwd_entries"] == []
    assert not Path(call["cwd"]).is_relative_to(fake_codex.records.resolve())
    assert not Path(call["cwd"]).exists()
    (call_dir,) = [path for path in fake_codex.records.rglob("result.json")]
    result = json.loads(call_dir.read_text())
    assert result["status"] == "completed" and result["item_types"] == {"agent_message": 1}
    request = json.loads((call_dir.parent / "request.json").read_text())
    assert request["reasoning_effort"] == "xhigh" and request["timeout_seconds"] == 1200
    assert "max_tokens" in request["ignored_parameters"]
    assert (call_dir.parent / "prompt.txt").read_text() == call["prompt"]
    assert caller._judge_model == "gpt-6.1-terra" and caller._judge_transport == "codex-cli"
    assert caller._stats["answers"] == 1 and caller._stats["prompt_tokens"] == 1000


def test_a_reply_that_is_not_json_is_asked_again_with_a_reminder(fake_codex):
    caller = fake_codex([{"kind": "answer", "text": "I think it passes."},
                         {"kind": "answer", "text": '{"verdict": "FAIL"}'}])

    parsed, _ = run(caller)

    assert parsed == {"verdict": "FAIL"}
    first, second = fake_codex.calls()
    assert JSON_REMINDER not in first["prompt"] and JSON_REMINDER in second["prompt"]
    assert caller._stats["errors"] == 1 and caller._stats["answers"] == 1


def test_a_usage_limit_is_waited_out_without_using_the_answer_attempts(fake_codex):
    limit = {"kind": "usage_limit"}
    caller = fake_codex([limit, limit, limit, limit, {"kind": "answer", "text": '{"verdict": "PASS"}'}],
                        usage_limit_poll_seconds=600)

    parsed, _ = run(caller)

    assert parsed == {"verdict": "PASS"}
    assert len(fake_codex.calls()) == 5
    # "try again in 3 minutes" is sooner than the next poll: wait for it (plus a margin).
    assert fake_codex.sleeps == [240.0] * 4
    assert caller._stats["usage_limit_waits"] == 4 and caller._stats["errors"] == 0


def test_a_missing_login_stops_at_once(fake_codex):
    caller = fake_codex([{"kind": "auth"}])

    with pytest.raises(CodexCallError) as error:
        run(caller)

    assert error.value.kind == "auth"
    assert len(fake_codex.calls()) == 1


def test_a_rate_limit_is_retried_with_backoff(fake_codex):
    caller = fake_codex([{"kind": "rate_limit"}, {"kind": "answer", "text": '{"ok": true}'}])

    parsed, _ = run(caller)

    assert parsed == {"ok": True}
    assert fake_codex.sleeps == [60.0]


def test_timeouts_step_the_effort_down_and_give_up_after_three_attempts(fake_codex):
    caller = fake_codex([{"kind": "sleep"}], min_timeout=1)

    with pytest.raises(CodexCallError) as error:
        run(caller, effort="xhigh", timeout=1, allow_effort_fallback=True)

    assert error.value.kind == "no_answer"
    efforts = [next(a for a in call["argv"] if a.startswith("model_reasoning_effort")) for call in fake_codex.calls()]
    assert efforts == ['model_reasoning_effort="xhigh"', 'model_reasoning_effort="high"',
                       'model_reasoning_effort="medium"']
    results = [json.loads(p.read_text()) for p in sorted(fake_codex.records.rglob("result.json"))]
    assert [r["status"] for r in results] == ["timeout"] * 3
    assert all(r["process_cleanup"]["status"] == "termination_sent_and_leader_reaped" for r in results)


def test_a_crash_without_an_infrastructure_cause_is_retried_then_reported(fake_codex):
    caller = fake_codex([{"kind": "crash"}])

    with pytest.raises(CodexCallError) as error:
        run(caller)

    assert error.value.kind == "no_answer"
    assert len(fake_codex.calls()) == codex_caller.MAX_ANSWER_ATTEMPTS


def test_tool_use_by_the_judge_is_recorded(fake_codex):
    caller = fake_codex([{"kind": "command_then_answer", "text": '{"verdict": "PASS"}'}])

    run(caller)

    (path,) = fake_codex.records.rglob("result.json")
    assert json.loads(path.read_text())["item_types"] == {"command_execution": 1, "agent_message": 1}


def test_efforts_above_the_cap_are_sent_as_the_cap():
    assert codex_effort("max") == "xhigh"
    assert codex_effort("xhigh") == "xhigh"
    assert codex_effort("high") == "high"
    assert codex_effort("max", cap="high") == "high"
    assert codex_effort("xhigh", cap="high") == "high"
    assert codex_effort(None) is None and codex_effort("none") is None


def test_a_codex_channel_needs_no_endpoint_or_key(tmp_path):
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra",
           "CH2_BASE_URL": "https://example.invalid/v1", "CH2_API_KEY": "k", "CH2_MODEL": "step-5",
           "CH3_MODEL": "step-5"}
    assert channel_configured(env, "CH1") and channel_configured(env, "CH2")
    assert not channel_configured(env, "CH3")

    codex = make_channel_llm_caller(env, "CH1", api_concurrency=4, record_root=tmp_path)
    api = make_channel_llm_caller(env, "CH2", api_concurrency=4)
    assert codex._judge_transport == "codex-cli" and codex._judge_model == "gpt-6.1-terra"
    assert not hasattr(api, "_judge_transport") and api._judge_model == "step-5"


def test_the_login_check_spends_no_quota(fake_codex, monkeypatch):
    fake_codex([{"kind": "crash"}])
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "Logged in using ChatGPT")
    assert codex_login_problem(str(fake_codex.binary)) is None
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "Not logged in")
    assert "Not logged in" in codex_login_problem(str(fake_codex.binary))
    assert codex_login_problem(str(fake_codex.binary.parent / "missing")) is not None
    assert fake_codex.calls() == []


def test_the_stage_runner_checks_a_codex_channel_by_its_login(fake_codex, monkeypatch):
    import run_multi_models_4ch_v31 as R

    def no_network(*args, **kwargs):
        raise AssertionError("a Codex channel must not be probed over HTTP")

    monkeypatch.setattr(R.urllib.request, "urlopen", no_network)
    fake_codex([{"kind": "crash"}])
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra", "CH1_CODEX_BIN": str(fake_codex.binary)}
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "Logged in using ChatGPT")
    assert [c[0] for c in R.preflight_filter_channels(env, [("CH1", 4, 0.0, 2, 1)])] == ["CH1"]
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "Not logged in")
    with pytest.raises(RuntimeError, match="All configured API channels failed"):
        R.preflight_filter_channels(env, [("CH1", 4, 0.0, 2, 1)])


def test_the_fixed_evidence_rejudge_accepts_codex_channels(tmp_path):
    import rejudge_fixed_evidence_v31 as rj

    env_file = tmp_path / "channels.env"
    env_file.write_text("CH1_TRANSPORT=codex-cli\nCH1_MODEL=gpt-6.1-terra\nCH1_CONCURRENCY=3\n"
                        "CH2_BASE_URL=https://example.invalid/v1\nCH2_API_KEY=k\nCH2_MODEL=step-5\n")
    base = dict(base_url="", api_key="", model="", api_conc=15, max_rpm=0.0, channels="", codex_bin="",
                max_tokens_cap=65536)
    args = argparse.Namespace(**base, transport="openai", env_file=str(env_file))
    assert rj.build_channels_from_args(args) == [
        ("CH1", "codex-cli", "", "gpt-6.1-terra", 3, 0.0),
        ("CH2", "https://example.invalid/v1", "k", "step-5", 15, 0.0)]

    args = argparse.Namespace(**{**base, "model": "gpt-6.1-terra", "api_conc": 4}, transport="codex-cli", env_file="")
    (channel,) = rj.build_channels_from_args(args)
    assert channel == ("CH1", "codex-cli", "", "gpt-6.1-terra", 4, 0.0)
    caller = rj.make_channel_caller(channel, args=args, effort_map={}, temperature=0.0,
                                    use_response_format=True, record_root=tmp_path / "judge")
    assert caller._judge_transport == "codex-cli"
    assert set(caller._stats) >= {"calls", "errors", "prompt_tokens", "completion_tokens",
                                  "reasoning_tokens", "wall_seconds"}


def test_the_caller_stays_outside_the_evaluator_fingerprint():
    """Switching the judge must keep evaluator_sha256, so entries_lock.json stays valid."""
    from app.services.trajectory_evaluator import evaluator_files

    assert not any(Path(path).name == "codex_llm_caller.py" for path in evaluator_files())


def test_a_fixed_evidence_stage1_rejudge_runs_through_codex(fake_codex, tmp_path):
    """The real Stage 1 judge prompts go through codex exec and come back as verdicts."""
    import rejudge_fixed_evidence_v31 as rj
    from app.services.lean_assertion.cartographer import _safe

    pack = {
        "scenario_id": "S01", "description": "Check HUD", "atom_ids": ["T051.cp1.H01.a1"],
        "events": [{"frame": 10, "op": "inspect", "arena_state": {"score": 0}},
                   {"frame": 20, "op": "key_press", "key": "Space"},
                   {"frame": 30, "op": "inspect", "arena_state": {"score": 1}}],
        "shots": [], "errors": [],
    }
    atoms = [{"atom_id": "T051.cp1.H01.a1", "parent_id": "H01", "bucket": "state_only",
              "atom": {"check": "Score increments to 1"}}]
    verdict = {"results": {"T051.cp1.H01.a1": {
        "answer": "yes", "confidence": "high", "precondition_verified": True,
        "evidence_complete": True, "evidence": "Score is 1 in arena_state."}}}
    caller = fake_codex([{"kind": "answer", "text": json.dumps(verdict)}])
    (tmp_path / "shots").mkdir()

    summary = asyncio.run(rj.rejudge_stage1_task(
        "model_a", "T051", atoms, [(tmp_path / "shots", pack)], source_sha256="src", evidence_sha256="ev",
        out_s1_root=tmp_path / "out", call_llm=caller))

    assert summary["status_counts"] == {"PASS": 1}
    assert summary["provenance"]["judge_model"] == "gpt-6.1-terra"
    prompts = [call["prompt"] for call in fake_codex.calls()]
    assert prompts and all("T051.cp1.H01.a1" in prompt for prompt in prompts)
    assert all('model_reasoning_effort="xhigh"' in call["argv"] for call in fake_codex.calls())
    result = tmp_path / "out" / _safe("model_a") / "T051" / "atoms" / _safe("T051.cp1.H01.a1") / "result.json"
    assert json.loads(result.read_text())["status"] == "PASS"


# --- Codex and API judgements stay apart ---------------------------------------------------------

def _api_results_root(tmp_path):
    root = tmp_path / "eval_results_12models"
    (root / "step5_model" / "stage1_route_a_v5").mkdir(parents=True)
    return root


def test_one_run_is_judged_by_one_transport_and_one_codex_model():
    from codex_llm_caller import JudgeMixError, judge_identity

    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra",
           "CH2_BASE_URL": "u", "CH2_API_KEY": "k", "CH2_MODEL": "step-5",
           "CH3_TRANSPORT": "codex-cli", "CH3_MODEL": "gpt-6.2-sol",
           "CH4_BASE_URL": "u", "CH4_API_KEY": "k", "CH4_MODEL": "step-5-mini"}
    with pytest.raises(JudgeMixError, match="cannot judge the same run"):
        judge_identity(env, ["CH1", "CH2"])
    with pytest.raises(JudgeMixError, match="same CHn_MODEL"):
        judge_identity(env, ["CH1", "CH3"])
    assert judge_identity(env, ["CH1"]) == {"transport": "codex-cli", "judge_model": "gpt-6.1-terra",
                                            "codex_source": "browse", "codex_context": "lean"}
    assert judge_identity(env, ["CH2", "CH4"]) == {"transport": "openai"}  # API runs keep their rules


def test_codex_never_writes_where_api_results_are_kept(tmp_path):
    from codex_llm_caller import JUDGE_MARKER, JudgeMixError, bind_output_root

    codex = {"transport": "codex-cli", "judge_model": "gpt-6.1-terra"}
    api_root = _api_results_root(tmp_path)
    with pytest.raises(JudgeMixError, match="already holds API judge results"):
        bind_output_root(api_root, codex)
    assert not (api_root / JUDGE_MARKER).exists()
    bind_output_root(api_root, {"transport": "openai"})  # the API run is untouched
    assert not (api_root / JUDGE_MARKER).exists()

    codex_root = tmp_path / "eval_results_12models_codex"
    bind_output_root(codex_root, codex)
    assert json.loads((codex_root / JUDGE_MARKER).read_text())["judge_model"] == "gpt-6.1-terra"
    bind_output_root(codex_root, codex)  # resuming the same judge is fine
    with pytest.raises(JudgeMixError, match="API runs must use their own directory"):
        bind_output_root(codex_root, {"transport": "openai"})
    with pytest.raises(JudgeMixError, match="belongs to judge"):
        bind_output_root(codex_root, {"transport": "codex-cli", "judge_model": "gpt-6.2-sol"})


def test_the_stage_runner_refuses_codex_channels_on_the_api_results_root(tmp_path, monkeypatch):
    import run_multi_models_4ch_v31 as R
    from codex_llm_caller import JudgeMixError

    monkeypatch.setattr(R, "OUT_12M", _api_results_root(tmp_path))
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra"}
    with pytest.raises(JudgeMixError):
        asyncio.run(R.run_stage1_multi({}, env, [("CH1", 4, 0.0, 1, 1)]))
    with pytest.raises(JudgeMixError):
        asyncio.run(R.run_stage2_multi([], {}, {}, env, [("CH1", 4, 0.0, 2)]))


def test_the_codex_monitor_shows_codex_channels_and_ranks_only_codex_results(fake_codex, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from codex_llm_caller import bind_output_root

    monitor_dir = REPO_ROOT / "scripts" / "hardbench_release" / "eval_monitor"
    if str(monitor_dir) not in sys.path:
        sys.path.insert(0, str(monitor_dir))
    import server as MON

    fake_codex([{"kind": "crash"}])
    monkeypatch.setenv("FAKE_CODEX_LOGIN", "Logged in using ChatGPT")
    env_file = tmp_path / ".channels_codex.env"
    env_file.write_text(f"CH1_TRANSPORT=codex-cli\nCH1_MODEL=gpt-6.1-terra\nCH1_CODEX_BIN={fake_codex.binary}\n")
    root = tmp_path / "eval_results_12models_codex"
    bind_output_root(root, {"transport": "codex-cli", "judge_model": "gpt-6.1-terra"})
    manifest = [{"task_id": "T003", "atom_id": "T003.a1", "frozen_irt_beta": 0.0, "frozen_scheme_weight": 1.0,
                 "irt_calibration_reg": 0.5, "verdicts_17m_v5_h2": {"step5_judged_model": "PASS"}}]
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    for name, value in (("ENV_FILE", env_file), ("OUT_12M", root), ("V31_MANIFEST", manifest_path),
                        ("_MANIFEST_CACHE", None), ("_MODEL_CACHE", {})):
        monkeypatch.setattr(MON, name, value)

    meta = MON.load_channel_meta()
    assert meta == {"CH1": {"transport": "codex-cli", "base_url": "codex-cli",
                            "model": "gpt-6.1-terra · Codex订阅", "has_key": "false"}}
    client = TestClient(MON.app)
    probe = client.get("/api/channels/probe").json()["channels"]
    assert probe["CH1"]["ok"] and probe["CH1"]["status"] == "codex-cli"
    assert fake_codex.calls() == []  # the probe never asked the model
    overview = client.get("/api/overview").json()
    assert overview["judge"]["transport"] == "codex-cli"
    assert overview["leaderboard"] == []  # the frozen step-5 scores are not ranked next to Codex


# --- Frozen evidence copied from another machine ---------------------------------------------------

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
       b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def _foreign_pack(tmp_path):
    """A pack whose screenshots were recorded under another machine's absolute paths."""
    import hashlib

    shots_dir = tmp_path / "evidence" / "T051" / "scenarios" / "S01" / "shots"
    shots_dir.mkdir(parents=True)
    shots = []
    for index in range(2):
        name = f"0{index}-frame.png"
        (shots_dir / name).write_bytes(PNG)
        shots.append({"file": name, "frame": index * 10, "label": f"frame {index}",
                      "path": f"/Users/someone-else/archive/T051/scenarios/S01/shots/{name}",
                      "sha256": hashlib.sha256(PNG).hexdigest()})
    pack = {"scenario_id": "S01", "description": "HUD", "atom_ids": ["T051.cp1.H01.a1"],
            "events": [{"frame": 10, "op": "inspect", "arena_state": {"score": 1}}],
            "shots": shots, "errors": []}
    return shots_dir, pack


def test_screenshots_recorded_on_another_machine_are_found_next_to_the_pack(tmp_path):
    import run_smart_source_unlock_v31 as s2v31

    shots_dir, pack = _foreign_pack(tmp_path)
    s2v31.relocate_pack_shots(pack, shots_dir)
    assert [shot["path"] for shot in pack["shots"]] == [str(shots_dir / "00-frame.png"), str(shots_dir / "01-frame.png")]

    existing = {"shots": [{"file": "x.png", "path": str(shots_dir / "00-frame.png")}]}
    assert s2v31.relocate_pack_shots(existing, tmp_path)["shots"][0]["path"] == str(shots_dir / "00-frame.png")
    escape = {"shots": [{"file": "../../secret.png", "path": "/gone/secret.png"}]}
    (shots_dir.parent / "secret.png").write_bytes(PNG)
    assert s2v31.relocate_pack_shots(escape, shots_dir)["shots"][0]["path"] == "/gone/secret.png"


def test_a_relocated_pack_sends_its_screenshots_to_the_codex_judge(fake_codex, tmp_path):
    import rejudge_fixed_evidence_v31 as rj
    import run_smart_source_unlock_v31 as s2v31

    shots_dir, pack = _foreign_pack(tmp_path)
    atoms = [{"atom_id": "T051.cp1.H01.a1", "parent_id": "H01", "bucket": "visual_hybrid", "has_visual": True,
              "atom": {"check": "The HUD shows the score"}}]
    verdict = {"results": {"T051.cp1.H01.a1": {"answer": "yes", "confidence": "high", "precondition_verified": True,
                                                "evidence_complete": True, "evidence": "Score visible."}}}
    caller = fake_codex([{"kind": "answer", "text": json.dumps(verdict)}])
    s2v31.relocate_pack_shots(pack, shots_dir)

    summary = asyncio.run(rj.rejudge_stage1_task(
        "model_a", "T051", atoms, [(shots_dir, pack)], source_sha256="src", evidence_sha256="ev",
        out_s1_root=tmp_path / "out", call_llm=caller))

    assert summary["status_counts"] == {"PASS": 1}
    images = [arg for call in fake_codex.calls() for arg in call["argv"] if arg.endswith(".png")]
    assert images and all(Path(image).parent == shots_dir.resolve() for image in images)
    # Every judge slot (dual judges run concurrently) received the screenshots.
    assert caller._stats["image_calls"] == caller._stats["calls"] >= 1


def _game(tmp_path):
    game = tmp_path / "game"
    (game / "js").mkdir(parents=True)
    (game / "index.html").write_text('<html><script src="js/main.js"></script><script>const SPEED = 5;</script></html>\n')
    (game / "js" / "main.js").write_text("function jump() {}\n")
    return game


def test_a_browsing_call_gets_the_files_in_its_directory_under_an_os_permission_profile(fake_codex, tmp_path):
    game = _game(tmp_path)
    caller = fake_codex([{"kind": "browse_then_answer", "text": '{"results": {}}'}], browse_source=True)
    workspace = {"index.html": game / "index.html", "js/main.js": game / "js" / "main.js"}

    parsed, usage = run(caller, workspace=workspace)

    assert parsed == {"results": {}} and caller._browses_source is True
    (call,) = fake_codex.calls()
    assert call["cwd_files"] == {"index.html": (game / "index.html").read_text(), "js/main.js": "function jump() {}\n"}
    # Not in a temp folder (denied by the profile), and removed after the call.
    assert Path(call["cwd"]).parent == (fake_codex.records / "_workspaces").resolve()
    assert not Path(call["cwd"]).exists()
    argv = call["argv"]
    assert "--sandbox" not in argv
    assert 'default_permissions="arena_judge"' in argv
    profile = next(a for a in argv if a.startswith("permissions.arena_judge.filesystem="))
    assert '":project_roots"={"."="read"}' in profile and '":tmpdir"="none"' in profile and '":slash_tmp"="none"' in profile
    assert 'approval_policy="never"' in argv and 'web_search="disabled"' in argv
    assert call["prompt"].startswith(BROWSE_PREAMBLE)
    assert usage["source_access"] == "workspace" and usage["commands"] == 2
    call_dir = Path(usage["call_dir"])
    request = json.loads((call_dir / "request.json").read_text())
    assert request["source_access"] == "workspace"
    assert [f["path"] for f in request["workspace_files"]] == ["index.html", "js/main.js"]
    result = json.loads((call_dir / "result.json").read_text())
    assert [c["sandbox_denied"] for c in result["commands"]] == [False, True]
    assert caller._stats["workspace_calls"] == 1 and caller._stats["commands"] == 2
    assert caller._stats["sandbox_denied_commands"] == 1


def test_a_browsing_caller_without_a_workspace_calls_like_the_paste_judge(fake_codex):
    caller = fake_codex([{"kind": "answer", "text": "{}"}], browse_source=True)

    run(caller)

    (call,) = fake_codex.calls()
    assert call["argv"][call["argv"].index("--sandbox") + 1] == "read-only"
    assert not any(a.startswith("default_permissions") for a in call["argv"])
    assert call["prompt"].startswith(PROMPT_PREAMBLE) and call["cwd_entries"] == []


def test_an_answer_that_used_a_forbidden_tool_is_discarded_and_asked_again(fake_codex, tmp_path):
    game = _game(tmp_path)
    caller = fake_codex([{"kind": "web_search_then_answer", "text": '{"v": 1}'}, {"kind": "answer", "text": '{"v": 2}'}],
                        browse_source=True)

    parsed, _ = run(caller, workspace={"index.html": game / "index.html"})

    assert parsed == {"v": 2}
    first, second = fake_codex.calls()
    assert TOOL_REMINDER not in first["prompt"] and TOOL_REMINDER in second["prompt"]
    assert caller._stats["discarded_tool_use"] == 1 and caller._stats["errors"] == 1


def test_a_workspace_name_cannot_leave_the_call_directory(fake_codex, tmp_path):
    game = _game(tmp_path)
    caller = fake_codex([{"kind": "answer", "text": "{}"}], browse_source=True)

    with pytest.raises(CodexCallError) as error:
        run(caller, workspace={"../outside.html": game / "index.html"})

    assert error.value.kind == "workspace" and fake_codex.calls() == []


def test_paste_and_browse_codex_judges_keep_separate_roots(tmp_path):
    from codex_llm_caller import JudgeMixError, bind_output_root, judge_identity, judge_identity_of

    paste = judge_identity_of([("codex-cli", "gpt-6.1-terra")], source="paste")
    browse = judge_identity_of([("codex-cli", "gpt-6.1-terra")])  # browse is the default
    assert paste["codex_source"] == "paste" and browse["codex_source"] == "browse"
    assert "codex_source" not in judge_identity_of([("openai", "step-5")])
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra",
           "CH2_TRANSPORT": "codex-cli", "CH2_MODEL": "gpt-6.1-terra", "CH2_CODEX_SOURCE": "paste"}
    with pytest.raises(JudgeMixError):
        judge_identity(env, ["CH1", "CH2"])
    assert judge_identity(env, ["CH1"])["codex_source"] == "browse"

    root = tmp_path / "paste_root"
    bind_output_root(root, paste)
    with pytest.raises(JudgeMixError):
        bind_output_root(root, browse)
    # A marker written before source access was recorded is a paste judge.
    legacy = tmp_path / "legacy_root"
    legacy.mkdir()
    (legacy / "judge_transport.json").write_text(json.dumps({"transport": "codex-cli", "judge_model": "gpt-6.1-terra"}))
    bind_output_root(legacy, judge_identity_of([("codex-cli", "gpt-6.1-terra")], source="paste", context="full"))
    with pytest.raises(JudgeMixError):
        bind_output_root(legacy, browse)


def test_a_channel_can_ask_codex_to_browse_the_source(fake_codex):
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra", "CH1_CODEX_BIN": str(fake_codex.binary),
           "CH1_CODEX_SOURCE": "browse"}
    assert make_channel_llm_caller(env, "CH1", api_concurrency=2)._browses_source is True
    env["CH1_CODEX_SOURCE"] = ""  # browse is the default
    assert make_channel_llm_caller(env, "CH1", api_concurrency=2)._browses_source is True
    env["CH1_CODEX_SOURCE"] = "paste"
    assert make_channel_llm_caller(env, "CH1", api_concurrency=2)._browses_source is False
    env["CH1_CODEX_SOURCE"] = "everything"
    with pytest.raises(ValueError):
        make_channel_llm_caller(env, "CH1", api_concurrency=2)


def _stage2(tmp_path, call_llm):
    import run_smart_source_unlock_v31 as s2v31

    game = _game(tmp_path)
    atoms = [{"atom_id": "T051.cp1.H02.a1", "parent_id": "H02", "bucket": "code_hybrid", "has_visual": False,
              "title": "Jumper", "atom": {"check": "jump exists", "expect": "SPEED is 5"}}]
    return game, asyncio.run(s2v31.judge_smart_batch(
        "model_a", "T051", atoms, game / "index.html", [tmp_path / "no_stage1"], tmp_path / "s2", call_llm))


def _recording_llm(browses):
    seen = []

    async def call_llm(system, user, images, effort, timeout, max_tokens, fallback, **extra):
        seen.append({"user": user, **extra})
        return {"results": {"T051.cp1.H02.a1": {"answer": "yes", "confidence": "high", "precondition_verified": True,
                                                 "evidence_complete": True, "evidence": "js/main.js:1"}}}, {}

    if browses:
        call_llm._browses_source = True
    call_llm.seen = seen
    return call_llm


def test_stage2_hands_a_browsing_judge_the_files_instead_of_the_source_text(tmp_path):
    call_llm = _recording_llm(browses=True)
    game, verdicts = _stage2(tmp_path, call_llm)

    assert set(verdicts.values()) == {"PASS"}
    assert call_llm.seen and all(s["workspace"] == {"index.html": game / "index.html",
                                                    "js/main.js": game / "js" / "main.js"} for s in call_llm.seen)
    prompt = call_llm.seen[0]["user"]
    assert "function jump" not in prompt and "const SPEED = 5" not in prompt
    assert "- index.html: 2 lines" in prompt and "- js/main.js: 2 lines" in prompt
    assert "Host keyword counts over these files" in prompt
    record = json.loads(next((tmp_path / "s2").rglob("result.json")).read_text())
    assert record["provenance"]["source_access"] == "codex_browse"
    assert record["provenance"]["workspace_files"] == ["index.html", "js/main.js"]


def test_stage2_still_pastes_the_source_for_api_judges(tmp_path):
    call_llm = _recording_llm(browses=False)
    _, verdicts = _stage2(tmp_path, call_llm)

    assert set(verdicts.values()) == {"PASS"}
    assert all("workspace" not in s for s in call_llm.seen)
    assert "function jump" in call_llm.seen[0]["user"] and "=== GAME PROJECT SOURCE (files=" in call_llm.seen[0]["user"]
    record = json.loads(next((tmp_path / "s2").rglob("result.json")).read_text())
    assert "source_access" not in record["provenance"]


def _flags(argv, flag):
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == flag]


def test_a_lean_call_replaces_codex_agent_context_and_has_no_tools(fake_codex):
    caller = fake_codex([{"kind": "answer", "text": "{}"}])
    assert not fake_codex.records.exists()  # building a caller (preflight, tests) writes nothing

    run(caller)

    (call,) = fake_codex.calls()
    argv = call["argv"]
    instructions = next(v for v in _flags(argv, "-c") if v.startswith("model_instructions_file="))
    path = Path(instructions.split("=", 1)[1].strip('"'))
    assert path.read_text() == JUDGE_INSTRUCTIONS and path.parent == fake_codex.records.resolve()
    settings = _flags(argv, "-c")
    for setting in ("skills.include_instructions=false", "agents.enabled=false", "include_apps_instructions=false",
                    "include_permissions_instructions=false", "include_environment_context=false"):
        assert setting in settings
    disabled = _flags(argv, "--disable")
    assert {"apps", "plugins", "multi_agent", "memories", "shell_tool", "unified_exec", "view_image"} <= set(disabled)
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    request = json.loads(next(fake_codex.records.rglob("request.json")).read_text())
    assert request["codex_context"] == "lean" and caller._codex_context == "lean"


def test_a_lean_browsing_call_keeps_its_shell(fake_codex, tmp_path):
    game = _game(tmp_path)
    caller = fake_codex([{"kind": "answer", "text": "{}"}], browse_source=True)

    run(caller, workspace={"index.html": game / "index.html"})

    (call,) = fake_codex.calls()
    disabled = _flags(call["argv"], "--disable")
    assert "apps" in disabled and "shell_tool" not in disabled and "unified_exec" not in disabled
    assert any(v.startswith("model_instructions_file=") for v in _flags(call["argv"], "-c"))


def test_the_full_context_leaves_codex_as_it_is(fake_codex):
    caller = fake_codex([{"kind": "answer", "text": "{}"}], lean_context=False)

    run(caller)

    (call,) = fake_codex.calls()
    assert "--disable" not in call["argv"]
    assert not any(v.startswith(("model_instructions_file=", "skills.", "agents.")) for v in _flags(call["argv"], "-c"))
    assert caller._codex_context == "full"


def test_lean_and_full_codex_judges_keep_separate_roots(tmp_path):
    from codex_llm_caller import JudgeMixError, bind_output_root, judge_identity, judge_identity_of

    lean = judge_identity_of([("codex-cli", "gpt-6.1-terra")])
    full = judge_identity_of([("codex-cli", "gpt-6.1-terra")], context="full")
    assert lean["codex_context"] == "lean" and full["codex_context"] == "full"
    root = tmp_path / "lean_root"
    bind_output_root(root, lean)
    with pytest.raises(JudgeMixError):
        bind_output_root(root, full)
    # Roots marked before the lean context existed belong to full-context judges.
    legacy = tmp_path / "legacy_browse_root"
    legacy.mkdir()
    (legacy / "judge_transport.json").write_text(json.dumps(
        {"transport": "codex-cli", "judge_model": "gpt-6.1-terra", "codex_source": "browse"}))
    bind_output_root(legacy, judge_identity_of([("codex-cli", "gpt-6.1-terra")], context="full"))
    with pytest.raises(JudgeMixError):
        bind_output_root(legacy, lean)
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra", "CH1_CODEX_CONTEXT": "full",
           "CH2_TRANSPORT": "codex-cli", "CH2_MODEL": "gpt-6.1-terra"}
    with pytest.raises(JudgeMixError):
        judge_identity(env, ["CH1", "CH2"])
    assert judge_identity(env, ["CH2"])["codex_context"] == "lean"


def test_a_channel_can_keep_the_full_codex_context(fake_codex):
    env = {"CH1_TRANSPORT": "codex-cli", "CH1_MODEL": "gpt-6.1-terra", "CH1_CODEX_BIN": str(fake_codex.binary)}
    assert make_channel_llm_caller(env, "CH1", api_concurrency=2)._codex_context == "lean"
    env["CH1_CODEX_CONTEXT"] = "full"
    assert make_channel_llm_caller(env, "CH1", api_concurrency=2)._codex_context == "full"
    env["CH1_CODEX_CONTEXT"] = "tiny"
    with pytest.raises(ValueError):
        make_channel_llm_caller(env, "CH1", api_concurrency=2)
