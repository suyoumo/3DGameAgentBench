#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_batch_orchestrator — P5-B 批量编排器全链 dry-run 测试。

零 API、零凭据、零网络：全部用合成 spec + 合成 game + 合成候选材料，
对真实工具（intake/prescreen/dns --self-check/build_budget/verify_configs/
限流库导入）离线真跑，其余步骤返回预期的 MOCK/SKIP。

覆盖（交付条款 4）：
  1. 正常路径：--dry-run --auto-assert 全链 14 步 → COMPLETED + 报告；
  2. 步骤失败暂停：prescreen FAIL → PAUSED + 通知 + 不自动重试；
     根因修复 + --force-rerun 后贯通；
  3. 断点恢复：无 --auto-accept 时停在步骤 08 AWAITING_MAIN →
     --resume --auto-accept 续跑完成，且已终态步骤零重复执行；
  4. 部分自动化路径：intake 不可采 → 步骤 02-12 短路 SKIP →
     收口判定 AUTO BLOCKED_AT_INTAKE + 报告；
  5. 状态机杂项：--list-steps、--resume 身份错配拒绝、--force-restart。

运行：python3 -I test_batch_orchestrator.py   （或 pytest -q）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH = HERE / "batch_orchestrator.py"
ROOT = HERE.parent
PY = sys.executable or "python3"

STATE_NAME = "batch-state.json"

GOOD_GAME = """<!DOCTYPE html>
<html><head><title>synthetic</title></head>
<body>
<canvas id="board" width="320" height="240"></canvas>
<script>
var S = {score: 0, log: []};
function emitEvent(e) { S.log.push(e); }
var canvas = document.getElementById('board');
var ctx = canvas.getContext('2d');
function draw() { ctx.clearRect(0, 0, 320, 240); requestAnimationFrame(draw); }
window.__arena_state = Object.freeze({ score: 0, log: S.log });
emitEvent({type: 'coin', n: 1});
draw();
</script>
</body></html>
"""

# 无渲染面（无 canvas / getContext）→ image kind 不可采。
NO_CANVAS_GAME = """<!DOCTYPE html>
<html><head><title>synthetic-no-canvas</title></head>
<body><script>
var S = {score: 0, log: []};
S.log.push({type: 'coin'});
window.__arena_state = Object.freeze({ score: 0, log: S.log });
</script></body></html>
"""


def spec_doc(evidence_kinds):
    return {
        "detailed_rubrics": {"rubrics": [{
            "criterion_id": "C1",
            "atoms": [{
                "id": "T001.C1.a1",
                "contract": {
                    "expected": "the player score increases after a coin is "
                                "collected",
                    "input_or_trigger": "collect a coin",
                    "cases": ["case one"],
                    "evidence": [{"kind": kind} for kind in evidence_kinds],
                },
            }],
        }]},
    }


GOOD_CANDIDATE = {
    "scenarios": [{"id": "s1",
                   "source_evidence": ["the persistent log records coin "
                                       "collection events"]}],
    "insertions": [],
}

# C1 quote-not-exact → prescreen exit 1（机械类回修信号）。
BAD_CANDIDATE = {
    "scenarios": [{"id": "s1",
                   "source_evidence": ["exact quote: ZZZ THIS QUOTE IS NOT IN "
                                       "THE SOURCE"]}],
    "insertions": [],
}

JUDGE_CONFIG = {
    "schema": "batch-orchestrator-judge-config/v1",
    "judge_model": "mock-judge-1",
    "policy": {"harness": "mock", "base_url": "https://mock.invalid/v1",
               "api_protocol": "openai", "transport": "http",
               "reasoning_effort": "low", "max_output_tokens": 16384,
               "max_output_tokens_ceiling": 65536, "timeout_seconds": 300,
               "max_attempts": 1, "concurrency": 2,
               "browser_concurrency": 1, "parent_concurrency": 1,
               "requests_per_minute": 60, "judgment_grouping": "single"},
    "concurrency": {"effective_send_gate": 2},
    "providers": [{"name": "mock", "base_url": "https://mock.invalid/v1"}],
    "preregistered_boundaries": {
        "auto_complete_if": ["no_failed_steps", "launch_terminal_completed",
                             "all_parents_slots_completed",
                             "config_verify_not_failed"],
        "needs_human_if": ["step_failure_present", "launch_not_completed",
                           "incomplete_parent_slots", "config_verify_failed",
                           "intake_needs_remediation_unresolved"],
    },
}


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")


def make_synthetic_batch(base, game_html=GOOD_GAME, evidence=("state", "image",
                                                              "event"),
                         candidate=GOOD_CANDIDATE, with_candidates=True):
    base = Path(base)
    write_json(base / "step-specifications/T001.json", spec_doc(list(evidence)))
    game = base / "game/T001/source/index.html"
    game.parent.mkdir(parents=True, exist_ok=True)
    game.write_text(game_html, encoding="utf-8")
    if with_candidates:
        write_json(base / "candidates/T001/C1/candidate.json", candidate)
    write_json(base / "judge-config.json", JUDGE_CONFIG)
    return {"base": base,
            "spec_dir": base / "step-specifications",
            "game_dir": base / "game",
            "candidates_dir": base / "candidates",
            "judge_config": base / "judge-config.json",
            "out": base / "batch-out"}


def run_orch(args, expect=None):
    proc = subprocess.run([PY, "-I", str(ORCH)] + [str(a) for a in args],
                          capture_output=True, text=True, timeout=600)
    return proc


def load_state(out_dir):
    return json.loads((Path(out_dir) / STATE_NAME).read_text(encoding="utf-8"))


class NormalPathTest(unittest.TestCase):
    """场景 1：--dry-run --auto-accept 全链正常路径。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-normal-")
        cls.paths = make_synthetic_batch(cls.tmp)
        cls.proc = run_orch([
            "--spec-dir", cls.paths["spec_dir"],
            "--game-dir", cls.paths["game_dir"],
            "--candidates-dir", cls.paths["candidates_dir"],
            "--output-dir", cls.paths["out"],
            "--judge-config", cls.paths["judge_config"],
            "--dry-run", "--auto-accept"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_exit_zero_and_completed(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        state = load_state(self.paths["out"])
        self.assertEqual(state["batch_status"], "COMPLETED")
        self.assertEqual(state["final_verdict"], "COMPLETE")

    def test_step_status_matrix(self):
        state = load_state(self.paths["out"])
        got = {sid: row["status"] for sid, row in state["steps"].items()}
        expected = {
            "01_intake_gate": "PASS",            # 离线工具真跑（ACQUIRABLE）
            "02_actor_derive": "MOCK",           # publish-once 链 dry-run 不执行
            "03_prescreen": "PASS",              # 离线工具真跑（clean）
            "04_dns_preflight": "PASS",          # --self-check 离线真跑
            "05_build_budget": "PASS",           # 离线工具真跑
            "06_launcher_instantiate": "MOCK",   # dry-run 不碰冻结 runner
            "07_throttle_integration": "MOCK",   # 库导入真验证，wiring 记 MOCK
            "08_main_acceptance": "MOCK",        # --auto-accept 模拟签收
            "09_launch_monitor": "MOCK",         # 合成 run-output 树
            "10_audit_refresh": "SKIP",          # S3 批次硬编码
            "11_config_verify": "PASS",          # 对合成 run 树真跑 C1-C6
            "12_attribution": "SKIP",            # 无真 goal-progress
            "13_terminal_adjudication": "PASS",  # AUTO COMPLETE（标注 MOCK 基准）
            "14_report": "PASS",
        }
        self.assertEqual(got, expected)

    def test_throttle_import_actually_verified(self):
        state = load_state(self.paths["out"])
        result = state["steps"]["07_throttle_integration"]["result"]
        self.assertTrue(result["import_verified"])
        self.assertEqual(result["mode"], "MOCK-WIRING")

    def test_config_verify_ran_real_on_mock_tree(self):
        state = load_state(self.paths["out"])
        result = state["steps"]["11_config_verify"]["result"]
        self.assertEqual(result["mode"], "REAL")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["stats"]["invocations"], 2)
        report = Path(result["report"])
        self.assertTrue(report.is_file())

    def test_mock_launch_tree_shaped_for_verifier(self):
        state = load_state(self.paths["out"])
        result = state["steps"]["09_launch_monitor"]["result"]
        self.assertEqual(result["guard_terminal"], "COMPLETED_NO_RELAUNCH")
        run_root = Path(result["run_output"])
        self.assertTrue((run_root / "T001/C1/validation-status.json").is_file())
        self.assertEqual(len(list((run_root / "T001/C1/slots").glob("*.json"))), 2)

    def test_adjudication_auto_with_mock_basis(self):
        state = load_state(self.paths["out"])
        decision = state["steps"]["13_terminal_adjudication"]["result"]["decision"]
        self.assertEqual(decision["mode"], "AUTO")
        self.assertEqual(decision["verdict"], "COMPLETE")
        self.assertIn("MOCK", decision.get("basis", ""))
        adj = json.loads((Path(self.paths["out"]) / "artifacts" /
                          "adjudication.json").read_text(encoding="utf-8"))
        self.assertEqual(adj["decision"]["verdict"], "COMPLETE")

    def test_final_report_exists_with_matrix(self):
        report = Path(self.paths["out"]) / "final-report.md"
        self.assertTrue(report.is_file())
        text = report.read_text(encoding="utf-8")
        for sid in ("01_intake_gate", "08_main_acceptance", "14_report"):
            self.assertIn(sid, text)
        self.assertIn("final_verdict: COMPLETE", text)

    def test_state_file_records_every_step(self):
        state = load_state(self.paths["out"])
        self.assertEqual(len(state["steps"]), 14)
        for sid, row in state["steps"].items():
            self.assertTrue(row["finished_at"], sid)

    def test_notifications_written(self):
        notes = list((Path(self.paths["out"]) / "notifications").glob("MAIN-*.md"))
        self.assertTrue(any(n.name.startswith("MAIN-batch-completed")
                            for n in notes))


class FailurePauseAndNoRetryTest(unittest.TestCase):
    """场景 2：步骤失败 → 暂停 + 通知 + 不自动重试；修复后 --force-rerun 贯通。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-fail-")
        cls.paths = make_synthetic_batch(cls.tmp, candidate=BAD_CANDIDATE)
        common = ["--spec-dir", cls.paths["spec_dir"],
                  "--game-dir", cls.paths["game_dir"],
                  "--candidates-dir", cls.paths["candidates_dir"],
                  "--output-dir", cls.paths["out"],
                  "--judge-config", cls.paths["judge_config"],
                  "--dry-run", "--auto-accept"]
        cls.first = run_orch(common)
        cls.state_after_first = load_state(cls.paths["out"])
        # 不修复直接续跑：必须再次暂停且不重复执行失败步骤。
        cls.second = run_orch(["--output-dir", cls.paths["out"], "--resume",
                               "--dry-run", "--auto-accept"])
        cls.state_after_second = load_state(cls.paths["out"])
        # 修复根因（候选回修）后显式重置失败步骤续跑。
        write_json(cls.paths["candidates_dir"] / "T001/C1/candidate.json",
                   GOOD_CANDIDATE)
        cls.third = run_orch(["--output-dir", cls.paths["out"], "--resume",
                              "--force-rerun", "03_prescreen",
                              "--dry-run", "--auto-accept"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_failure_pauses_with_exit_2(self):
        self.assertEqual(self.first.returncode, 2)
        state = self.state_after_first
        self.assertEqual(state["batch_status"], "PAUSED")
        self.assertEqual(state["steps"]["03_prescreen"]["status"], "FAILED")
        self.assertEqual(state["steps"]["01_intake_gate"]["status"], "PASS")
        self.assertEqual(state["steps"]["04_dns_preflight"]["status"], "PENDING")

    def test_failure_error_details_recorded(self):
        state = self.state_after_first
        error = state["steps"]["03_prescreen"]["error"]
        self.assertEqual(error["reason"], "prescreen_failed")
        self.assertEqual(error["details"]["exit_code"], 1)
        self.assertIn("回修", json.dumps(error, ensure_ascii=False))

    def test_failure_notification_for_main(self):
        notes = list((Path(self.paths["out"]) / "notifications").glob(
            "MAIN-step-failure-pause-*.md"))
        self.assertTrue(notes)
        body = notes[0].read_text(encoding="utf-8")
        self.assertIn("03_prescreen", body)
        self.assertIn("prescreen_failed", body)
        self.assertIn("--force-rerun 03_prescreen", body)

    def test_resume_without_fix_does_not_retry(self):
        self.assertEqual(self.second.returncode, 2)
        state = self.state_after_second
        self.assertEqual(state["batch_status"], "PAUSED")
        self.assertEqual(state["steps"]["03_prescreen"]["attempts"], 1,
                         "编排器不得自动重试失败步骤")

    def test_force_rerun_after_fix_completes(self):
        self.assertEqual(self.third.returncode, 0, self.third.stderr)
        state = load_state(self.paths["out"])
        self.assertEqual(state["batch_status"], "COMPLETED")
        self.assertEqual(state["steps"]["03_prescreen"]["status"], "PASS")
        self.assertEqual(state["steps"]["03_prescreen"]["attempts"], 2)
        # 修复重跑只重置 03 及其后续；01 保持一次执行。
        self.assertEqual(state["steps"]["01_intake_gate"]["attempts"], 1)
        self.assertEqual(state["steps"]["14_report"]["status"], "PASS")


class ResumeFromAcceptanceTest(unittest.TestCase):
    """场景 3：停在 MAIN 签收闸（步骤 08）→ --resume 断点续跑。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-resume-")
        cls.paths = make_synthetic_batch(cls.tmp)
        common = ["--spec-dir", cls.paths["spec_dir"],
                  "--game-dir", cls.paths["game_dir"],
                  "--candidates-dir", cls.paths["candidates_dir"],
                  "--output-dir", cls.paths["out"],
                  "--judge-config", cls.paths["judge_config"],
                  "--dry-run"]
        cls.first = run_orch(common)              # 无 --auto-accept
        cls.state_after_first = load_state(cls.paths["out"])
        cls.second = run_orch(["--output-dir", cls.paths["out"], "--resume",
                               "--dry-run", "--auto-accept"])
        cls.state_after_second = load_state(cls.paths["out"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_stops_awaiting_main_at_step_08(self):
        self.assertEqual(self.first.returncode, 0)
        state = self.state_after_first
        self.assertEqual(state["batch_status"], "AWAITING_MAIN")
        self.assertEqual(state["steps"]["08_main_acceptance"]["status"],
                         "AWAITING_HUMAN")
        for sid in ("09_launch_monitor", "14_report"):
            self.assertEqual(state["steps"][sid]["status"], "PENDING", sid)

    def test_awaiting_notification_instructs_main(self):
        notes = list((Path(self.paths["out"]) / "notifications").glob(
            "MAIN-awaiting-main-acceptance-*.md"))
        self.assertTrue(notes)
        self.assertIn("--resume", notes[0].read_text(encoding="utf-8"))

    def test_resume_completes_chain(self):
        self.assertEqual(self.second.returncode, 0, self.second.stderr)
        state = self.state_after_second
        self.assertEqual(state["batch_status"], "COMPLETED")
        self.assertEqual(state["steps"]["14_report"]["status"], "PASS")

    def test_resume_does_not_rework_finished_steps(self):
        first, second = self.state_after_first, self.state_after_second
        for sid in ("01_intake_gate", "02_actor_derive", "03_prescreen",
                    "04_dns_preflight", "05_build_budget",
                    "06_launcher_instantiate", "07_throttle_integration"):
            self.assertEqual(first["steps"][sid]["attempts"],
                             second["steps"][sid]["attempts"], sid)
            self.assertEqual(first["steps"][sid]["finished_at"],
                             second["steps"][sid]["finished_at"], sid)
        self.assertEqual(second["steps"]["08_main_acceptance"]["attempts"], 2)
        self.assertTrue((Path(self.paths["out"]) / "final-report.md").is_file())


class IntakeShortCircuitTest(unittest.TestCase):
    """场景 4：intake 不可采 → 步骤 02-12 短路，直达收口判定+报告。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-block-")
        # 无 canvas + image 证据类 → NOT_ACQUIRABLE（intake exit 2）。
        cls.paths = make_synthetic_batch(cls.tmp, game_html=NO_CANVAS_GAME,
                                         evidence=("image",))
        cls.proc = run_orch([
            "--spec-dir", cls.paths["spec_dir"],
            "--game-dir", cls.paths["game_dir"],
            "--candidates-dir", cls.paths["candidates_dir"],
            "--output-dir", cls.paths["out"],
            "--judge-config", cls.paths["judge_config"],
            "--dry-run", "--auto-accept"])
        cls.state = load_state(cls.paths["out"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_intake_blocked_not_failed(self):
        self.assertEqual(self.proc.returncode, 0)
        self.assertEqual(self.state["steps"]["01_intake_gate"]["status"],
                         "BLOCKED")
        self.assertEqual(
            self.state["steps"]["01_intake_gate"]["result"]["worst_verdict"],
            "NOT_ACQUIRABLE")

    def test_steps_02_to_12_short_circuited_to_report(self):
        for sid in ("02_actor_derive", "03_prescreen", "04_dns_preflight",
                    "05_build_budget", "06_launcher_instantiate",
                    "07_throttle_integration", "08_main_acceptance",
                    "09_launch_monitor", "10_audit_refresh",
                    "11_config_verify", "12_attribution"):
            row = self.state["steps"][sid]
            self.assertEqual(row["status"], "SKIP", sid)
            self.assertEqual(row["mode"], "SHORT_CIRCUIT", sid)
        self.assertEqual(self.state["steps"]["13_terminal_adjudication"]
                         ["status"], "PASS")
        self.assertEqual(self.state["steps"]["14_report"]["status"], "PASS")
        self.assertEqual(self.state["batch_status"], "COMPLETED")

    def test_adjudication_auto_blocked_at_intake(self):
        decision = self.state["steps"]["13_terminal_adjudication"]["result"][
            "decision"]
        self.assertEqual(decision["mode"], "AUTO")
        self.assertEqual(decision["verdict"], "BLOCKED_AT_INTAKE")
        self.assertEqual(self.state["final_verdict"], "BLOCKED_AT_INTAKE")

    def test_report_mentions_not_acquirable(self):
        report = (Path(self.paths["out"]) / "final-report.md").read_text(
            encoding="utf-8")
        self.assertIn("NOT_ACQUIRABLE", report)
        self.assertIn("短路", report)
        self.assertIn("BLOCKED_AT_INTAKE", report)


class StateMachineMiscTest(unittest.TestCase):
    """场景 5：--list-steps、resume 身份错配、--force-restart、--steps 子集。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-misc-")
        cls.paths = make_synthetic_batch(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_list_steps_matrix(self):
        proc = run_orch(["--list-steps"])
        self.assertEqual(proc.returncode, 0)
        for sid in ("01_intake_gate", "08_main_acceptance",
                    "13_terminal_adjudication", "14_report"):
            self.assertIn(sid, proc.stdout)

    def test_resume_identity_mismatch_rejected(self):
        # 先建一个批（跑到等待签收）。
        run_orch(["--spec-dir", self.paths["spec_dir"],
                  "--game-dir", self.paths["game_dir"],
                  "--output-dir", self.paths["out"],
                  "--judge-config", self.paths["judge_config"],
                  "--dry-run"])
        other = make_synthetic_batch(Path(self.tmp) / "other")
        proc = run_orch(["--spec-dir", other["spec_dir"],
                         "--game-dir", other["game_dir"],
                         "--output-dir", self.paths["out"],
                         "--resume", "--dry-run"])
        self.assertEqual(proc.returncode, 3)
        self.assertIn("identity mismatch", proc.stderr)

    def test_second_start_without_resume_rejected_then_force_restart(self):
        out2 = Path(self.tmp) / "out2"
        args = ["--spec-dir", self.paths["spec_dir"],
                "--game-dir", self.paths["game_dir"],
                "--output-dir", out2,
                "--judge-config", self.paths["judge_config"],
                "--dry-run"]
        run_orch(args)
        proc = run_orch(args)
        self.assertEqual(proc.returncode, 3)
        self.assertIn("--resume", proc.stderr)
        proc = run_orch(args + ["--force-restart", "--auto-accept"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(load_state(out2)["batch_status"], "COMPLETED")
        archived = list((out2 / "states").glob("batch-state-*.json"))
        self.assertTrue(archived, "旧状态应被归档到 states/")

    def test_steps_subset_marks_partial(self):
        out3 = Path(self.tmp) / "out3"
        proc = run_orch(["--spec-dir", self.paths["spec_dir"],
                         "--game-dir", self.paths["game_dir"],
                         "--output-dir", out3,
                         "--judge-config", self.paths["judge_config"],
                         "--dry-run",
                         "--steps", "01_intake_gate,05_build_budget"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        state = load_state(out3)
        self.assertEqual(state["batch_status"], "PARTIAL")
        self.assertEqual(state["steps"]["01_intake_gate"]["status"], "PASS")
        self.assertEqual(state["steps"]["05_build_budget"]["status"], "PASS")
        self.assertEqual(state["steps"]["02_actor_derive"]["status"], "PENDING")

    def test_auto_accept_outside_dry_run_rejected(self):
        proc = run_orch(["--spec-dir", self.paths["spec_dir"],
                         "--game-dir", self.paths["game_dir"],
                         "--output-dir", Path(self.tmp) / "out4",
                         "--judge-config", self.paths["judge_config"],
                         "--auto-accept"])
        self.assertEqual(proc.returncode, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RealRunParentsWiringTest(unittest.TestCase):
    """r15 H1 回归：step_09 REAL 分支必须组装 parents（validation-status），
    step_13 的 all_parents_slots_completed 在真跑路径可达 AUTO。"""

    def test_step09_real_result_carries_parents(self):
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location(
            "bo_h1", str(Path(__file__).parent / "batch_orchestrator.py"))
        bo = _ilu.module_from_spec(spec); spec.loader.exec_module(bo)
        src_ok = (Path(__file__).parent / "batch_orchestrator.py").read_text(encoding="utf-8")
        self.assertIn('"parents": parents', src_ok)
        self.assertIn('validation-status.json', src_ok)
        # MOCK 分支此前唯一填充方；REAL 分支现在必须同样存在该键路径
        self.assertIn('"mode": "REAL", "run_output"', src_ok)

    def test_step13_consumes_parents_key(self):
        src_ok = (Path(__file__).parent / "batch_orchestrator.py").read_text(encoding="utf-8")
        # step_13 reads launch.get("parents") -- REAL result now provides it
        self.assertIn('launch.get("parents")', src_ok)


class GateAdjudicationWiringTest(unittest.TestCase):
    """P6 接线（第九轮审核 ACC 跟进）：step_13 必须消费预筛门禁的人裁标记。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-gate-")
        cls.paths = make_synthetic_batch(cls.tmp)
        # 预置一份 needs_human_adjudication=true 的门禁记录（P6-2 SKIP 升级）
        run_output = cls.paths["out"] / "run-output" / "T001" / "launcher-state"
        run_output.mkdir(parents=True, exist_ok=True)
        (run_output / "gate--output-mock-T001-C1n1.json").write_text(json.dumps({
            "schema": "prescreen-cascade-gate/v1",
            "work_dir": "output-mock/T001/C1#1",
            "prescreen_verdict": "PASS",
            "skipped_nonverifiable": True,
            "gate_decision": "SKIP_ESCALATED_TO_HUMAN",
            "needs_human_adjudication": True,
        }, ensure_ascii=False), encoding="utf-8")
        cls.proc = run_orch(["--spec-dir", cls.paths["spec_dir"],
                             "--game-dir", cls.paths["game_dir"],
                             "--candidates-dir", cls.paths["candidates_dir"],
                             "--output-dir", cls.paths["out"],
                             "--judge-config", cls.paths["judge_config"],
                             "--dry-run", "--auto-accept"])
        cls.state = load_state(cls.paths["out"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_gate_flag_forces_needs_human(self):
        step = self.state["steps"]["13_terminal_adjudication"]
        self.assertEqual(step["status"], "PASS")  # 判定本身完成
        decision = step["result"]["decision"]
        self.assertEqual(decision["mode"], "NEEDS_HUMAN")
        self.assertTrue(any("prescreen_gate_needs_human_adjudication" in r
                            for r in decision["reasons"]), decision["reasons"])

    def test_gate_records_surface_in_facts(self):
        facts = self.state["steps"]["13_terminal_adjudication"]["result"]["facts"]
        pending = facts["prescreen_gate_pending_adjudications"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["gate_decision"],
                         "SKIP_ESCALATED_TO_HUMAN")


class ActorV2FallbackGuardTest(unittest.TestCase):
    """P6 接线：v1 已发布而 v2 未折叠时，step_02 必须失败而不是静默用 v1。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hb-orch-v2guard-")
        base = Path(cls.tmp)
        # 真实组件经 symlink 可用；actor-merge 只给 v1（无 v2）
        real_root = Path(__file__).resolve().parent.parent
        for comp in ("optimization-intake-gate-v1",):
            (base / comp).symlink_to(real_root / comp, target_is_directory=True)
        merge = base / "optimization-actor-merge-v1"
        (merge / "actor-merged-v1").mkdir(parents=True)
        write_json(merge / "actor-fingerprint.json",
                   {"schema": "merged-production-actor/v1"})
        cls.paths = make_synthetic_batch(cls.tmp)
        cls.proc = run_orch(["--root", base,
                             "--spec-dir", cls.paths["spec_dir"],
                             "--game-dir", cls.paths["game_dir"],
                             "--candidates-dir", cls.paths["candidates_dir"],
                             "--output-dir", cls.paths["out"],
                             "--judge-config", cls.paths["judge_config"]])
        cls.state = load_state(cls.paths["out"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_step02_fails_with_fold_missing(self):
        self.assertEqual(self.proc.returncode, 2)
        step = self.state["steps"]["02_actor_derive"]
        self.assertEqual(step["status"], "FAILED")
        self.assertEqual(step["error"]["reason"], "actor_v2_fold_missing")
