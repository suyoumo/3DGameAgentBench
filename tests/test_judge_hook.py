import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.deprecated import judge

HTML_URL = "http://local.test/index.html"
CRITERIA = [{"id": "C1", "description": "Player moves right when pressing D"}]


class FakeAgent:
    returncode = None

    def __init__(self, cwd: Path):
        self.cwd = cwd

    async def communicate(self):
        criteria = json.loads((self.cwd / "criteria.json").read_text(encoding="utf-8"))
        verdict = [{"criterion_id": c["id"], "passed": True, "confidence": 0.9, "reasoning": "seen"}
                   for c in criteria]
        (self.cwd / "verdict.json").write_text(json.dumps(verdict), encoding="utf-8")
        self.returncode = 0
        return b"done", b""


def fakes(monkeypatch, order):
    spawns = []
    browser = SimpleNamespace(
        stdout=SimpleNamespace(readline=AsyncMock(return_value=b'{"status":"server_started","port":1234}\n')),
        stderr=SimpleNamespace(readline=AsyncMock(return_value=b"")), returncode=None)

    async def spawn(*argv, **kwargs):
        cwd = Path(kwargs["cwd"])
        spawns.append({"argv": argv, "cwd": cwd, "env": dict(kwargs["env"])})
        if "browser_tool.py" in argv:
            order.append("browser")
            (cwd / ".browser_port").write_text("1234", encoding="utf-8")
            return browser
        order.append("agent")
        return FakeAgent(cwd)

    cleanup = AsyncMock()
    monkeypatch.setattr(judge.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(judge, "_collect_evidence", AsyncMock(return_value={}))
    monkeypatch.setattr(judge, "_run_deterministic_fusion", AsyncMock(return_value={}))
    monkeypatch.setattr(judge, "_cleanup_browser", cleanup)
    return spawns, browser, cleanup


def run_judge(root: Path, **extra):
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text("<canvas></canvas>", encoding="utf-8")
    return asyncio.run(judge.judge_run(
        HTML_URL, CRITERIA, "test", "run", root / "screenshots", root / "index.html",
        judge_harness_id="codex+gpt-5.6-sol", record_video=False, **extra))


def tree(directory: Path):
    return {path.relative_to(directory).as_posix(): path.read_bytes()
            for path in sorted(directory.rglob("*")) if path.is_file()}


def test_agent_hooks_are_keyword_only_none():
    parameters = inspect.signature(judge.judge_run).parameters
    for name in ("before_agent", "after_agent"):
        hook = parameters[name]
        assert hook.kind is inspect.Parameter.KEYWORD_ONLY
        assert hook.default is None
    assert list(parameters)[-2:] == ["before_agent", "after_agent"]


def test_none_hook_is_identical(tmp_path, monkeypatch):
    runs = []
    for name, extra in (("a", {}), ("b", {"before_agent": None, "after_agent": None})):
        root = tmp_path / name
        spawns, _, _ = fakes(monkeypatch, [])
        rows = run_judge(root, **extra)
        calls = [(call["argv"], call["cwd"].relative_to(root), call["env"]) for call in spawns]
        runs.append((calls, tree(root / "judge_run"), rows))
    assert runs[0] == runs[1]
    assert len(runs[0][0]) == 2


def test_deterministic_fusion_can_be_disabled(tmp_path, monkeypatch):
    fakes(monkeypatch, [])
    run_judge(tmp_path / "default")
    judge._run_deterministic_fusion.assert_awaited_once()

    fakes(monkeypatch, [])
    run_judge(tmp_path / "disabled", enable_deterministic_fusion=False)
    judge._run_deterministic_fusion.assert_not_awaited()


def test_evidence_brief_marks_only_checkpoint_baseline_scope():
    baseline = judge._build_evidence_brief(
        {}, evidence_scope="fresh_load_baseline_before_checkpoint:boss")
    fresh = judge._build_evidence_brief({}, evidence_scope="fresh_load")

    assert baseline.startswith("EVIDENCE SCOPE:")
    assert "fresh-load scene_info and screenshots" in baseline
    assert "before the checkpoint jump" in baseline
    assert "must not be used as post-checkpoint visual, interaction, liveness, or timing evidence" in baseline
    assert not fresh.startswith("EVIDENCE SCOPE:")
    assert "checkpoint jump" not in fresh


def test_hook_runs_after_browser_and_before_agent(tmp_path, monkeypatch):
    order = []
    spawns, _, _ = fakes(monkeypatch, order)
    judge_dir = tmp_path / "judge_run"

    async def step(info):
        assert (judge_dir / ".browser_port").exists()
        order.append("hook")

    hook = AsyncMock(side_effect=step)
    rows = run_judge(tmp_path, before_agent=hook)
    assert order == ["browser", "hook", "agent"]
    assert len(spawns) == 2
    hook.assert_awaited_once_with({"judge_dir": judge_dir, "html_url": HTML_URL})
    assert [(r["criterion_id"], r["passed"]) for r in rows] == [("C1", True)]


@pytest.mark.parametrize("error", [RuntimeError("jump failed"), asyncio.CancelledError()])
def test_hook_failure_cleans_up_and_never_starts_agent(tmp_path, monkeypatch, error):
    order = []
    spawns, browser, cleanup = fakes(monkeypatch, order)
    hook = AsyncMock(side_effect=error)
    with pytest.raises(type(error)) as raised:
        run_judge(tmp_path, before_agent=hook)
    if not isinstance(error, asyncio.CancelledError):
        assert raised.value is error
    cleanup.assert_awaited_once_with(browser, tmp_path / "judge_run")
    assert len(spawns) == 1
    assert order == ["browser"]


def test_after_agent_runs_after_agent_and_before_cleanup(tmp_path, monkeypatch):
    order = []
    _, _, cleanup = fakes(monkeypatch, order)
    cleanup.side_effect = lambda *args: order.append("cleanup")
    judge_dir = tmp_path / "judge_run"

    async def step(info):
        assert (judge_dir / "verdict.json").exists()
        order.append("after")

    hook = AsyncMock(side_effect=step)
    rows = run_judge(tmp_path, after_agent=hook)
    assert order == ["browser", "agent", "after", "cleanup"]
    hook.assert_awaited_once_with({"judge_dir": judge_dir, "html_url": HTML_URL})
    assert rows[0]["passed"] is True


def test_after_agent_failure_cleans_up_and_discards_verdict(tmp_path, monkeypatch):
    order = []
    spawns, browser, cleanup = fakes(monkeypatch, order)
    hook = AsyncMock(side_effect=RuntimeError("resume failed"))
    with pytest.raises(RuntimeError, match="resume failed"):
        run_judge(tmp_path, after_agent=hook)
    cleanup.assert_awaited_once_with(browser, tmp_path / "judge_run")
    assert len(spawns) == 2
    assert order == ["browser", "agent"]
