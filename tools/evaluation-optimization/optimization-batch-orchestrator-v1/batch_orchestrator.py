#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""batch_orchestrator — HardBench37 P5-B 批量编排自动化。

把新批次「spec → final report」的 14 步最短路径（v4b 审核 S2-3/附A 的
13 步 + P5-A actor 合成补齐后的第 5 步）串成一条可断点续跑的编排链：

  01 intake_gate          P3-2 optimization-intake-gate-v1/intake_check.py
  02 actor_derive         P5-A optimization-actor-merge-v1（publish-once 五步链）
  03 prescreen            P0-B optimization-candidate-prescreener-v1/prescreen.py
  04 dns_preflight        optimization-build-guard-v1/dns_preflight.py
  05 build_budget         optimization-build-guard-v1/build_budget.py
  06 launcher_instantiate P0-A optimization-launcher-baseline-v1/launch_template.py
  07 throttle_integration P1-B optimization-adaptive-throttle-v1/launcher_integration.py
  08 main_acceptance      生成 MAIN acceptance 模板后暂停等待人工签收
  09 launch_monitor       启动并核验终态；符合条件时只补一次缺评
  10 audit_refresh        audit_goal_progress_v2.py（只写本批诊断）
  11 config_verify        P2-C optimization-config-verifier-v1/verify_configs.py
  12 attribution          P5-D optimization-attribution-ledger-v1/attribution_ledger.py
  13 terminal_adjudication 预注册边界自动判定 / 标记需人工裁决（内置引擎）
  14 report               终态批准后发布，并写 final-report.md（内置）

设计要点（对应交付条款）：

* 状态机与恢复：每步的输入/输出/状态落盘 ``<output-dir>/batch-state.json``
  （原子写），支持 ``--resume`` 从任意步骤断点续跑；``--force-rerun <step>``
  在根因修复后显式重置某步及其后续步骤（编排器**从不自动重试失败步骤**）。
* 异常处理：任何步骤失败 → 状态 PAUSED + 详细原因（stdout/stderr 尾部、
  命令、退出码）落盘 + notifications/ 下写 MAIN 通知，进程退出码 2。
* 零 API 零凭据（--dry-run）：对合成 spec + 合成 game 目录全链演练；
  能离线真实执行的工具（intake/prescreen/dns --self-check/build_budget/
  verify_configs/限流库导入）照常真跑，天然不可离线的步骤（publish-once
  actor 派生、launcher --launch、批次硬编码审计、归因分解）返回预期的
  MOCK / SKIP 结果，并在 result 里记录「真跑时会执行什么」。
* 部分自动化路径：intake 判 NOT_ACQUIRABLE（exit 2）→ 步骤 2-12 短路
  SKIP，直接进入终态收口判定（AUTO: BLOCKED_AT_INTAKE）与报告。

用法（详见 README.md）：

  python3 batch_orchestrator.py --spec-dir step-specifications --game-dir games \\
      --output-dir batch-out --judge-config judge-config.json [--dry-run]
  python3 batch_orchestrator.py --output-dir batch-out --resume [--auto-accept]
  python3 batch_orchestrator.py --output-dir batch-out --resume --force-rerun 03_prescreen

退出码：0 = 受控停止（完成 / 等待回执或 MAIN / 子集跑完）；2 = 步骤失败暂停；
3 = 用法/状态错误。零网络零凭据（--dry-run 及所有 --check/--self-check 路径）。
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

STATE_SCHEMA = "batch-orchestrator-state/v1"
JUDGE_CONFIG_SCHEMA = "batch-orchestrator-judge-config/v1"
STATE_NAME = "batch-state.json"
STATE_LOCK_NAME = ".batch-state.lock"
REPORT_NAME = "final-report.md"
ADJUDICATION_NAME = "adjudication.json"
PUBLICATION_APPROVAL_NAME = "publication-approval.json"

# 步骤终态；AWAITING_HUMAN 是「可重入终态」——每次新 --resume 会话开头
# 重置为 PENDING，让步骤运行器重新检查人工签收物是否已经就位。
TERMINAL = {"PASS", "WARN", "MOCK", "SKIP", "FAILED", "AWAITING_HUMAN", "BLOCKED"}

DEFAULT_PY = sys.executable or "python3"

# ---------------------------------------------------------------- step registry


def step_meta(step_id, title, tool, automation, dry_run_policy, human=False):
    return {"id": step_id, "title": title, "tool": tool,
            "automation": automation, "dry_run_policy": dry_run_policy,
            "human": human}


STEPS = [
    step_meta("01_intake_gate", "入场可行性门禁（逐 atom 可采/需补救/不可采）",
              "optimization-intake-gate-v1/intake_check.py", "AUTO", "real"),
    step_meta("02_actor_derive", "生产 actor 合成（P5-A 合并派生链，publish-once）",
              "optimization-actor-merge-v1/derive_actor.py", "AUTO", "mock"),
    step_meta("03_prescreen", "候选预筛（build 输出静态六检，FAIL 机械类回修）",
              "optimization-candidate-prescreener-v1/prescreen.py", "AUTO", "real"),
    step_meta("04_dns_preflight", "build 前 DNS/端点健康预检（5/15/45 退避/关窗）",
              "optimization-build-guard-v1/dns_preflight.py", "AUTO", "self-check"),
    step_meta("05_build_budget", "build 预算（复杂度分档 tokens/p75 超时/父项上限3）",
              "optimization-build-guard-v1/build_budget.py", "AUTO", "real"),
    step_meta("06_launcher_instantiate", "launcher 实例化（P0-A 模板 + profile）",
              "optimization-launcher-baseline-v1/launch_template.py", "AUTO",
              "mock"),
    step_meta("07_throttle_integration", "限流集成（P1-B AdaptiveSendGate 挂 send gate）",
              "optimization-adaptive-throttle-v1/launcher_integration.py", "AUTO",
              "real-import"),
    step_meta("08_main_acceptance", "MAIN 签收（生成 acceptance 模板并暂停等人工）",
              "launch_template.py --write-acceptance-template", "HUMAN", "mock",
              human=True),
    step_meta("09_launch_monitor", "启动 + 监控（--launch 等待完成，读 guard 终态）",
              "launch_template.py --launch", "AUTO(main-only)", "mock"),
    step_meta("10_audit_refresh", "批次诊断审计（不发布）",
              "audit_goal_progress_v2.py", "AUTO", "skip"),
    step_meta("11_config_verify", "跨 workspace judge 配置核验（C1-C6 六项）",
              "optimization-config-verifier-v1/verify_configs.py", "AUTO", "real"),
    step_meta("12_attribution", "归因分解（真失败率 vs 表观失败率）",
              "optimization-attribution-ledger-v1/attribution_ledger.py", "AUTO",
              "skip"),
    step_meta("13_terminal_adjudication", "终态收口判定（预注册边界自动/转人工）",
              "(builtin adjudication engine)", "AUTO+HUMAN-escape", "real"),
    step_meta("14_report", "批量最终报告（final-report.md）",
              "(builtin report generator)", "AUTO", "real"),
]
STEP_IDS = [s["id"] for s in STEPS]
STEP_BY_ID = {s["id"]: s for s in STEPS}

DEFAULT_BOUNDARIES = {
    "schema": "terminal-adjudication-boundaries/v1",
    "auto_complete_if": ["no_failed_steps",
                         "launch_terminal_completed",
                         "all_parents_slots_completed",
                         "config_verify_passed"],
    "auto_blocked_at_intake_if": ["intake_verdict_not_acquirable"],
    "needs_human_if": ["step_failure_present",
                       "launch_not_completed",
                       "incomplete_parent_slots",
                       "config_verify_failed",
                       "intake_needs_remediation_unresolved"],
}


class StepFailure(Exception):
    """步骤失败：编排器暂停（不自动重试），落盘原因并通知 MAIN。"""

    def __init__(self, reason, details=None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


class UsageError(Exception):
    """用法/状态错误：main() 统一转 stderr + 退出码 3。"""


# ------------------------------------------------------------------ io helpers


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_write_json(path, payload, *, exclusive=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%s" % uuid.uuid4().hex[:8])
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1,
                              allow_nan=False, default=str) + "\n",
                   encoding="utf-8")
    if exclusive:
        try:
            with tmp.open("rb") as stream:
                os.fsync(stream.fileno())
            os.link(tmp, path)
        finally:
            tmp.unlink()
    else:
        os.replace(tmp, path)


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def publication_report_content(field, raw):
    """Ignore only the producer's volatile metadata, not scoring or gate facts."""
    report = json.loads(raw)
    if field == "adjudication":
        report.pop("generated_at", None)
    else:
        for key in ("generated_at", "duration_seconds"):
            report["stats"].pop(key, None)
        for workspace in report.get("workspaces", []):
            workspace.pop("scan_seconds", None)
    return json.dumps(report, sort_keys=True, ensure_ascii=False, allow_nan=False)


def same_publication_report(field, path, raw):
    try:
        if path.is_symlink() or not path.is_file():
            return False
        return publication_report_content(field, path.read_bytes()) == publication_report_content(field, raw)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def all_parent_slots_complete(parents):
    return bool(parents) and all(
        p["status"] == "COMPLETED"
        and type(p.get("planned_slots")) is int and p["planned_slots"] > 0
        and type(p.get("completed_slots")) is int
        and p["completed_slots"] == p["planned_slots"] for p in parents)


def tail(text, limit=4000):
    text = text or ""
    return text if len(text) <= limit else "…%d chars trimmed…\n%s" % (
        len(text) - limit, text[-limit:])


# ------------------------------------------------------------------ tool paths


class Tools:
    def __init__(self, root):
        self.root = Path(root)
        self.intake = self.root / "optimization-intake-gate-v1/intake_check.py"
        self.actor_merge_dir = self.root / "optimization-actor-merge-v1"
        self.prescreen = self.root / "optimization-candidate-prescreener-v1/prescreen.py"
        self.dns_preflight = self.root / "optimization-build-guard-v1/dns_preflight.py"
        self.build_budget = self.root / "optimization-build-guard-v1/build_budget.py"
        self.launch_template = self.root / "optimization-launcher-baseline-v1/launch_template.py"
        self.throttle_dir = self.root / "optimization-adaptive-throttle-v1"
        # Use the checkout's audit code with the frozen corpus data root.
        self.audit = ROOT / \
            "optimization-audit-generalize-v1/audit_goal_progress_v2.py"
        self.actor_v2 = self.actor_merge_dir / "actor-merged-v2"
        self.actor_v2_fingerprint = self.actor_merge_dir / \
            "actor-merged-v2-fingerprint.json"
        self.verify_configs = self.root / "optimization-config-verifier-v1/verify_configs.py"
        self.attribution = self.root / "optimization-attribution-ledger-v1/attribution_ledger.py"

    def existing(self, path, what):
        if not Path(path).is_file():
            raise UsageError("%s not found: %s" % (what, path))
        return Path(path)


# --------------------------------------------------------------------- context


class Orchestrator:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.root).resolve()
        self.tools = Tools(self.root)
        self.spec_dir = Path(args.spec_dir).resolve() if args.spec_dir else None
        self.game_dir = Path(args.game_dir).resolve() if args.game_dir else None
        self.candidates_dir = (Path(args.candidates_dir).resolve()
                               if args.candidates_dir else None)
        self.output_dir = Path(args.output_dir).resolve()
        self.judge_config_path = (Path(args.judge_config).resolve()
                                  if args.judge_config else None)
        self.profile = Path(args.profile).resolve() if args.profile else None
        self.logs_dir = self.output_dir / "logs"
        self.notifications_dir = self.output_dir / "notifications"
        self.artifacts_dir = self.output_dir / "artifacts"
        self.state_path = self.output_dir / STATE_NAME
        self.judge_config = self._load_judge_config()
        self.state = None
        self._checked_profiles = {}

    # ------------------------------------------------------------- judge config

    def _load_judge_config(self):
        if not self.judge_config_path:
            return {}
        cfg = read_json(self.judge_config_path)
        schema = cfg.get("schema")
        if schema and schema != JUDGE_CONFIG_SCHEMA:
            raise UsageError("judge-config schema %r != %r"
                             % (schema, JUDGE_CONFIG_SCHEMA))
        return cfg

    @property
    def judge_model(self):
        return self.judge_config.get("judge_model", "unspecified-judge")

    @property
    def providers(self):
        return self.judge_config.get("providers") or []

    @property
    def effective_send_gate(self):
        conc = self.judge_config.get("concurrency") or {}
        return int(conc.get("effective_send_gate", 4))

    def boundaries(self):
        custom = self.judge_config.get("preregistered_boundaries") or {}
        merged = dict(DEFAULT_BOUNDARIES)
        for key in ("auto_complete_if", "auto_blocked_at_intake_if", "needs_human_if"):
            if key in custom:
                merged[key] = custom[key]
        return merged

    # ------------------------------------------------------------------- state

    def fresh_state(self):
        if not self.spec_dir or not self.game_dir:
            raise UsageError(
                "--spec-dir and --game-dir are required for a new batch "
                "(or pass --resume)")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        state = {
            "schema": STATE_SCHEMA,
            "batch_id": "batch-%s-%s" % (time.strftime("%Y%m%dT%H%M%SZ",
                                                       time.gmtime()),
                                         uuid.uuid4().hex[:6]),
            "created_at": utc_now(), "updated_at": utc_now(),
            "dry_run": bool(self.args.dry_run),
            "paths": {
                "root": str(self.root),
                "spec_dir": str(self.spec_dir),
                "game_dir": str(self.game_dir),
                "candidates_dir": str(self.candidates_dir) if self.candidates_dir else None,
                "judge_config": str(self.judge_config_path) if self.judge_config_path else None,
                "output_dir": str(self.output_dir),
                "profile": str(self.profile) if self.profile else None,
            },
            "judge_model": self.judge_model,
            "batch_status": "RUNNING",
            "short_circuit": None,
            "final_verdict": None,
            "steps": {},
        }
        for meta in STEPS:
            state["steps"][meta["id"]] = {
                "title": meta["title"], "tool": meta["tool"],
                "automation": meta["automation"], "human": meta["human"],
                "status": "PENDING", "attempts": 0,
                "started_at": None, "finished_at": None,
                "duration_seconds": None, "mode": None, "exit_code": None,
                "cmd": None, "artifacts": [], "result": {}, "error": None,
            }
        state["steps"]["09_launch_monitor"]["dispatch_intent_version"] = 1
        return state

    def load_state(self):
        if not self.state_path.is_file():
            raise UsageError("no %s under %s (nothing to resume)"
                             % (STATE_NAME, self.output_dir))
        state = read_json(self.state_path)
        if state.get("schema") != STATE_SCHEMA:
            raise UsageError("%s has unknown schema %r"
                             % (self.state_path, state.get("schema")))
        for key, current in (("root", self.root), ("profile", self.profile),
                             ("judge_config", self.judge_config_path),
                             ("spec_dir", self.spec_dir),
                             ("game_dir", self.game_dir),
                             ("output_dir", self.output_dir)):
            recorded = (state["paths"] or {}).get(key)
            if current is not None and recorded and str(current) != recorded:
                raise UsageError(
                    "--resume identity mismatch on %s: state has %r, "
                    "invocation passed %r (a batch may only be resumed with the "
                    "same inputs)" % (key, recorded, str(current)))
        if bool(self.args.dry_run) != bool(state.get("dry_run")):
            raise UsageError(
                "--resume dry_run mismatch (state=%r, invocation=%r); "
                "a dry-run batch must stay a dry-run batch" % (
                    state.get("dry_run"), bool(self.args.dry_run)))
        self.spec_dir = Path(state["paths"]["spec_dir"])
        self.game_dir = Path(state["paths"]["game_dir"])
        self.candidates_dir = (Path(state["paths"]["candidates_dir"])
                               if state["paths"].get("candidates_dir") else None)
        self.profile = (Path(state["paths"]["profile"])
                        if state["paths"].get("profile") else self.profile)
        if self.profile:
            state["paths"]["profile"] = str(self.profile)
        if self.judge_config_path is None and state["paths"].get("judge_config"):
            self.judge_config_path = Path(state["paths"]["judge_config"])
            self.judge_config = self._load_judge_config()
        return state

    def save_state(self):
        self.state["updated_at"] = utc_now()
        atomic_write_json(self.state_path, self.state)

    # ------------------------------------------------------------- primitives

    def notify(self, event, lines):
        self.notifications_dir.mkdir(parents=True, exist_ok=True)
        name = "MAIN-%s-%s.md" % (event, time.strftime("%Y%m%dT%H%M%SZ",
                                                       time.gmtime()))
        path = self.notifications_dir / name
        body = ["# MAIN 通知：%s" % event,
                "- batch_id: %s" % self.state["batch_id"],
                "- output_dir: %s" % self.output_dir,
                "- dry_run: %s" % self.state["dry_run"],
                "- time: %s" % utc_now(), ""]
        body.extend(lines)
        path.write_text("\n".join(body) + "\n", encoding="utf-8")
        return path

    def run_tool(self, step_id, cmd, cwd, timeout=600, env_extra=None, log_label=None):
        """子进程执行一个工具；stdout/stderr 落 logs/<step>.console.log。

        凭据纪律：编排器自身与一切 dry-run/预检/核验子进程永不携带
        JUDGE_API_KEY（主动剔除）；真跑 launcher 由 _start_launcher 单独启动。
        """
        entry = self.state["steps"][step_id]
        entry["cmd"] = " ".join(str(c) for c in cmd)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        console = self.logs_dir / ("%s.console.log" % (log_label or step_id))
        env = dict(os.environ)
        env.pop("JUDGE_API_KEY", None)
        if env_extra:
            env.update(env_extra)
        started = time.time()
        proc = subprocess.run([str(c) for c in cmd], cwd=str(cwd),
                              capture_output=True, text=True, timeout=timeout,
                              env=env)
        duration = round(time.time() - started, 2)
        with open(console, "a", encoding="utf-8") as fh:
            fh.write("$ cd %s\n$ %s\n[exit %d, %.1fs]\n--- stdout ---\n%s\n"
                     "--- stderr ---\n%s\n" % (
                         cwd, entry["cmd"], proc.returncode, duration,
                         proc.stdout or "", proc.stderr or ""))
        return {"returncode": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or "",
                "duration": duration, "console": str(console)}

    # ---------------------------------------------------------- spec discovery

    def discover_specs(self):
        if not self.spec_dir:
            raise StepFailure("spec_dir_missing",
                              {"spec_dir": str(self.spec_dir)})
        specs = sorted(p for p in self.spec_dir.glob("T*.json") if p.is_file())
        if not specs:
            raise StepFailure("no_task_specs_found",
                              {"spec_dir": str(self.spec_dir),
                               "hint": "expected <spec-dir>/T###.json files"})
        return specs

    def find_game_dir(self, task_id):
        if self.game_dir is None:
            return None
        candidates = [self.game_dir / task_id / "source",
                      self.game_dir / task_id,
                      self.game_dir / "source",
                      self.game_dir]
        for cand in candidates:
            if (cand / "index.html").is_file():
                return cand
        return None

    def discover_candidate_parents(self):
        """candidates 根目录下的 …/T###/C##[#N]（含 candidate.json）。"""
        if not self.candidates_dir or not self.candidates_dir.is_dir():
            return []
        rx_parent = re.compile(r"^[CH]\d+(?:#\d+)?$")
        rx_task = re.compile(r"^T\d{3}$")
        out = []
        for task_dir in sorted(self.candidates_dir.iterdir()):
            if not task_dir.is_dir() or not rx_task.match(task_dir.name):
                continue
            for parent_dir in sorted(task_dir.iterdir()):
                if parent_dir.is_dir() and rx_parent.match(parent_dir.name) \
                        and (parent_dir / "candidate.json").is_file():
                    out.append(parent_dir)
        return out

    # ------------------------------------------------------------- step runners

    def step_01_intake_gate(self, entry):
        specs = self.discover_specs()
        verdicts = {"ACQUIRABLE": 0, "NEEDS_REMEDIATION": 0, "NOT_ACQUIRABLE": 0}
        per_task = []
        for spec in specs:
            task_id = spec.stem
            game = self.find_game_dir(task_id)
            if game is None:
                raise StepFailure(
                    "game_source_missing",
                    {"task": task_id,
                     "hint": "no index.html under --game-dir/%s[/source]" % task_id})
            report = self.artifacts_dir / ("intake-%s.json" % task_id)
            proc = self.run_tool(
                "01_intake_gate",
                [DEFAULT_PY, "-I", str(self.tools.intake),
                 "--spec", str(spec), "--game", str(game),
                 "--json", str(report)],
                cwd=str(self.root))
            code_map = {0: "ACQUIRABLE", 1: "NEEDS_REMEDIATION",
                        2: "NOT_ACQUIRABLE"}
            verdict = code_map.get(proc["returncode"])
            if verdict is None:
                raise StepFailure(
                    "intake_tool_error",
                    {"task": task_id, "exit_code": proc["returncode"],
                     "stderr_tail": tail(proc["stderr"], 2000)})
            verdicts[verdict] += 1
            summary = None
            if report.is_file():
                summary = read_json(report).get("summary")
            per_task.append({"task": task_id, "verdict": verdict,
                             "report": str(report), "summary": summary,
                             "exit_code": proc["returncode"]})
        worst = ("NOT_ACQUIRABLE" if verdicts["NOT_ACQUIRABLE"]
                 else "NEEDS_REMEDIATION" if verdicts["NEEDS_REMEDIATION"]
                 else "ACQUIRABLE")
        entry["artifacts"] = [row["report"] for row in per_task]
        entry["result"] = {"tasks": len(specs), "verdicts": verdicts,
                           "worst_verdict": worst, "per_task": per_task,
                           "mode": "REAL" if not self.state["dry_run"] else
                                   "REAL (offline tool, dry-run batch)"}
        if worst == "NOT_ACQUIRABLE":
            # 部分自动化路径：不可采 → 短路到收口判定+报告（不视为失败）。
            self.state["short_circuit"] = {
                "reason": "intake_not_acquirable",
                "verdicts": verdicts,
                "blocked_tasks": [row["task"] for row in per_task
                                  if row["verdict"] == "NOT_ACQUIRABLE"],
            }
            return "BLOCKED"
        if worst == "NEEDS_REMEDIATION":
            return "WARN"
        return "PASS"

    def step_02_actor_derive(self, entry):
        merge = self.tools.actor_merge_dir
        fingerprint = self.tools.actor_v2_fingerprint
        actor = self.tools.actor_v2
        # r11 R11-02: apply_p6_fold runs at the CHAIN TAIL (after every
        # verification step) so a failed flip/regression chain can never be
        # masked by an already-published v2.
        chain = [["derive_actor.py"], ["apply_patches.py"], ["adapt_flip_suites.py"],
                 ["run_offline_tests.py", "flip-vd"], ["run_offline_tests.py", "flip-pe"],
                 ["run_offline_tests.py", "flip-bc"], ["run_offline_tests.py", "flip-cascade"],
                 ["run_offline_tests.py", "regression-atomic"],
                 ["run_offline_tests.py", "regression-certification"],
                 ["run_offline_tests.py", "report"],
                 ["apply_p6_fold.py"]]
        venv_py = self.root / "actor-evidence-v61/.venv/bin/python"
        py = str(venv_py) if venv_py.is_file() else DEFAULT_PY
        would_run = [["%s -B %s" % (py, " ".join(c))] for c in chain]
        if self.state["dry_run"]:
            record = self.artifacts_dir / "actor-derive.json"
            atomic_write_json(record, {
                "mode": "MOCK", "reason": "publish-once merge chain not executed "
                "in dry-run", "merge_dir": str(merge),
                "already_published_v2": actor.is_dir() and fingerprint.is_file(),
                "would_run": would_run})
            entry["artifacts"] = [str(record)]
            entry["result"] = {"mode": "MOCK", "merge_dir": str(merge),
                               "would_run": would_run}
            return "MOCK"
        if actor.is_dir() and fingerprint.is_file():
            entry["result"] = {"mode": "REAL", "outcome": "already_published",
                               "actor": str(actor),
                               "fingerprint": str(fingerprint),
                               "fingerprint_sha256": sha256_file(fingerprint)}
            entry["artifacts"] = [str(fingerprint)]
            return "PASS"
        if (merge / "actor-merged-v1").is_dir() and not actor.is_dir():
            # ACC-1 guard (ninth review): never silently fall back to v1 --
            # it still carries the P6-5 video/audio mandatory defect.
            raise StepFailure(
                "actor_v2_fold_missing",
                {"reason": "actor-merged-v1 is published but actor-merged-v2 "
                           "(P6-5 fold) is not; run apply_p6_fold.py in %s "
                           "first -- v1 must not launch new batches" % merge})
        for command in chain:
            proc = self.run_tool("02_actor_derive", [py, "-B"] + command,
                                 cwd=str(merge), timeout=3600)
            if proc["returncode"] != 0:
                raise StepFailure("actor_merge_chain_failed",
                                  {"command": command,
                                   "exit_code": proc["returncode"],
                                   "stderr_tail": tail(proc["stderr"], 2000)})
        if not fingerprint.is_file():
            raise StepFailure("actor_fingerprint_missing",
                              {"merge_dir": str(merge)})
        entry["result"] = {"mode": "REAL", "outcome": "chain_executed",
                           "fingerprint": str(fingerprint),
                           "fingerprint_sha256": sha256_file(fingerprint)}
        entry["artifacts"] = [str(fingerprint)]
        return "PASS"

    def step_03_prescreen(self, entry):
        parents = self.discover_candidate_parents()
        if not parents:
            entry["result"] = {
                "mode": "REAL", "outcome": "skipped_no_candidate_parents",
                "candidates_dir": str(self.candidates_dir) if self.candidates_dir else None,
                "note": "prescreen runs on built candidates (…/T###/C##[#N] with "
                        "candidate.json); declare --candidates-dir once builds exist"}
            return "SKIP"
        report = self.artifacts_dir / "prescreen.json"
        proc = self.run_tool("03_prescreen",
                             [DEFAULT_PY, "-I", str(self.tools.prescreen)]
                             + [str(p) for p in parents]
                             + ["--json", str(report)],
                             cwd=str(self.root), timeout=1800)
        entry["artifacts"] = [str(report)] if report.is_file() else []
        parents_view = []
        if report.is_file():
            parents_view = [{"parent": row.get("parent"),
                             "verdict": row.get("verdict"),
                             "flags": row.get("flags", [])}
                            for row in read_json(report)]
        entry["result"] = {"mode": "REAL", "exit_code": proc["returncode"],
                           "parents": [str(p) for p in parents],
                           "parent_verdicts": parents_view}
        if proc["returncode"] == 0:
            return "PASS"
        if proc["returncode"] == 3:
            entry["result"]["note"] = ("SKIPPED_NONVERIFIABLE (spec unavailable): "
                                       "not verified — must not read as green")
            return "WARN"
        raise StepFailure("prescreen_failed",
                          {"exit_code": proc["returncode"],
                           "meaning": "1 = static FAIL (mechanical rework class) "
                                      "→ 候选回修后 --force-rerun 03_prescreen",
                           "stderr_tail": tail(proc["stderr"], 2000),
                           "stdout_tail": tail(proc["stdout"], 2000)})

    def step_04_dns_preflight(self, entry):
        if self.state["dry_run"]:
            proc = self.run_tool("04_dns_preflight",
                                 [DEFAULT_PY, "-I", str(self.tools.dns_preflight),
                                  "--self-check"],
                                 cwd=str(self.root), timeout=120)
            entry["result"] = {"mode": "SELF-CHECK (offline)", "exit_code":
                               proc["returncode"],
                               "stdout": tail(proc["stdout"], 800)}
            if proc["returncode"] != 0:
                raise StepFailure("dns_preflight_self_check_failed",
                                  {"exit_code": proc["returncode"],
                                   "stderr_tail": tail(proc["stderr"], 2000)})
            return "PASS"
        if not self.providers:
            entry["result"] = {"mode": "REAL", "outcome":
                               "skipped_no_providers_configured"}
            return "SKIP"
        results = []
        for provider in self.providers:
            probe_cfg = self.artifacts_dir / ("dns-probe-%s.json" %
                                              provider.get("name", "provider"))
            atomic_write_json(probe_cfg, provider)
            proc = self.run_tool("04_dns_preflight",
                                 [DEFAULT_PY, "-I", str(self.tools.dns_preflight),
                                  "--probe", str(probe_cfg)],
                                 cwd=str(self.root), timeout=120)
            results.append({"provider": provider.get("name"),
                            "exit_code": proc["returncode"],
                            "stdout_tail": tail(proc["stdout"], 800)})
            if proc["returncode"] != 0:
                raise StepFailure(
                    "dns_preflight_unreachable",
                    {"provider": provider.get("name"),
                     "meaning": "endpoint probe failed / window closed — build "
                                "queue must pause (no auto retry)",
                     "stdout_tail": tail(proc["stdout"], 1500),
                     "stderr_tail": tail(proc["stderr"], 1500)})
        entry["result"] = {"mode": "REAL", "providers": results}
        return "PASS"

    def _derive_budget_specs(self):
        """build_budget 需要带 'parent' 的按父项预算 spec：从任务 spec 派生。"""
        budget_dir = self.artifacts_dir / "build-budget-specs"
        budget_dir.mkdir(parents=True, exist_ok=True)
        out = []
        for spec in self.discover_specs():
            data = read_json(spec)
            for rubric in ((data.get("detailed_rubrics") or {}).get("rubrics")
                           or []):
                cid = rubric.get("criterion_id")
                if not cid:
                    continue
                atoms = rubric.get("atoms") or []
                scenarios = 0
                cand = None
                if self.candidates_dir is not None:
                    cand = self.candidates_dir / spec.stem / cid / "candidate.json"
                if cand is not None and cand.is_file():
                    scenarios = len(read_json(cand).get("scenarios") or [])
                budget_spec = {
                    "task": spec.stem, "criterion": cid,
                    "parent": "%s/%s" % (spec.stem, cid),
                    "atoms": len(atoms) or 1,
                    "scenarios": scenarios or 1,
                }
                path = budget_dir / ("%s-%s.json" % (spec.stem, cid.replace("#", "-")))
                atomic_write_json(path, budget_spec)
                out.append(path)
        if not out:
            raise StepFailure("budget_specs_not_derivable",
                              {"spec_dir": str(self.spec_dir)})
        return out

    def step_05_build_budget(self, entry):
        specs = self._derive_budget_specs()
        state_dir = self.artifacts_dir / "build-budget"
        budgets = []
        for spec in specs:
            proc = self.run_tool("05_build_budget",
                                 [DEFAULT_PY, "-I", str(self.tools.build_budget),
                                  "--spec", str(spec), "--state-dir", str(state_dir)],
                                 cwd=str(self.root), timeout=120)
            try:
                budget = json.loads(proc["stdout"])
            except ValueError:
                budget = {"unparsed": tail(proc["stdout"], 800)}
            budgets.append({"spec": str(spec), "exit_code": proc["returncode"],
                            "budget": budget})
            if proc["returncode"] != 0:
                raise StepFailure("build_budget_refused",
                                  {"spec": str(spec),
                                   "meaning": "per-parent build cap exceeded — "
                                              "MAIN escalation required",
                                   "budget": budget,
                                   "stderr_tail": tail(proc["stderr"], 1500)})
        entry["artifacts"] = [str(state_dir / "build-budget-state.json")]
        entry["result"] = {"mode": "REAL", "budget_specs": [str(s) for s in specs],
                           "budgets": budgets}
        return "PASS"

    def _skeleton_profile(self):
        policy = dict(self.judge_config.get("policy") or {})
        skeleton = {
            "schema": "hardbench37-launcher-profile/v1",
            "extension_id": "%s-skeleton" % self.state["batch_id"],
            "output_name": "run-output",
            "policy": policy,
            "concurrency": {"policy": policy.get("concurrency", 1),
                            "effective_send_gate": self.effective_send_gate},
            "identity": {"policy_mode": "fresh",
                         "manifest": "manifest.json", "registry": "registry.json"},
            "parents": [],
            "_note": "SKELETON generated by batch_orchestrator: complete "
                     "manifest/registry/parents (frozen materials) before "
                     "launch_template --check",
        }
        profiles_dir = (self._mock_profile_dir() if self.state["dry_run"]
                        else self.output_dir / "profiles")
        profiles_dir.mkdir(parents=True, exist_ok=True)
        path = profiles_dir / "launch-profile.json"
        atomic_write_json(path, skeleton)
        return path, skeleton

    def step_06_launcher_instantiate(self, entry):
        if self.state["dry_run"]:
            path, skeleton = self._skeleton_profile()
            entry["artifacts"] = [str(path)]
            entry["result"] = {
                "mode": "MOCK",
                "profile": str(path if not self.profile else self.profile),
                "profile_sha256": (sha256_file(self.profile)
                                   if self.profile and self.profile.is_file() else None),
                "would_run": ["launch_template.py --profile <profile> --check"],
                "note": "dry-run never invokes the frozen runner / prepare-only "
                        "driver recompute"}
            return "MOCK"
        if self.profile and self.profile.is_file():
            entry["result"] = self._check_real_launcher(self.profile)
            return "PASS"
        path, skeleton = self._skeleton_profile()
        entry["artifacts"] = [str(path)]
        entry["result"] = {"mode": "MOCK",
                           "outcome": "profile_skeleton_written",
                           "profile": str(path),
                           "note": "pass --profile with frozen manifest/registry "
                                   "for a REAL --check instantiation"}
        return "MOCK"

    def _check_real_launcher(self, profile):
        profile_sha = sha256_file(profile)
        cached = self._checked_profiles.get(profile)
        if cached and cached["profile_sha256"] == profile_sha:
            return cached
        step = "06_launcher_instantiate"
        audit = self._audit_script()
        audit_check = self.run_tool(
            step, [DEFAULT_PY, str(audit), "--check-layer-plan"],
            cwd=self.root, timeout=self.args.audit_timeout, log_label="06_audit_preflight",
            env_extra={"HARDBENCH_AUDIT_ROOT": str(self.root)})
        if audit_check["returncode"] != 0:
            raise StepFailure("audit_layer_plan_preflight_failed",
                              {"exit_code": audit_check["returncode"],
                               "stderr_tail": tail(audit_check["stderr"], 2000)})
        proc = self.run_tool(
            step, [DEFAULT_PY, str(self.tools.launch_template), "--profile", str(profile), "--check"],
            cwd=self.root, timeout=1800)
        if proc["returncode"] != 0:
            raise StepFailure("launcher_check_failed",
                              {"profile": str(profile), "exit_code": proc["returncode"],
                               "stdout_tail": tail(proc["stdout"], 2000),
                               "stderr_tail": tail(proc["stderr"], 2000)})
        if sha256_file(profile) != profile_sha:
            raise StepFailure("launch_profile_changed_during_preflight")
        result = {"mode": "REAL", "profile": str(profile), "profile_sha256": profile_sha,
                  "exit_code": 0, "check_summary": tail(proc["stdout"], 4000)}
        self._checked_profiles[profile] = result
        return result

    def step_07_throttle_integration(self, entry):
        snippet = (
            "import json, sys; sys.path.insert(0, '.'); "
            "import launcher_integration as LI; "
            "names = ('ThrottledGuard', 'send_gated', 'wrap_existing_semaphore', "
            "'AdaptiveSendGate', 'ShrinkableSemaphore'); "
            "print(json.dumps({'module_file': LI.__file__, "
            "'exports_ok': all(hasattr(LI, n) for n in names)}))")
        proc = self.run_tool("07_throttle_integration",
                             [DEFAULT_PY, "-I", "-c", snippet],
                             cwd=str(self.tools.throttle_dir), timeout=120)
        info = {}
        try:
            info = json.loads(proc["stdout"].strip().splitlines()[-1])
        except (ValueError, IndexError):
            pass
        if proc["returncode"] != 0 or not info.get("exports_ok"):
            raise StepFailure("throttle_library_unavailable",
                              {"exit_code": proc["returncode"],
                               "stdout_tail": tail(proc["stdout"], 1000),
                               "stderr_tail": tail(proc["stderr"], 1500)})
        manifest = self.artifacts_dir / "throttle-integration.json"
        wiring = {
            "module": "optimization-adaptive-throttle-v1/launcher_integration",
            "module_file": info.get("module_file"),
            "launcher_seam": "Guard.send_gated → ThrottledGuard.send_gated "
                             "(asyncio.Semaphore(N) → AdaptiveSendGate(N))",
            "capacity_initial": self.effective_send_gate,
            "provider": (self.providers[0].get("name") if self.providers
                         else "unspecified"),
            "state_dir": str(self.output_dir / "throttle-state"),
            "mode": "MOCK-WIRING" if self.state["dry_run"] else "REAL",
        }
        atomic_write_json(manifest, wiring)
        entry["artifacts"] = [str(manifest)]
        entry["result"] = {"mode": wiring["mode"], "wiring": wiring,
                           "import_verified": True}
        return "MOCK" if self.state["dry_run"] else "PASS"

    # step 8（人工闸）------------------------------------------------------

    def _mock_profile_dir(self):
        directory = self.output_dir / "profiles"
        if directory.is_symlink() or (self.profile and directory == self.profile.parent):
            raise StepFailure("dry_run_profiles_overlap_real_profile",
                              {"hint": "Choose a separate --output-dir for the dry run."})
        return directory

    def _acceptance_paths(self):
        if self.state["dry_run"]:
            profile_dir = self._mock_profile_dir()
        elif self.profile:
            profile_dir = self.profile.parent
        else:
            profile_dir = self.output_dir / "profiles"
        return (profile_dir / "main-acceptance.json",
                profile_dir / "main-acceptance.template.json")

    def step_08_main_acceptance(self, entry):
        acceptance, template = self._acceptance_paths()
        if acceptance.is_file():
            doc = read_json(acceptance)
            if doc.get("accepted") is True:
                entry["result"] = {
                    "mode": "REAL" if not doc.get("simulated") else "MOCK",
                    "outcome": "accepted",
                    "accepted_by": doc.get("accepted_by"),
                    "acceptance": str(acceptance),
                    "acceptance_sha256": sha256_file(acceptance)}
                entry["artifacts"] = [str(acceptance)]
                return "PASS" if not doc.get("simulated") else "MOCK"
            raise StepFailure("main_acceptance_refused",
                              {"acceptance": str(acceptance),
                               "document": doc})
        # 未签收：生成/刷新模板（dry-run 或骨架 profile → 编排器合成模板；
        # 真 profile → 交 launch_template.py --write-acceptance-template）。
        if not self.state["dry_run"] and self.profile and self.profile.is_file():
            proc = self.run_tool(
                "08_main_acceptance",
                [DEFAULT_PY, str(self.tools.launch_template),
                 "--profile", str(self.profile),
                 "--write-acceptance-template"],
                cwd=str(self.root), timeout=1800)
            if proc["returncode"] != 0:
                raise StepFailure("acceptance_template_failed",
                                  {"exit_code": proc["returncode"],
                                   "stderr_tail": tail(proc["stderr"], 2000)})
            mode = "REAL"
        else:
            atomic_write_json(template, {
                "schema": "hardbench37-launcher-main-acceptance/v1",
                "accepted": False,
                "note": "MOCK template (dry-run / skeleton profile): MAIN reviews "
                        "the batch report and writes accepted=true to "
                        "main-acceptance.json (or reruns with --auto-accept in "
                        "dry-run)",
                "extension_id": self.state["batch_id"],
                "limits": {"effective_send_gate": self.effective_send_gate},
            })
            mode = "MOCK"
        if self.args.auto_accept:
            simulated = {
                "schema": "hardbench37-launcher-main-acceptance/v1",
                "accepted": True,
                "accepted_by": "MOCK-MAIN (--auto-accept)",
                "simulated": True,
                "extension_id": self.state["batch_id"],
                "limits": {"effective_send_gate": self.effective_send_gate},
            }
            atomic_write_json(acceptance, simulated)
            entry["artifacts"] = [str(acceptance), str(template)]
            entry["result"] = {"mode": "MOCK", "outcome": "auto_accepted",
                               "acceptance": str(acceptance),
                               "note": "--auto-accept simulates the human MAIN "
                                       "sign-off; only valid in dry-run"}
            if not self.state["dry_run"]:
                raise StepFailure("auto_accept_forbidden_outside_dry_run", {})
            return "MOCK"
        entry["artifacts"] = [str(template)]
        entry["result"] = {"mode": mode, "outcome": "awaiting_human",
                           "template": str(template),
                           "instruction": "MAIN 检查模板与限额后将签收写入 %s "
                                          "(accepted=true) 再 --resume" % acceptance}
        return "AWAITING_HUMAN"

    # step 9（launch + 监控）----------------------------------------------

    def _mock_run_tree(self, run_root):
        base_url = (self.providers[0].get("base_url")
                    if self.providers else "https://mock.invalid/v1")
        endpoint = hashlib.sha256(base_url.encode()).hexdigest()
        parents = []
        specs = self.discover_specs()
        for spec in specs:
            data = read_json(spec)
            for rubric in ((data.get("detailed_rubrics") or {}).get("rubrics")
                           or []):
                cid = rubric.get("criterion_id")
                if not cid:
                    continue
                atoms = rubric.get("atoms") or []
                slot_names = []
                index = 0
                for _atom in atoms:
                    index += 1
                    for repeat in (1, 2):
                        slot_names.append("%04d-r%d" % (index, repeat))
                work = run_root / spec.stem / cid
                (work / "slots").mkdir(parents=True, exist_ok=True)
                json_status = {"status": "COMPLETED",
                               "planned_slots": len(slot_names),
                               "completed_slots": len(slot_names)}
                atomic_write_json(work / "validation-status.json", json_status)
                invocations = work / "invocations"
                invocations.mkdir(parents=True, exist_ok=True)
                for slot in slot_names:
                    atomic_write_json(
                        work / "slots" / ("%s.json" % slot),
                        {"judgment": "judgment-%s-a1-parsed.json" % slot,
                         "judgment_completed": True, "verdict": "PASS",
                         "process": "judgment-%s-a1-process.json" % slot})
                    inv_dir = invocations / uuid.uuid4().hex
                    inv_dir.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(
                        inv_dir / "process.json",
                        {"name": "judgment-%s-a1" % slot,
                         "model": self.judge_model,
                         "actual_model": self.judge_model,
                         "status": "COMPLETED",
                         "endpoint_sha256": endpoint,
                         "transport": "http"})
                parents.append({"parent": "%s/%s" % (spec.stem, cid),
                                "planned_slots": len(slot_names),
                                "completed_slots": len(slot_names),
                                "status": "COMPLETED"})
        return parents

    def _launch_receipt(self, profile=None):
        # -I omits the script's directory from sys.path.
        spec = importlib.util.spec_from_file_location("hardbench_launch_receipts", HERE / "launch_receipts.py")
        receipts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(receipts)
        try:
            return receipts.reconcile_launch(self.root, profile or self.profile, self.tools.launch_template)
        except (ValueError, OSError) as error:
            raise StepFailure("launch_receipt_not_reconcilable",
                              {"error": str(error), "redispatched": False}) from error

    def _launch_output(self, profile):
        name = read_json(profile).get("output_name")
        if not isinstance(name, str) or not name or "/" in name or name.startswith("."):
            raise StepFailure("invalid_launch_output_name")
        return self.root / name

    def _dispatch_intent(self, output):
        suffix = hashlib.sha256(os.fsencode(output.name)).hexdigest()
        return self.root / f".orchestrator-dispatch-{suffix}.json"

    def _launch_markers(self, profile, output):
        return (profile.with_name("launch-state.json"), profile.with_name("launch-claim.json"),
                output, self.root / f"{output.name}.dispatch.json", self._dispatch_intent(output))

    def _check_observed_launcher_exit(self, profile, output, intent):
        if not intent.is_file():
            return
        record = read_json(intent)
        observed = record.get("observed_exit")
        if observed is None:
            return
        if (record["profile"] != str(profile) or record["output"] != str(output)
                or record["profile_sha256"] != sha256_file(profile)):
            raise StepFailure("launcher_exit_dispatch_identity_mismatch",
                              {"dispatch_intent": str(intent), "profile": str(profile),
                               "hint": "Verify the original dispatch and profile; do not redispatch."})
        raise StepFailure("launcher_exited_after_claim_without_receipt",
                          {**observed, "output": str(output), "dispatch_intent": str(intent),
                           "hint": "Inspect the launcher log and retained receipts; do not redispatch."})

    def _start_launcher(self, acceptance, profile=None):
        profile = profile or self.profile
        preflight = self._check_real_launcher(profile)
        if profile == self.profile:
            self.state["steps"]["06_launcher_instantiate"].update(
                status="PASS", mode="REAL", result=preflight)
        output = self._launch_output(profile)
        *markers, intent = self._launch_markers(profile, output)
        # A monitoring deadline must not kill the one-shot launcher. Redirect
        # output to disk so it can finish even after this monitor exits.
        entry = self.state["steps"]["09_launch_monitor"]
        cmd = [DEFAULT_PY, str(self.tools.launch_template), "--profile",
               str(profile), "--launch", "--main-acceptance", str(acceptance)]
        entry["cmd"] = " ".join(cmd)
        entry["dispatch_intent_version"] = 1
        self.save_state()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        console = self.logs_dir / "09_launch_monitor.console.log"
        with console.open("ab") as log:
            log.write(f"$ {entry['cmd']}\n".encode())
            log.flush()
            if sha256_file(profile) != preflight["profile_sha256"]:
                raise StepFailure("launch_profile_changed_after_preflight")
            if any(os.path.lexists(path) for path in markers):
                return None
            # Before this exclusive write there was no spawn. After it, a crash
            # can be indistinguishable from a live child that has not claimed yet.
            record = {"profile": str(profile), "output": str(output),
                      "profile_sha256": preflight["profile_sha256"]}
            try:
                atomic_write_json(intent, record, exclusive=True)
            except FileExistsError:
                return None
            directory_fd = os.open(intent.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            try:
                proc = subprocess.Popen(cmd, cwd=self.root, stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as error:
                # Popen reported a spawn/exec failure, not a running launcher.
                intent.unlink()
                raise StepFailure("launcher_spawn_failed", {"error": str(error)}) from error
            try:
                exit_code = proc.wait(timeout=self.args.launch_timeout)
            except subprocess.TimeoutExpired:
                return None
            if not any(os.path.lexists(path) for path in markers):
                # The child exited before it could take any launcher claim.
                intent.unlink()
                if exit_code == 0:
                    raise StepFailure("launcher_exited_without_claim")
            else:
                guard = markers[0]
                terminal = read_json(guard).get("status") if guard.is_file() else None
                if terminal in (None, "RESERVED_NO_REFUND"):
                    record["observed_exit"] = {"exit_code": exit_code, "console": str(console)}
                    atomic_write_json(intent, record)
                    self._check_observed_launcher_exit(profile, output, intent)
            return exit_code

    def _continue_launch(self, entry, origin):
        spec = importlib.util.spec_from_file_location("batch_continuation", HERE / "launch_continuation.py")
        recovery = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recovery)
        try:
            planned = recovery.plan(self.root, self.profile, origin,
                                    read=read_json, digest=sha256_file)
        except recovery.Ineligible as error:
            entry["result"]["continuation_ineligible"] = str(error)
            return "WARN"
        profile_path = recovery.persist(planned)
        guard = profile_path.with_name("launch-state.json")
        acceptance = profile_path.with_name("main-acceptance.json")
        template = profile_path.with_name("main-acceptance.template.json")
        output = self.root / planned[1]["output_name"]
        dispatch = self.root / f"{output.name}.dispatch.json"
        *markers, intent = self._launch_markers(profile_path, output)
        claimed = any(os.path.lexists(path) for path in markers)
        reconcile = claimed or os.path.lexists(intent)
        if (not reconcile and entry.get("dispatch_intent_version") != 1
                and f" --profile {profile_path} --launch " in (entry.get("cmd") or "")):
            raise StepFailure("legacy_launch_dispatch_unverified",
                              {"profile": str(profile_path)})
        metadata = {"profile": str(profile_path), "profile_sha256": sha256_file(profile_path),
                    "origin_receipt_sha256": origin["receipt_sha256"],
                    "acceptance": str(acceptance), "template": str(template)}
        entry["result"] = {**entry["result"], "continuation": metadata}
        entry["artifacts"].append(str(profile_path))
        self.save_state()
        if not reconcile:
            if not os.path.lexists(acceptance):
                command = [DEFAULT_PY, str(self.tools.launch_template), "--profile", str(profile_path),
                           "--write-acceptance-template"]
                proc = self.run_tool("09_launch_monitor", command, cwd=self.root, timeout=1800,
                                     log_label="09_continuation_preflight")
                if proc["returncode"] != 0:
                    raise StepFailure("continuation_preflight_failed",
                                      {"stderr_tail": tail(proc["stderr"], 2000)})
                if not planned[1]["continuation"]["origin_preauthorized"]:
                    return "AWAITING_HUMAN"
                recovery.write_once(acceptance, read_json(template))
            exit_code = self._start_launcher(acceptance, profile_path)
            if exit_code not in (0, None) and not guard.is_file():
                raise StepFailure("continuation_did_not_start", {"exit_code": exit_code})
        terminal = read_json(guard).get("status") if guard.is_file() else None
        if terminal in (None, "RESERVED_NO_REFUND"):
            self._check_observed_launcher_exit(profile_path, output, intent)
            metadata["dispatch_state"] = ("CLAIMED" if any(os.path.lexists(p) for p in markers)
                                          else "POSSIBLY_DISPATCHED")
            return "WAITING_FOR_RECEIPT"
        result = self._launch_receipt(profile_path)
        entry["result"] = {**result, "reconciled": reconcile, "continuation": metadata}
        entry["artifacts"].extend([str(guard), str(dispatch)])
        return "PASS" if (result["guard_terminal"] == "COMPLETED_NO_RELAUNCH"
                          and all_parent_slots_complete(result["parents"])) else "WARN"

    def step_09_launch_monitor(self, entry):
        run_root = self.output_dir / "run-output"
        if self.state["dry_run"]:
            guard_path = self._mock_profile_dir() / "launch-state.json"
            parents = self._mock_run_tree(run_root)
            guard_state = {
                "schema": "hardbench37-launcher-guard-state/v1",
                "status": "COMPLETED_NO_RELAUNCH",
                "dry_run": True, "simulated": True,
                "effective_send_gate": self.effective_send_gate,
                "parents": {p["parent"]: p for p in parents},
            }
            atomic_write_json(guard_path, guard_state)
            entry["artifacts"] = [str(run_root), str(guard_path)]
            entry["result"] = {"mode": "MOCK", "run_output": str(run_root),
                               "guard_terminal": "COMPLETED_NO_RELAUNCH",
                               "parents": parents}
            return "MOCK"
        acceptance, _template = self._acceptance_paths()
        if not self.profile or not self.profile.is_file():
            raise StepFailure("launch_requires_profile",
                              {"hint": "--profile with frozen manifest/registry "
                                       "required for a REAL launch"})
        real_output = self._launch_output(self.profile)
        markers = self._launch_markers(self.profile, real_output)
        guard_path, _, _, dispatch, intent = markers
        reconcile = any(os.path.lexists(path) for path in markers)
        if not reconcile and entry.get("dispatch_intent_version") != 1:
            if entry["attempts"] > 1:
                raise StepFailure("legacy_launch_dispatch_unverified",
                                  {"hint": "No receipt or dispatch intent; verify the previous launch "
                                           "externally before attempting another dispatch."})
            entry["dispatch_intent_version"] = 1
            self.save_state()
        if not reconcile:
            exit_code = self._start_launcher(acceptance)
            if exit_code not in (None, 0):
                raise StepFailure("launch_did_not_complete",
                                  {"exit_code": exit_code,
                                   "console": str(self.logs_dir / "09_launch_monitor.console.log")})
        terminal = read_json(guard_path).get("status") if guard_path.is_file() else None
        if terminal in (None, "RESERVED_NO_REFUND"):
            self._check_observed_launcher_exit(self.profile, real_output, intent)
            claimed = any(os.path.lexists(path) for path in markers[:-1])
            entry["result"] = {"mode": "REAL", "run_output": str(real_output),
                               "guard_terminal": terminal, "redispatched": False,
                               "dispatch_state": ("CLAIMED" if claimed else "POSSIBLY_DISPATCHED"),
                               "reason": "No verified terminal receipt; monitoring only."}
            return "WAITING_FOR_RECEIPT"
        result = self._launch_receipt()
        entry["artifacts"] = [str(guard_path), str(dispatch)]
        entry["result"] = {**result, "mode": "REAL", "reconciled": reconcile}
        complete = (result["guard_terminal"] == "COMPLETED_NO_RELAUNCH"
                    and all_parent_slots_complete(result["parents"]))
        if result["guard_terminal"] == "PARTIAL_COMPLETED_WITH_FAILURES":
            acceptance_sha = self.state["steps"]["08_main_acceptance"]["result"].get("acceptance_sha256")
            if result["receipt_sha256"]["main-acceptance.json"] != acceptance_sha:
                raise StepFailure("main_launch_acceptance_changed")
            return self._continue_launch(entry, result)
        return "PASS" if complete else "WARN"

    def _audit_script(self):
        script = self.tools.audit
        if not script.is_file():
            raise StepFailure("audit_script_missing", {"script": str(script)})
        if self.args.audit_script and Path(self.args.audit_script).resolve() != script.resolve():
            raise StepFailure("audit_script_override_not_supported",
                              {"reason": "Only the built-in audit enforces the publication boundary."})
        return script

    def step_10_audit_refresh(self, entry):
        if self.state["dry_run"]:
            entry["result"] = {
                "mode": "SKIP",
                "reason": "Synthetic outputs have no auditable receipts.",
                "script": str(self.tools.audit)}
            return "SKIP"
        script = self._audit_script()
        launch_step = self.state["steps"]["09_launch_monitor"]
        launch = launch_step["result"]
        if (launch_step["status"] in {"PASS", "WARN"}
                and (not launch.get("receipt_sha256")
                     or launch_step["status"] == "PASS" and "evidence_sha256" not in launch)):
            # A batch may have recorded step 09 before receipt reconciliation existed.
            launch = {**self._launch_receipt(), "reconciled": True}
            launch_step["result"] = launch
        if launch.get("mode") != "REAL" or not launch.get("run_output"):
            raise StepFailure("audit_requires_reconciled_launch")
        gp = self.artifacts_dir / "diagnostic-goal-progress.json"
        gp.unlink(missing_ok=True)
        proc = self.run_tool("10_audit_refresh",
                             [DEFAULT_PY, str(script), "--diagnostic-batch", launch["run_output"],
                              "--diagnostic-manifest", launch["manifest"], "--output", str(gp)],
                             cwd=str(self.root), timeout=self.args.audit_timeout,
                             env_extra={"HARDBENCH_AUDIT_ROOT": str(self.root)})
        entry["result"] = {"mode": "DIAGNOSTIC", "script": str(script),
                           "exit_code": proc["returncode"],
                           "goal_progress": str(gp),
                           "stdout_tail": tail(proc["stdout"], 3000)}
        if proc["returncode"] != 0 or not gp.is_file():
            raise StepFailure("audit_refresh_failed",
                              {"exit_code": proc["returncode"],
                               "stderr_tail": tail(proc["stderr"], 2000)})
        entry["artifacts"] = [str(gp)]
        return "PASS"

    def step_11_config_verify(self, entry):
        launch_result = self.state["steps"]["09_launch_monitor"]["result"] or {}
        run_root = Path(launch_result.get("run_output")
                        or (self.output_dir / "run-output"))
        if not run_root.is_dir():
            entry["result"] = {"mode": "SKIP",
                               "reason": "no run-output workspace to verify",
                               "expected_root": str(run_root)}
            return "SKIP"
        out_dir = self.artifacts_dir / "config-verifier"
        report_path = out_dir / "report.json"
        out_dir.mkdir(parents=True, exist_ok=True)
        # Do not overwrite a report that is already hash-bound to an approval
        # merely because the verifier refreshed its timestamps and timings.
        with tempfile.TemporaryDirectory(prefix=".verify-", dir=out_dir) as staging:
            cmd = [DEFAULT_PY, "-I", str(self.tools.verify_configs),
                   "--workspace", str(run_root), "--out", staging]
            if self.spec_dir and self.spec_dir.is_dir():
                cmd += ["--spec-dir", str(self.spec_dir)]
            expect = self.judge_config.get("expect_matrix")
            if expect and Path(expect).is_file():
                cmd += ["--expect", str(expect)]
            known = self.judge_config.get("known_differences")
            if known and Path(known).is_file():
                cmd += ["--known", str(known)]
            proc = self.run_tool("11_config_verify", cmd, cwd=str(self.root), timeout=3600)
            staged_report = Path(staging) / report_path.name
            generated = staged_report.is_file()
            unchanged = generated and same_publication_report(
                "config_report", report_path, staged_report.read_bytes())
            for path in Path(staging).iterdir():
                if not unchanged or path.name not in {report_path.name, "report.md"}:
                    os.replace(path, out_dir / path.name)
        entry["artifacts"] = [str(report_path)] if generated else []
        stats = None
        if generated:
            stats = read_json(report_path).get("stats")
        entry["result"] = {"mode": "REAL", "exit_code": proc["returncode"],
                           "report": str(report_path), "stats": stats,
                           "report_sha256": sha256_file(report_path) if generated else None,
                           "stdout_tail": tail(proc["stdout"], 1500)}
        if proc["returncode"] == 0 and generated:
            return "PASS"
        if proc["returncode"] == 1:
            entry["result"]["note"] = "New configuration deviations require review before publication."
            return "WARN"
        raise StepFailure("config_verify_error",
                          {"exit_code": proc["returncode"],
                           "meaning": "2 = no scannable workspace",
                           "stderr_tail": tail(proc["stderr"], 2000)})

    def step_12_attribution(self, entry):
        if self.state["dry_run"]:
            entry["result"] = {
                "mode": "SKIP",
                "reason": "attribution decomposition needs the real "
                          "goal-progress.json + judgment slots of the batch; a "
                          "dry-run mock tree would produce meaningless rates",
                "would_run": ["attribution_ledger.py --gp <goal-progress.json> "
                              "--out <artifacts>/attribution"]}
            return "SKIP"
        gp = Path(self.args.goal_progress) if self.args.goal_progress else (
            self.artifacts_dir / "diagnostic-goal-progress.json")
        if not gp.is_file():
            entry["result"] = {"mode": "SKIP",
                               "reason": "goal-progress.json not found",
                               "expected": str(gp)}
            return "SKIP"
        out_dir = self.artifacts_dir / "attribution"
        proc = self.run_tool("12_attribution",
                             [DEFAULT_PY, str(self.tools.attribution),
                              "--root", str(self.root), "--gp", str(gp), "--out", str(out_dir)],
                             cwd=str(self.root), timeout=3600)
        summary_path = out_dir / "attribution-summary.json"
        entry["artifacts"] = [str(summary_path)] if summary_path.is_file() else []
        entry["result"] = {"mode": "REAL", "exit_code": proc["returncode"],
                           "goal_progress": str(gp),
                           "stdout_tail": tail(proc["stdout"], 2000)}
        if proc["returncode"] != 0:
            raise StepFailure("attribution_failed",
                              {"exit_code": proc["returncode"],
                               "stderr_tail": tail(proc["stderr"], 2000)})
        return "PASS"

    # step 13（终态收口判定）----------------------------------------------

    def step_13_terminal_adjudication(self, entry):
        steps = self.state["steps"]
        failed_steps = [sid for sid, row in steps.items()
                        if row["status"] == "FAILED"]
        intake = steps["01_intake_gate"]["result"] or {}
        intake_worst = intake.get("worst_verdict")
        launch = steps["09_launch_monitor"]["result"] or {}
        parents = launch.get("parents") or []
        parents_complete = all_parent_slots_complete(parents)
        config_verify_status = steps["11_config_verify"]["status"]
        attribution_status = steps["12_attribution"]["status"]
        # P6-2 wiring (ninth review ACC follow-up): the prescreen gate's
        # SKIP_ESCALATED_TO_HUMAN / WARN records (launcher state gate--*.json)
        # must surface in the terminal adjudication instead of silently
        # binding; a pending human adjudication forces NEEDS_HUMAN.
        gate_flags = []
        # r11 R11-03 (honest-deferral note): the production launcher does not
        # yet write gate--*.json (the prescreen-gate wrapper is wired into
        # preparation tooling, not launch_template's review path), so this
        # scan legitimately finds nothing today. The wiring stays -- once the
        # gate lands in the launcher the escalation fires without further
        # orchestrator changes.
        run_root_for_gates = Path(launch.get("run_output")
                                  or (self.output_dir / "run-output"))
        if run_root_for_gates.is_dir():
            import glob
            for rec_path in glob.glob(str(run_root_for_gates / "**" / "gate--*.json"),
                                      recursive=True):
                try:
                    rec = json.loads(Path(rec_path).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if rec.get("needs_human_adjudication"):
                    gate_flags.append({
                        "record": rec_path,
                        "gate_decision": rec.get("gate_decision"),
                        "work_dir": rec.get("work_dir"),
                    })
        facts = {
            "failed_steps": failed_steps,
            "intake_worst_verdict": intake_worst,
            "launch_terminal": launch.get("guard_terminal"),
            "launch_mode": launch.get("mode"),
            "run_output": launch.get("run_output"),
            "parents": parents,
            "all_parents_slots_completed": parents_complete,
            "config_verify": config_verify_status,
            "attribution": attribution_status,
            "prescreen_gate_pending_adjudications": gate_flags,
        }
        boundaries = self.boundaries()
        reasons = []
        if self.state["short_circuit"]:
            decision = {"mode": "AUTO",
                        "verdict": "BLOCKED_AT_INTAKE",
                        "reasons": ["intake_verdict_not_acquirable"]}
        elif failed_steps:
            decision = {"mode": "NEEDS_HUMAN",
                        "verdict": None,
                        "reasons": ["step_failure_present: %s" %
                                    ", ".join(failed_steps)]}
        elif launch.get("guard_terminal") != "COMPLETED_NO_RELAUNCH":
            decision = {"mode": "NEEDS_HUMAN", "verdict": None,
                        "reasons": ["launch_not_completed"]}
        elif not parents_complete:
            decision = {"mode": "NEEDS_HUMAN", "verdict": None,
                        "reasons": ["incomplete_parent_slots"]}
        elif config_verify_status != "PASS":
            decision = {"mode": "NEEDS_HUMAN", "verdict": None,
                        "reasons": ["config_verify_not_passed"]}
        elif intake_worst != "ACQUIRABLE":
            decision = {"mode": "NEEDS_HUMAN", "verdict": None,
                        "reasons": ["intake_needs_remediation_unresolved"]}
        elif not self.state["dry_run"] and steps["08_main_acceptance"]["status"] != "PASS":
            decision = {"mode": "NEEDS_HUMAN", "verdict": None,
                        "reasons": ["main_launch_acceptance_missing"]}
        elif gate_flags:
            decision = {"mode": "NEEDS_HUMAN", "verdict": None,
                        "reasons": ["prescreen_gate_needs_human_adjudication: "
                                    "%d record(s)" % len(gate_flags)]}
        else:
            decision = {"mode": "AUTO", "verdict": "COMPLETE",
                        "reasons": boundaries["auto_complete_if"]}
        if self.state["dry_run"] and launch.get("mode") == "MOCK":
            decision["basis"] = "MOCK launch metrics (dry-run); re-adjudicate " \
                                "after a REAL run"
        reasons.extend(decision["reasons"])
        document = {
            "schema": "batch-orchestrator-adjudication/v1",
            "batch_id": self.state["batch_id"],
            "generated_at": utc_now(),
            "boundaries_applied": boundaries,
            "facts": facts,
            "decision": decision,
            "dry_run": self.state["dry_run"],
        }
        out = self.artifacts_dir / ADJUDICATION_NAME
        if not same_publication_report("adjudication", out, json.dumps(document)):
            atomic_write_json(out, document)
        entry["artifacts"] = [str(out)]
        entry["result"] = {"mode": "REAL", "decision": decision,
                           "facts": facts, "report": str(out)}
        self.state["final_verdict"] = decision["verdict"] or "NEEDS_HUMAN"
        if decision["mode"] == "NEEDS_HUMAN" and not self.state["short_circuit"]:
            self.notify("adjudication-needs-human", [
                "", "终态收口判定转人工：", "",
                "- reasons: %s" % "; ".join(decision["reasons"]),
                "- facts: %s" % json.dumps(facts, ensure_ascii=False)[:1200],
                "- adjudication: %s" % out, "",
                "批次链路已完成；终态裁决需 MAIN 人工复核后生效。"])
        return "PASS"

    # step 14（报告）-------------------------------------------------------

    def _publish_approved(self):
        steps = self.state["steps"]
        launch = steps["09_launch_monitor"]["result"]
        adjudication = steps["13_terminal_adjudication"]
        if self.state["dry_run"] or self.state["final_verdict"] != "COMPLETE":
            return {"status": "NOT_APPROVED"}
        if (any(steps[sid]["status"] not in {"PASS", "WARN", "SKIP"}
                for sid in STEP_IDS[:13])
                or any(steps[sid]["status"] != "PASS" for sid in (
                    "01_intake_gate", "08_main_acceptance", "09_launch_monitor",
                    "10_audit_refresh", "11_config_verify", "13_terminal_adjudication"))):
            raise StepFailure("publication_prerequisites_missing")
        script = self._audit_script()
        adjudication_path = Path(adjudication["result"]["report"]).resolve()
        decision_raw = adjudication_path.read_bytes()
        decision = json.loads(decision_raw)
        if (decision["batch_id"] != self.state["batch_id"] or decision["dry_run"] is not False
                or decision["decision"]["mode"] != "AUTO" or decision["decision"]["verdict"] != "COMPLETE"):
            raise StepFailure("publication_not_approved")
        continuation = launch.get("continuation")
        if continuation:
            verified = self._launch_receipt(Path(continuation["profile"]))
            original_refs = self._launch_receipt()["receipt_sha256"]
            if (original_refs != continuation["origin_receipt_sha256"]
                    or verified["receipt_sha256"]["profile"] != continuation["profile_sha256"]):
                raise StepFailure("continuation_origin_changed_after_reconciliation")
        else:
            verified = self._launch_receipt()
            original_refs = verified["receipt_sha256"]
        if (verified["guard_terminal"] != "COMPLETED_NO_RELAUNCH"
                or verified["receipt_sha256"] != launch.get("receipt_sha256")
                or verified["evidence_sha256"] != launch.get("evidence_sha256")
                or decision["facts"]["run_output"] != verified["run_output"]):
            raise StepFailure("launch_receipts_changed_after_reconciliation")
        refs = verified["receipt_sha256"]
        acceptance = steps["08_main_acceptance"]["result"]
        if original_refs["main-acceptance.json"] != acceptance.get("acceptance_sha256"):
            raise StepFailure("main_launch_acceptance_changed")
        config = steps["11_config_verify"]["result"]
        config_path = Path(config["report"]).resolve()
        if sha256_file(config_path) != config.get("report_sha256"):
            raise StepFailure("config_report_changed_after_verification")
        output = Path(verified["run_output"])
        approval = {
            "schema": "hardbench37-publication-approval/v1",
            "batch_id": self.state["batch_id"],
            "output": str(output),
            "manifest": str(Path(verified["manifest"]).resolve()),
            "manifest_sha256": refs["manifest"],
            "frozen_batch_sha256": refs["frozen-batch.json"],
            "progress_sha256": refs["progress.json"],
            "adjudication": str(adjudication_path),
            "adjudication_sha256": hashlib.sha256(decision_raw).hexdigest(),
            "config_report": str(config_path),
            "config_report_sha256": config["report_sha256"],
            "guard_state": verified["guard_state"],
            "guard_state_sha256": refs["launch-state.json"],
            "launch_profile": str(Path(continuation["profile"]) if continuation else self.profile),
            "launch_profile_sha256": refs["profile"],
            "launch_acceptance_sha256": refs["main-acceptance.json"],
            "evidence_sha256": verified["evidence_sha256"],
        }
        path = output / PUBLICATION_APPROVAL_NAME
        try:
            atomic_write_json(path, approval, exclusive=True)
        except FileExistsError:
            if path.is_symlink() or read_json(path) != approval:
                raise StepFailure("conflicting_publication_approval") from None
        gp = self.root / "goal-progress.json"
        proc = self.run_tool("14_report",
                             [DEFAULT_PY, str(script), "--require-approved-batch", str(output)],
                             cwd=self.root, timeout=self.args.audit_timeout,
                             log_label="14_publication",
                             env_extra={"HARDBENCH_AUDIT_ROOT": str(self.root)})
        if proc["returncode"] != 0 or not gp.is_file():
            raise StepFailure("approved_publication_failed",
                              {"exit_code": proc["returncode"],
                               "stderr_tail": tail(proc["stderr"], 2000)})
        return {"status": "PUBLISHED", "goal_progress": str(gp), "approval": str(path)}

    def step_14_report(self, entry):
        publication = self._publish_approved()
        report_path = self.output_dir / REPORT_NAME
        lines = ["# HardBench37 批量编排最终报告",
                 "",
                 "- batch_id: %s" % self.state["batch_id"],
                 "- generated_at: %s" % utc_now(),
                 "- dry_run: %s" % self.state["dry_run"],
                 "- judge_model: %s" % self.state["judge_model"],
                 "- root: %s" % self.state["paths"]["root"],
                 "- spec_dir: %s" % self.state["paths"]["spec_dir"],
                 "- game_dir: %s" % self.state["paths"]["game_dir"],
                 "- candidates_dir: %s" % (self.state["paths"]["candidates_dir"]
                                           or "(none)"),
                 "- final_verdict: %s" % (self.state["final_verdict"] or "(none)"),
                 "- publication: %s" % publication["status"],
                 ""]
        if self.state["short_circuit"]:
            sc = self.state["short_circuit"]
            lines += ["## 短路（部分自动化路径）", "",
                      "- 原因: %s" % sc["reason"],
                      "- 不可采任务: %s" % ", ".join(sc["blocked_tasks"]),
                      "- 后果: 步骤 02-12 SKIP_SHORT_CIRCUIT，直接收口+报告", ""]
        lines += ["## 14 步执行结果", "",
                  "| # | step-id | 步骤 | 状态 | 模式 | 工具 | 耗时s | 产物 |",
                  "|---|---|---|---|---|---|---|---|"]
        for meta in STEPS:
            row = self.state["steps"][meta["id"]]
            arts = ", ".join("`%s`" % Path(a).name for a in row.get("artifacts")
                             or []) or "-"
            status = row["status"]
            if meta["id"] == "14_report":
                status = "PASS(本文件)"
            lines.append("| %s | `%s` | %s | **%s** | %s | `%s` | %s | %s |" % (
                meta["id"].split("_")[0], meta["id"], meta["title"], status,
                row.get("mode") or "-", meta["tool"],
                row.get("duration_seconds") if row.get("duration_seconds") is not None else "-",
                arts))
        lines += ["", "## 关键结果摘要", ""]
        intake = self.state["steps"]["01_intake_gate"]["result"] or {}
        if intake.get("verdicts"):
            lines.append("- intake 门禁: %s" % json.dumps(
                intake["verdicts"], ensure_ascii=False))
        launch = self.state["steps"]["09_launch_monitor"]["result"] or {}
        if launch:
            lines.append("- launch 终态: %s (mode=%s)" % (
                launch.get("guard_terminal"), launch.get("mode")))
            for parent in launch.get("parents") or []:
                lines.append("  - %s: %s/%s slots (%s)" % (
                    parent.get("parent"), parent.get("completed_slots"),
                    parent.get("planned_slots"), parent.get("terminal") or parent["status"]))
        verify = self.state["steps"]["11_config_verify"]["result"] or {}
        if verify.get("stats"):
            lines.append("- config verify: invocations=%s warn_new=%s info=%s" % (
                verify["stats"].get("invocations"),
                verify["stats"].get("warn_new"),
                verify["stats"].get("info")))
        adj = self.state["steps"]["13_terminal_adjudication"]["result"] or {}
        if adj.get("decision"):
            lines.append("- 终态收口: %s / %s (%s)" % (
                adj["decision"]["mode"], adj["decision"]["verdict"],
                "; ".join(adj["decision"]["reasons"])))
        lines += ["", "## 恢复/后续操作", "",
                  "- 断点续跑: `python3 batch_orchestrator.py --output-dir %s "
                  "--resume`" % self.output_dir,
                  "- 修复后重置某步: `--resume --force-rerun <step-id>`",
                  "- 全部通知: `%s`" % self.notifications_dir,
                  "- 状态文件: `%s`" % self.state_path, ""]
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        entry["artifacts"] = [str(report_path)]
        entry["result"] = {"mode": "REAL", "report": str(report_path), "publication": publication}
        return "PASS"

    # -------------------------------------------------------------- run engine

    RUNNERS = {
        "01_intake_gate": step_01_intake_gate,
        "02_actor_derive": step_02_actor_derive,
        "03_prescreen": step_03_prescreen,
        "04_dns_preflight": step_04_dns_preflight,
        "05_build_budget": step_05_build_budget,
        "06_launcher_instantiate": step_06_launcher_instantiate,
        "07_throttle_integration": step_07_throttle_integration,
        "08_main_acceptance": step_08_main_acceptance,
        "09_launch_monitor": step_09_launch_monitor,
        "10_audit_refresh": step_10_audit_refresh,
        "11_config_verify": step_11_config_verify,
        "12_attribution": step_12_attribution,
        "13_terminal_adjudication": step_13_terminal_adjudication,
        "14_report": step_14_report,
    }

    def _run_step(self, step_id):
        entry = self.state["steps"][step_id]
        entry["attempts"] += 1
        entry["started_at"] = utc_now()
        entry["finished_at"] = None
        entry["status"] = "RUNNING"
        entry["error"] = None
        self.save_state()
        started = time.time()
        try:
            status = self.RUNNERS[step_id](self, entry)
        except StepFailure as failure:
            entry["status"] = "FAILED"
            entry["error"] = {"reason": failure.reason,
                              "details": failure.details}
            entry["finished_at"] = utc_now()
            entry["duration_seconds"] = round(time.time() - started, 2)
            self.state["batch_status"] = "PAUSED"
            self.save_state()
            note = self.notify("step-failure-pause", [
                "", "步骤 %s（%s）失败，批次暂停（编排器不自动重试失败步骤）："
                % (step_id, entry["title"]), "",
                "- reason: %s" % failure.reason,
                "- details: %s" % json.dumps(failure.details, ensure_ascii=False,
                                             indent=1, default=str)[:3000],
                "- console log: %s" % (self.logs_dir /
                                       ("%s.console.log" % step_id)),
                "",
                "根因修复后执行:",
                "```",
                "python3 batch_orchestrator.py --output-dir %s --resume "
                "--force-rerun %s" % (self.output_dir, step_id),
                "```"])
            print("[PAUSED] step %s failed: %s (notification: %s)"
                  % (step_id, failure.reason, note), file=sys.stderr)
            return False
        except Exception as error:  # noqa: BLE001 - 编排器级兜底：同样暂停
            entry["status"] = "FAILED"
            entry["error"] = {"reason": "internal_error:%s" % type(error).__name__,
                              "details": {"message": str(error)[:2000]}}
            entry["finished_at"] = utc_now()
            entry["duration_seconds"] = round(time.time() - started, 2)
            self.state["batch_status"] = "PAUSED"
            self.save_state()
            self.notify("internal-error-pause", [
                "", "步骤 %s 内部错误：%s: %s" % (step_id, type(error).__name__,
                                                 str(error)[:1000])])
            print("[PAUSED] step %s internal error: %s" % (step_id, error),
                  file=sys.stderr)
            return False
        entry["status"] = status
        result_mode = (entry.get("result") or {}).get("mode")
        if result_mode:
            entry["mode"] = result_mode
        entry["finished_at"] = utc_now()
        entry["duration_seconds"] = round(time.time() - started, 2)
        self.save_state()
        if status == "WAITING_FOR_RECEIPT":
            self.state["batch_status"] = status
            self.save_state()
            print("[WAITING_FOR_RECEIPT] No model work was redispatched.")
            return False
        if status == "AWAITING_HUMAN":
            self.state["batch_status"] = "AWAITING_MAIN"
            self.save_state()
            facts = entry.get("result") or {}
            gate = facts.get("continuation") or facts
            template = gate.get("template") or gate.get("acceptance")
            note = self.notify("awaiting-main-acceptance", [
                "", "步骤 %s 需要人工（MAIN）签收后才能继续：" % step_id[:2], "",
                "- 模板/签收物: %s" % template,
                "- 限额: effective_send_gate=%d" % self.effective_send_gate,
                "",
                "MAIN 确认后执行:",
                "```",
                "python3 batch_orchestrator.py --output-dir %s --resume"
                % self.output_dir,
                "```",
                "",
                "（dry-run 演练可加 --auto-accept 模拟签收）"])
            print("[AWAITING_MAIN] step %s paused for MAIN acceptance "
                  "(notification: %s)" % (step_id[:2], note))
            return False
        print("[step %s] %s" % (step_id, status))
        return True

    def _reset_step(self, step_id):
        entry = self.state["steps"][step_id]
        entry["status"] = "PENDING"
        entry["error"] = None
        entry["result"] = {}
        entry["artifacts"] = []

    def run(self):
        self._checked_profiles.clear()
        selected = None
        if self.args.steps:
            requested = [s.strip() for s in self.args.steps.split(",") if s.strip()]
            unknown = [s for s in requested if s not in STEP_BY_ID]
            if unknown:
                raise UsageError("unknown step ids: %s (valid: %s)"
                                 % (unknown, ", ".join(STEP_IDS)))
            selected = set(requested)

        if self.args.resume:
            self.state = self.load_state()
            # 人工闸可重入：每次新会话把 AWAITING_HUMAN 重置为 PENDING 复查签收物。
            for row in self.state["steps"].values():
                if row["status"] == "AWAITING_HUMAN":
                    row["status"] = "PENDING"
            launch = self.state["steps"]["09_launch_monitor"]
            error = launch.get("error") or {}
            if (launch["status"] == "FAILED" and error.get("reason") == "launch_did_not_complete"
                    and error.get("details", {}).get("guard_terminal") == "PARTIAL_COMPLETED_WITH_FAILURES"):
                # The previous runner rejected this terminal status even with exit 0.
                self._reset_step("09_launch_monitor")
            # 失败步骤永不自动重试：存在 FAILED → 立即再次暂停并通知。
            failed = [sid for sid, row in self.state["steps"].items()
                      if row["status"] == "FAILED"]
            if failed and not self.args.force_rerun:
                self.state["batch_status"] = "PAUSED"
                self.save_state()
                reasons = []
                for sid in failed:
                    err = self.state["steps"][sid].get("error") or {}
                    reasons.append("%s: %s" % (sid, err.get("reason", "?")))
                note = self.notify("step-failure-pause", [
                    "", "--resume 拒绝：失败步骤仍在案（不自动重试）：%s" %
                    ", ".join(failed), "",
                    "失败原因（见 logs/<step>.console.log 与 batch-state.json）："] +
                    ["- %s" % r for r in reasons] + [
                    "根因修复后显式重置：",
                    "```",
                    "python3 batch_orchestrator.py --output-dir %s --resume "
                    "--force-rerun %s" % (self.output_dir, failed[0]),
                    "```"])
                print("[PAUSED] failed steps present (no auto retry): %s (%s)"
                      % (failed, note), file=sys.stderr)
                return 2
            if self.args.force_rerun:
                if self.args.force_rerun not in STEP_BY_ID:
                    raise UsageError("--force-rerun unknown step %r"
                                     % self.args.force_rerun)
                index = STEP_IDS.index(self.args.force_rerun)
                for sid in STEP_IDS[index:]:
                    if self.state["steps"][sid]["status"] != "PENDING":
                        self._reset_step(sid)
                self.state["batch_status"] = "RUNNING"
                self.save_state()
                print("[resume] steps %s..%s reset for explicit rerun"
                      % (self.args.force_rerun, STEP_IDS[-1]))
        else:
            if self.state_path.exists():
                raise UsageError(
                    "%s already exists; use --resume to continue or "
                    "--force-restart to archive it and start fresh"
                    % self.state_path)
            self.state = self.fresh_state()
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.save_state()

        if selected is None and not self.args.resume and self.state["dry_run"]:
            print("[dry-run] 合成材料全链演练：可离线工具真跑，不可离线步骤返回 "
                  "MOCK/SKIP（详见 README 自动化矩阵）")

        for meta in STEPS:
            step_id = meta["id"]
            entry = self.state["steps"][step_id]
            if selected is not None and step_id not in selected:
                continue
            if entry["status"] in TERMINAL and entry["status"] != "AWAITING_HUMAN":
                continue
            # intake 不可采短路：02-12 直接标记 SKIP_SHORT_CIRCUIT。
            if (self.state["short_circuit"] and step_id not in
                    ("13_terminal_adjudication", "14_report")
                    and entry["status"] == "PENDING"):
                entry["status"] = "SKIP"
                entry["mode"] = "SHORT_CIRCUIT"
                entry["result"] = {"mode": "SHORT-CIRCUIT",
                                   "reason": "intake_not_acquirable",
                                   "note": "intake 判不可采 → 跳到收口判定+报告"}
                entry["finished_at"] = utc_now()
                self.save_state()
                print("[step %s] SKIP (short-circuit: intake not acquirable)"
                      % step_id)
                continue
            ok = self._run_step(step_id)
            if not ok:
                return 2 if self.state["batch_status"] == "PAUSED" else 0

        # 全部所选步骤到达终态。
        if selected is not None and selected != set(STEP_IDS):
            self.state["batch_status"] = "PARTIAL"
        elif self.state["steps"]["14_report"]["status"] == "PASS":
            launch = self.state["steps"]["09_launch_monitor"]["result"]
            if launch.get("mode") == "REAL" and (
                    launch["guard_terminal"] == "PARTIAL_COMPLETED_WITH_FAILURES"
                    or not all_parent_slots_complete(launch["parents"])):
                self.state["batch_status"] = "PARTIAL_COMPLETED_WITH_FAILURES"
            elif not self.state["dry_run"] and self.state["final_verdict"] == "NEEDS_HUMAN":
                self.state["batch_status"] = "NEEDS_HUMAN"
            else:
                self.state["batch_status"] = "COMPLETED"
        elif self.state["steps"]["08_main_acceptance"]["status"] == "AWAITING_HUMAN":
            self.state["batch_status"] = "AWAITING_MAIN"
        else:
            self.state["batch_status"] = "PARTIAL"
        self.save_state()
        if self.state["batch_status"] == "COMPLETED":
            self.notify("batch-completed", [
                "", "14 步全链到达终态。final_verdict=%s" %
                self.state["final_verdict"], "",
                "- final report: %s" % (self.output_dir / REPORT_NAME),
                "- state: %s" % self.state_path])
            print("[COMPLETED] final report: %s" % (self.output_dir / REPORT_NAME))
        elif self.state["batch_status"] in {"PARTIAL_COMPLETED_WITH_FAILURES", "NEEDS_HUMAN"}:
            print("[END] batch_status=%s (not published)" % self.state["batch_status"])
        else:
            print("[END] batch_status=%s (rerun with --resume)" %
                  self.state["batch_status"])
        return 0


# ------------------------------------------------------------------------ main


def build_parser():
    parser = argparse.ArgumentParser(
        description="HardBench37 P5-B batch orchestrator: 14-step spec→report "
                    "pipeline with resumable state machine",
        allow_abbrev=False)
    parser.add_argument("--spec-dir", help="step-specifications 目录（T###.json，"
                                           "detailed_rubrics 结构）")
    parser.add_argument("--game-dir", help="游戏源码根（<game-dir>/T###/source/"
                                           "index.html 或直接含 index.html）")
    parser.add_argument("--output-dir",
                        help="批次输出目录（batch-state.json/logs/artifacts/"
                             "notifications/final-report.md）")
    parser.add_argument("--judge-config", help="judge 配置 JSON（schema %s）："
                        "judge_model/policy/concurrency/providers/"
                        "expect_matrix/known_differences/"
                        "preregistered_boundaries" % JUDGE_CONFIG_SCHEMA)
    parser.add_argument("--candidates-dir",
                        help="候选父项根目录（…/T###/C##[#N]/candidate.json）")
    parser.add_argument("--profile", help="P0-A launch profile JSON（真跑 "
                                          "launch 必需）")
    parser.add_argument("--root", default=str(ROOT),
                        help="优化组件所在根目录（默认 %s）" % ROOT)
    parser.add_argument("--dry-run", action="store_true",
                        help="零API零凭据全链演练：离线工具真跑，其余 MOCK/SKIP")
    parser.add_argument("--auto-accept", action="store_true",
                        help="（仅 dry-run）模拟 MAIN 签收以贯通后续步骤")
    parser.add_argument("--resume", action="store_true",
                        help="从 batch-state.json 断点续跑")
    parser.add_argument("--force-rerun", metavar="STEP",
                        help="显式重置该步骤及其后续步骤后续跑（不自动重试的"
                             "人工对应操作）")
    parser.add_argument("--force-restart", action="store_true",
                        help="归档既有 batch-state.json 并全新开始")
    parser.add_argument("--steps", help="只跑指定步骤（逗号分隔 id，如 "
                                        "'01_intake_gate,03_prescreen'）")
    parser.add_argument("--list-steps", action="store_true",
                        help="列出 14 步自动化矩阵并退出")
    parser.add_argument("--launch-timeout", type=int, default=604800,
                        help="step 09 首次监控等待秒数（默认 7 天；不终止 launcher）")
    parser.add_argument("--audit-timeout", type=int, default=7200)
    parser.add_argument("--audit-script", help="覆盖 step 10 审计脚本路径")
    parser.add_argument("--goal-progress", help="覆盖 step 12 goal-progress 路径")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.list_steps:
        print("| # | step-id | 步骤 | 自动化 | dry-run 策略 | 工具 |")
        print("|---|---|---|---|---|---|")
        for meta in STEPS:
            print("| %s | %s | %s | %s | %s | `%s` |" % (
                meta["id"].split("_")[0], meta["id"], meta["title"],
                "HUMAN（签收闸）" if meta["human"] else meta["automation"],
                meta["dry_run_policy"], meta["tool"]))
        return 0
    if args.auto_accept and not args.dry_run:
        print("usage error: --auto-accept is only valid together with --dry-run",
              file=sys.stderr)
        return 3
    if args.force_rerun and not args.resume:
        print("usage error: --force-rerun requires --resume", file=sys.stderr)
        return 3
    if not args.output_dir and not args.list_steps:
        print("usage error: --output-dir is required", file=sys.stderr)
        return 3
    orchestrator = Orchestrator(args)
    try:
        orchestrator.output_dir.mkdir(parents=True, exist_ok=True)
        with (orchestrator.output_dir / STATE_LOCK_NAME).open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise UsageError("Another orchestrator already owns this batch") from error
            if args.force_restart and orchestrator.state_path.exists():
                archive = orchestrator.output_dir / (
                    "states/batch-state-%s.json" % time.strftime("%Y%m%dT%H%M%SZ",
                                                                 time.gmtime()))
                archive.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(orchestrator.state_path, archive)
                orchestrator.state_path.unlink()
            return orchestrator.run()
    except UsageError as error:
        print("usage error: %s" % error, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
