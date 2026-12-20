"""Offline tests for scripts/hardbench_release/codex_eval/run_codex_eval.py (no Codex call, no browser)."""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_codex_eval", ROOT / "scripts/hardbench_release/codex_eval/run_codex_eval.py")
rce = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rce)


def manifest(tmp_path: Path) -> Path:
    rows = []
    for task, n, final in (("T003", 2, 9), ("U007", 3, 6)):
        for i in range(n):
            rows.append({"task_id": task, "atom_id": f"{task}.cp{final}.H01.a0{i}", "final_round": final,
                         "frozen_irt_beta": 0.1 * i, "frozen_scheme_weight": 1.0 + i, "irt_calibration_reg": 0.5})
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(rows))
    return path


def write_result(path: Path, task: str, atom: str, status: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "result.json").write_text(json.dumps({
        "task_id": task, "atom_id": atom, "status": status, "model": "m1",
        "slots": [dict(slot=i, status=status, confidence="high", evidence_complete=True,
                       precondition_verified=True, reasoning="observed") for i in (1, 2)]}))


@pytest.mark.parametrize("name,expected", [
    ("T003", "T003"), ("T3_817_3_breakfast", "T003"), ("T100_825_100_steppe_strider_3d", "T100"),
    ("u_7_alpine_flight", "U007"), ("U032", "U032"), ("README", None), ("assets", None),
])
def test_task_id_of_accepts_package_folder_names(name, expected):
    assert rce.task_id_of(name) == expected


def test_prepare_builds_the_layout_the_evaluator_discovers(tmp_path):
    src = tmp_path / "flat"
    for name in ("T3_817_3_breakfast", "u_7_alpine_flight_simulator"):
        (src / name / "vendor").mkdir(parents=True)
        (src / name / "index.html").write_text(f"<html>{name}</html>")
    (src / "notes").mkdir()
    runs = tmp_path / "runs"
    args = SimpleNamespace(src=str(src), runs_root=str(runs), model="m1", manifest=str(manifest(tmp_path)))
    assert rce.cmd_prepare(args) == 0
    game = runs / "m1" / "T003" / "builds" / "001-m1" / "checkpoints" / "cp9" / "game"
    assert (game / "index.html").read_text() == "<html>T3_817_3_breakfast</html>" and (game / "vendor").is_dir()
    found = rce.discover(runs, "m1")
    assert set(found) == {"T003", "U007"} and found["U007"].endswith("checkpoints/cp6/game/index.html")
    assert rce.cmd_prepare(args) == 2  # never overwrites an existing game


def test_verdict_is_stage1_then_stage2_then_unknown(tmp_path):
    job, rows = tmp_path / "job", [{"atom_id": a} for a in ("A", "B", "C", "D")]
    s1 = job / "m1" / "stage1_route_a_v5" / "m1" / "T003" / "atoms"
    write_result(s1 / "A", "T003", "A", "PASS")
    write_result(s1 / "B", "T003", "B", "UNKNOWN")
    write_result(s1 / "C", "T003", "C", "UNKNOWN")
    s2 = job / "m1" / "stage2_hybrid_v2" / "m1" / "T003"
    write_result(s2 / "A", "T003", "A", "FAIL")  # Stage 1 decided: Stage 2 does not override
    write_result(s2 / "B", "T003", "B", "FAIL")
    write_result(s2 / "C", "T003", "C", "UNKNOWN")
    write_result(s2 / "X", "T999", "D", "PASS")  # another task's result is ignored
    assert rce.job_verdicts(job, "m1", "T003", rows) == {"A": "PASS", "B": "FAIL", "C": "UNKNOWN", "D": "UNKNOWN"}


def test_run_one_marks_done_and_sets_aside_an_interrupted_attempt(tmp_path, monkeypatch):
    man = manifest(tmp_path)
    fake = tmp_path / "fake_runner.py"
    fake.write_text(
        "import json, os, sys, pathlib\n"
        "out = pathlib.Path(os.environ['HARDBENCH_OUT_12M']); task = sys.argv[sys.argv.index('--tasks') + 1]\n"
        "assert (out / 'eval_monitor' / 'concurrency_config.json').is_file()\n"
        "assert 'OPENAI_API_KEY' not in os.environ\n"
        "d = out / 'm1' / 'stage1_route_a_v5' / 'm1' / task / 'atoms' / 'a'; d.mkdir(parents=True)\n"
        "(d / 'result.json').write_text(json.dumps({'task_id': task, 'atom_id': task + '.cp9.H01.a00', 'status': 'PASS', 'model': 'm1', 'slots': [dict(slot=i, status='PASS', confidence='high', evidence_complete=True, precondition_verified=True, reasoning='ok') for i in (1,2)]}))\n"
        "for i, (st, prompt) in enumerate((('completed', 'a'), ('failed', 'b'), ('completed', 'b'), ('timeout', 'c'))):\n"
        "    c = out / '_codex_calls' / 'CH1' / f'{i:06d}'; c.mkdir(parents=True)\n"
        "    (c / 'result.json').write_text(json.dumps({'status': st}))\n"
        "    (c / 'request.json').write_text(json.dumps({'prompt_sha256': prompt}))\n"
        "print('MANAGED EVAL DONE job in 1.0s')\n")
    monkeypatch.setattr(rce, "RUNNER", fake)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    out = tmp_path / "out"
    args = SimpleNamespace(model="m1", out=str(out), manifest=str(man), runs_root=str(tmp_path / "runs"))
    stale = out / "m1" / "jobs" / "T003"
    stale.mkdir(parents=True)
    (stale / "half.txt").write_text("interrupted")
    rec = rce.run_one(args, "T003", tmp_path / "ch.env")
    assert rec["verdicts"] == {"PASS": 1, "FAIL": 0, "UNKNOWN": 1}
    # prompt b failed once and then succeeded (harmless); prompt c never got an answer
    assert (rec["codex_calls"], rec["codex_call_errors"], rec["codex_prompts_unanswered"]) == (4, 2, 1)
    assert rce.job_state(out / "m1" / "jobs" / "T003") == "done"
    old = list((out / "m1" / "_old_attempts").iterdir())
    assert len(old) == 1 and (old[0] / "half.txt").is_file()


def test_run_one_without_the_done_line_is_failed(tmp_path, monkeypatch):
    fake = tmp_path / "fake_runner.py"
    fake.write_text("import sys; print('crashed'); sys.exit(3)\n")
    monkeypatch.setattr(rce, "RUNNER", fake)
    args = SimpleNamespace(model="m1", out=str(tmp_path / "out"), manifest=str(manifest(tmp_path)), runs_root=str(tmp_path))
    rec = rce.run_one(args, "U007", tmp_path / "ch.env")
    assert rec["returncode"] == 3 and "verdicts" not in rec
    assert rce.job_state(tmp_path / "out" / "m1" / "jobs" / "U007") == "failed"


def test_summary_scores_with_the_official_scorer_and_skips_missing_tasks(tmp_path):
    man = manifest(tmp_path)
    out = tmp_path / "out"
    job = out / "m1" / "jobs" / "U007"
    s1 = job / "m1" / "stage1_route_a_v5" / "m1" / "U007" / "atoms"
    write_result(s1 / "0", "U007", "U007.cp6.H01.a00", "PASS")
    write_result(s1 / "1", "U007", "U007.cp6.H01.a01", "FAIL")
    (job / "DONE.json").write_text("{}")
    args = SimpleNamespace(model="m1", out=str(out), manifest=str(man), judge="gpt-6.1-terra")
    assert rce.cmd_summary(args) == 0
    s = json.loads((out / "m1" / "summary.json").read_text())
    assert s["tasks_done"] == 1 and s["tasks_missing"] == ["T003"]
    assert (s["atoms"], s["PASS"], s["FAIL"], s["UNKNOWN"]) == (3, 1, 1, 1)
    sys.path.insert(0, str(ROOT / "scripts/hardbench_release"))
    from score_model_irt_dw2 import score_from_frozen
    rows = json.loads(man.read_text())
    ref = score_from_frozen(rows, ["SKIP_MISSING_TASK"] * 2 + ["PASS", "FAIL", "UNKNOWN"])
    assert s["irt_dw2_pct"] == round(ref["irt_dw2_pct"], 2) and s["decided_pct"] == round(ref["decided_pct"], 2)
    assert "IRT-DW2" in (out / "m1" / "SUMMARY.md").read_text()


def test_selected_tasks_keeps_manifest_order_and_filters(tmp_path):
    rows = json.loads(manifest(tmp_path).read_text())
    assert rce.selected_tasks(SimpleNamespace(tasks="all"), rows) == ["U007", "T003"]  # most atoms first
    assert rce.selected_tasks(SimpleNamespace(tasks="T003, X999"), rows) == ["T003"]


def test_run_one_stopped_by_the_user_stays_interrupted_not_failed(tmp_path, monkeypatch):
    fake = tmp_path / "fake_runner.py"
    fake.write_text("import sys; sys.exit(-15)\n")
    monkeypatch.setattr(rce, "RUNNER", fake)
    monkeypatch.setattr(rce, "STOPPING", rce.threading.Event())
    rce.STOPPING.set()
    args = SimpleNamespace(model="m1", out=str(tmp_path / "out"), manifest=str(manifest(tmp_path)), runs_root=str(tmp_path))
    rec = rce.run_one(args, "U007", tmp_path / "ch.env")
    assert rec.get("interrupted") is True
    assert rce.job_state(tmp_path / "out" / "m1" / "jobs" / "U007") == "partial"  # redone by the next run


def test_stop_tree_kills_grandchildren_even_in_their_own_session(tmp_path):
    import os
    import subprocess
    import time
    pidfile = tmp_path / "grandchild.pid"
    # parent -> child -> grandchild; the grandchild starts its own session like `codex exec` does
    code = ("import subprocess, sys, time\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
            f"open({str(pidfile)!r}, 'w').write(str(g.pid))\n"
            "time.sleep(120)\n")
    parent = subprocess.Popen([sys.executable, "-c",
                               f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {code!r}]); time.sleep(120)"])
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            time.sleep(0.1)
        grandchild = int(pidfile.read_text())
        assert grandchild in rce.descendants(parent.pid)
        assert rce.stop_tree(parent.pid, grace=5) == 2
        for _ in range(50):
            if not rce._alive(grandchild):
                break
            time.sleep(0.1)
        assert not rce._alive(grandchild)
        assert parent.poll() is None  # only the processes below the root are stopped
    finally:
        parent.kill()
        parent.wait()
        try:
            os.kill(int(pidfile.read_text()), 9)
        except (OSError, ValueError):
            pass


def test_every_subcommand_accepts_the_same_options(tmp_path, monkeypatch):
    seen = {}
    for name in ("prepare", "check", "run", "status", "summary"):
        monkeypatch.setattr(rce, f"cmd_{name}", lambda args, n=name: seen.setdefault(n, args) and 0)
    shared = ["--model", "m1", "--manifest", "m.json", "--runs-root", "r", "--out", "o", "--entries-lock", "e.json",
              "--codex-bin", "codex", "--workers", "4"]
    for name in ("check", "run", "status", "summary"):
        assert rce.main([name, *shared]) == 0
    assert rce.main(["prepare", *shared, "--src", "flat"]) == 0
    assert set(seen) == {"prepare", "check", "run", "status", "summary"}
    assert seen["status"].out == "o" and seen["run"].workers == 4
    with pytest.raises(SystemExit):
        rce.main(["run", "--model", "m1", "--manifest", "m.json", "--out", "o"])  # --runs-root is required for run


def test_locked_requirements_file_parses_and_has_no_pillow():
    pins = rce.locked_requirements()
    assert pins["playwright"] == "1.65.2" and "pillow" not in pins
    assert not rce.LOCAL_PACKAGES & set(pins)  # the repo's own packages are installed as editables, not pinned


def test_env_differences_reports_version_missing_and_extra_packages():
    locked = {"playwright": "1.65.2", "httpx": "0.28.1", "pyyaml": "6.0.3"}
    same = {"playwright": "1.65.2", "httpx": "0.28.1", "pyyaml": "6.0.3", "threejs-arena": "0.1.0"}
    assert rce.env_differences(same, locked) == []
    diffs = rce.env_differences({"playwright": "1.61.0", "httpx": "0.28.1", "pillow": "12.0.0"}, locked)
    assert diffs == ["playwright 1.61.0 (locked 1.65.2)", "pyyaml missing (locked 6.0.3)",
                     "pillow 12.0.0 is installed but not in the locked list"]
    assert rce._norm("Typing_Extensions") == "typing-extensions"


def test_summary_keeps_atoms_apart_when_two_tasks_share_an_atom_id(tmp_path):
    # The real manifest has 6 atom_ids (H01.A1 ...) that occur in several tasks.
    rows = [{"task_id": t, "atom_id": "H01.A1", "final_round": 3, "frozen_irt_beta": b, "frozen_scheme_weight": w,
             "irt_calibration_reg": 0.5} for t, b, w in (("T086", 0.2, 1.0), ("T122", -0.4, 2.0))]
    man = tmp_path / "manifest.json"
    man.write_text(json.dumps(rows))
    out = tmp_path / "out"
    for task, status in (("T086", "PASS"), ("T122", "FAIL")):
        job = out / "m1" / "jobs" / task
        write_result(job / "m1" / "stage1_route_a_v5" / "m1" / task / "atoms" / "a", task, "H01.A1", status)
        (job / "DONE.json").write_text("{}")
    assert rce.cmd_summary(SimpleNamespace(model="m1", out=str(out), manifest=str(man), judge="j")) == 0
    s = json.loads((out / "m1" / "summary.json").read_text())
    assert (s["atoms"], s["PASS"], s["FAIL"]) == (2, 1, 1)
    from score_model_irt_dw2 import score_from_frozen
    assert s["irt_dw2_pct"] == round(score_from_frozen(rows, ["PASS", "FAIL"])["irt_dw2_pct"], 2)
    v = json.loads((out / "m1" / "verdicts.json").read_text())
    assert v == {"T086": {"H01.A1": "PASS"}, "T122": {"H01.A1": "FAIL"}}
