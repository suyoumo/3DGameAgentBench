"""admit_chain.py — 准入链一键执行：按顺序跑门 1–4，挂了立即停并给出诊断。

代替手敲五条命令：

    .venv/bin/python probe_longhorizon/admit_chain.py --suite my_task

执行顺序（任一门不过即停，后门的机时不烧）：
  门 1  task_admission   lint（结构+语义）           目标 E=0 W=0
  门 2  golden_replay    标准答案自检 + 交叉判别     目标全 PASS（--flake N 顺带落 flake 报告）
  门 3  mutation_gate    假遥测变异体                目标 M3 100% kill
  归约  suite_admission  五门合成唯一 verdict

各门工具大多不以退出码报成败，本脚本统一改为读它们的结构化产物判定：
  findings.<suite>.json 的 errors/warns、golden_replay 的退出码、
  mutation_gate.json 的 overall、verdict.json 的 status。

门 5（人审签字）无法也不应自动化——链跑到这里会打印人审命令并退出。
改了 suite.json 后所有门产物按 suite_sha1 自动过期，直接重跑本脚本即可。

浏览器串行纪律：本脚本串行执行各门；不要与别的 replay/mutation 同时跑。

退出码：0 = 全链绿（含人审已签）；1 = 某门失败或人审未签；2 = 用法错误。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "probe_longhorizon"
ARTIFACTS = PROBE / "artifacts"


def run_cmd(title: str, cmd: list[str]) -> str:
    """跑一道门的 CLI，透传尾部输出；返回全部输出文本。"""
    print(f"\n{'=' * 64}\n{title}\n  $ {' '.join(cmd)}\n{'=' * 64}", flush=True)
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    print("\n".join(out.splitlines()[-15:]))
    return out


def gate_lint(suite: str, py: str) -> tuple[bool, str]:
    run_cmd("门 1/4 · lint（task_admission）",
            [py, "probe_longhorizon/task_admission.py", "--suite", suite])
    path = ARTIFACTS / "task_audit" / f"findings.{suite}.json"
    if not path.exists():
        return False, "lint 产物缺失（task_admission 没落盘 findings）"
    payload = json.loads(path.read_text())
    for s in payload.get("suites", []):
        if s.get("suite") == suite:
            n_e, n_w = s.get("errors", 0), s.get("warns", 0)
            if n_e == 0 and n_w == 0:
                return True, ""
            lines = [f"lint E={n_e} W={n_w}，逐条修（每条标了规则号 R*/C*，"
                     f"到 TASK_STANDARD.md / CHANGE_PROTOCOL.md 查含义）："]
            for i in s.get("issues", []):
                lines.append(f"  [{i.get('severity')}] {i.get('rule')} "
                             f"{i.get('crit') or ''}: {i.get('msg')}")
            return False, "\n".join(lines)
    return False, "lint 产物里找不到本题条目"


def gate_replay(suite: str, py: str, flake: int) -> tuple[bool, str]:
    run_cmd(f"门 2/4 · golden replay + 交叉判别（--flake {flake}）",
            [py, "probe_longhorizon/golden_replay.py", "--suite", suite,
             "--flake", str(flake)])
    path = ARTIFACTS / "golden_replay" / f"{suite}.json"
    if not path.exists():
        return False, "replay 产物缺失"
    report = json.loads(path.read_text())
    if report.get("overall") == "PASS":
        return True, ""

    tips = {
        "probe_missing": "golden 没暴露这个字段 → 修 golden；需求没要求这字段 → 修断言",
        "op_failed": "golden 行为不满足断言 → 先确认 golden 符合需求文本；符合则断言阈值/窗口有问题，修断言",
        "evaluation_inconclusive": "sampling=delta 配了普通比较算子（> 等）→ 换 delta_gt/delta_le/increases",
        "software_renderer": "评测环境没拿到 GPU，重跑；不要据此改题",
        "fps_too_low": "帧率地板保护，重跑或调 fps_floor；不要据此改题",
    }
    lines = ["失败明细（标准答案都过不了 = 一定会冤枉模型，必须修到全 PASS）："]
    for cp in report.get("checkpoints", []):
        for a in cp.get("assertions", []):
            if a.get("verdict") in ("FAIL", "UNVERIFIED"):
                reason = a.get("reason") or ""
                lines.append(f"  cp{cp.get('checkpoint')} {a.get('criterion_id')}/"
                             f"{a.get('assertion_id')}: {a.get('verdict')} — {reason}")
                for key, tip in tips.items():
                    if key in reason:
                        lines.append(f"    ↳ {tip}")
                        break
    for x in report.get("cross_discrimination", []) or []:
        if str(x.get("status", "")).upper() not in ("PASS", ""):
            lines.append(f"  交叉判别 {x}: 变更轮没有区分度 → 回去改题（变更不够狠），不是改断言")
    if len(lines) == 1:
        lines.append("（报告无失败断言明细，看上面交叉判别输出）")
    return False, "\n".join(lines)


def gate_mutation(suite: str, py: str) -> tuple[bool, str]:
    run_cmd("门 3/4 · 变异门（mutation_gate，M3 必须 100% kill）",
            [py, "probe_longhorizon/mutation_gate.py", "--suite", suite])
    path = ARTIFACTS / "admission" / suite / "mutation_gate.json"
    if not path.exists():
        return False, "mutation 产物缺失"
    report = json.loads(path.read_text())
    if report.get("overall") == "PASS":
        return True, ""
    m3 = [s["assertion"] for s in report.get("survived", [])
          if s.get("mutation") == "M3_fake_telemetry"]
    lines = ["M3 (fake_telemetry) 幸存 = 假遥测骗过了断言，断言可刷分："]
    lines += [f"  {a}" for a in m3] or ["  （明细见 mutation_gate.md）"]
    lines.append("  ↳ 修法：给这些评分点加行为驱动断言（带 setup 动作 / delta / max_during），"
                 "别只读字段终值")
    return False, "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="准入链一键执行（门 1–4 + 归约，挂了即停给诊断）")
    ap.add_argument("--suite", required=True)
    ap.add_argument("--flake", type=int, default=5, help="golden replay 的 flake 重跑轮数（默认 5）")
    args = ap.parse_args()
    suite = args.suite
    py = sys.executable

    if not (ROOT / "benchmarks" / suite / "suite.json").exists():
        print(f"benchmarks/{suite}/suite.json 不存在。先用 new_suite.py 生成骨架。")
        return 2

    for name, gate in (("门 1 lint", lambda: gate_lint(suite, py)),
                       ("门 2 golden replay", lambda: gate_replay(suite, py, args.flake)),
                       ("门 3 变异门", lambda: gate_mutation(suite, py))):
        ok, diagnosis = gate()
        if not ok:
            print(f"\n❌ {name}挂了：\n{diagnosis}\n\n改完重跑本命令（链从门 1 重新开始，"
                  f"已过的门很便宜）。")
            return 1

    run_cmd("归约 · suite_admission（五门合成唯一 verdict）",
            [py, "probe_longhorizon/suite_admission.py", "--suite", suite])
    verdict_path = ARTIFACTS / "admission" / suite / "verdict.json"
    status = json.loads(verdict_path.read_text()).get("status") if verdict_path.exists() else None

    if status == "admitted_longhorizon":
        print(f"\n✅ {suite}: admitted_longhorizon —— 五门全过，可入榜。造完了。")
        return 0

    print(f"\n门 1–4 全绿。当前 verdict: {status or '（见上面输出）'}")
    print("剩门 5（人审签字，无法自动化——这正是它的意义）：")
    print(f"  .venv/bin/python probe_longhorizon/human_review.py template --suite {suite}")
    print("  # 逐项回答 checklist 后：")
    print(f"  .venv/bin/python probe_longhorizon/human_review.py sign --suite {suite} "
          f"--reviewer <你的名字> --decision pass")
    print(f"  .venv/bin/python probe_longhorizon/suite_admission.py --suite {suite}")
    print("签字前建议：至少 1 次真实模型实跑（run_change_experiment.py），disputed 行逐条有结论。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
