"""video_policy — HardBench37 选择性视频录制策略（optimization-video-policy-v1）。

用户裁决（2026-11-16 17:00）：v3 审核 B3「record_video 默认全关（opt-in）」被否决
（审计回放价值 > 墙钟节省），改为**选择性策略**：

  - 基准模型（饱和判定三模型 gpt6astra / opus5.5 / opus5）→ record_video=True 默认开；
  - 其余模型 → record_video=False 默认关，可 CLI / profile 显式覆盖。

证据锚点（全部只读冻结工件，本模块零 API 零凭据零网络）：

  1. 契约证实视频不影响评分：
     ``actor-evidence-v61/app/services/scene_harness.py:861`` —
     "When recording is enabled, whole-scenario video is archived for replay.
      Raw video is NOT attached, decoded or viewable by build, review or judge
      models. Only attached screenshots provide rendered evidence; ..."
     判票消费的模态是 state / event / image / source（截图序列、observe_js、
     事件、源引用），raw video 永不进入 build/review/judge。
  2. 三基准模型清单来源：
     ``saturated-atom-scope.json`` / ``saturated-parent-T095.json``
     （schema ``hardbench(-35)-three-model-saturated-*-scope/v1``）的
     ``required_models = ["opus5.5", "opus5", "gpt6astra"]`` —— 饱和判定
     （pre-frozen common hard subset）基准模型，其整段视频是审计回放通道。
  3. v3 审核结论（``diagnostic-anonymous-code-review-v3/summary.md`` B3）：
     整段录像对 3598 原子判票必要性 = 0（video kind 71/3598 吃的也是截图序列
     "judged frame sequence"），关视频不触碰判票；但全关损失审计回放能力，
     故仅对非基准模型默认关。

覆盖优先级（高 → 低）：
  CLI 覆盖（--record-video / --no-record-video）
    > profile 显式声明（launcher profile 顶层 record_video / policy.record_video）
    > 策略默认（模型名映射）。

基准模型保护：基准模型默认开的视频是审计回放通道，显式关掉需要
``allow_benchmark_off=True``（CLI ``--allow-benchmark-video-off``），否则
``PolicyViolation`` —— 防止一次无声的 CLI 误操作关闭最高审计价值通道。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass

POLICY_SCHEMA = "hardbench37-video-policy/v1"

#: 饱和判定基准模型（视频默认开）。逐字节等于 saturated-*.json required_models。
BENCHMARK_VIDEO_MODELS: tuple[str, ...] = ("gpt6astra", "opus5.5", "opus5")

CONTRACT_EVIDENCE = (
    "actor-evidence-v61/app/services/scene_harness.py:861 — raw video is NOT "
    "attached, decoded or viewable by build, review or judge models; only "
    "attached screenshots provide rendered evidence"
)
SATURATED_SCOPE_EVIDENCE = (
    "saturated-atom-scope.json / saturated-parent-T095.json "
    "(hardbench-three-model-saturated-parent-scope/v1) required_models = "
    "['opus5.5', 'opus5', 'gpt6astra']"
)
USER_RULING = (
    "user ruling 2026-11-16 17:00 — v3 review B3 (record_video default all-off) "
    "REJECTED: audit replay value > wall-clock savings; selective policy adopted: "
    "benchmark models default ON, other models default OFF with CLI override"
)
V3_REVIEW_EVIDENCE = (
    "diagnostic-anonymous-code-review-v3/summary.md B3 — whole-scenario video "
    "necessity = 0 for all 3598 atomic judgments (video kind 71/3598 consumes "
    "the judged screenshot sequence); judgment modalities state/event/image/"
    "source are unaffected by recording"
)

# decision basis 字符串（decision_record 的稳定枚举）
BASIS_BENCHMARK = "benchmark-audit-channel"
BASIS_NON_BENCHMARK = "non-benchmark-default-off"
BASIS_DECLARED = "profile-declared"
BASIS_CLI = "cli-override"


class PolicyViolation(ValueError):
    """策略解析违反了用户裁决的保护性约束（当前唯一：无声关闭基准模型视频）。"""


def is_benchmark_model(model) -> bool:
    """精确匹配基准模型名（仅容忍首尾空白；大小写敏感，语料 id 均为小写）。"""
    return isinstance(model, str) and model.strip() in BENCHMARK_VIDEO_MODELS


def default_record_video(model) -> bool:
    """策略默认：三基准模型 → True（审计回放通道）；其余 → False。"""
    return is_benchmark_model(model)


@dataclass(frozen=True)
class VideoPolicyDecision:
    """一次 record_video 决策及其完整溯源（可整体进审计记录）。"""

    model: str
    record_video: bool
    basis: str                 # 最终生效值来自哪一层
    default: bool              # 策略默认值（映射结果）
    declared: bool | None      # profile 显式声明（无则 None）
    cli_override: bool | None  # CLI 覆盖（无则 None）
    audit_downgrade: bool      # 基准模型被显式关视频（审计通道降级）
    audit_upgrade: bool        # 非基准模型被显式开视频（超出默认的回放通道）

    def decision_record(self) -> dict:
        """可 JSON 落盘的审计记录（schema 版本化 + 证据锚点 + 裁决溯源）。"""
        return {
            "schema": POLICY_SCHEMA,
            "model": self.model,
            "record_video": self.record_video,
            "basis": self.basis,
            "default": self.default,
            "declared": self.declared,
            "cli_override": self.cli_override,
            "audit_downgrade": self.audit_downgrade,
            "audit_upgrade": self.audit_upgrade,
            "benchmark_video_models": list(BENCHMARK_VIDEO_MODELS),
            "provenance": {
                "user_ruling": USER_RULING,
                "contract_evidence": CONTRACT_EVIDENCE,
                "saturated_scope_evidence": SATURATED_SCOPE_EVIDENCE,
                "v3_review_evidence": V3_REVIEW_EVIDENCE,
            },
        }

    def explain(self) -> str:
        if self.basis == BASIS_BENCHMARK:
            why = ("benchmark (saturation-judgment) model: whole-scenario video is "
                   "the highest-value audit replay channel — default ON")
        elif self.basis == BASIS_NON_BENCHMARK:
            why = ("non-benchmark model: raw video is never consumed by build/review/"
                   "judge (scene_harness.py:861) — default OFF, screenshots/state/"
                   "events/source unaffected; override via --record-video")
        elif self.basis == BASIS_DECLARED:
            why = "explicit profile declaration overrides the model-name default"
        else:
            why = "explicit CLI override wins over profile and default"
        if self.audit_downgrade:
            why += "; AUDIT DOWNGRADE: benchmark model recording explicitly disabled"
        if self.audit_upgrade:
            why += "; audit upgrade: replay channel enabled beyond the default"
        return (f"model={self.model!r} record_video={self.record_video} "
                f"(basis={self.basis}, default={self.default}) — {why}")


def resolve_record_video(model, *, declared=None, cli_override=None,
                         allow_benchmark_off=False) -> VideoPolicyDecision:
    """解析生效的 record_video。

    优先级：cli_override > declared > 模型名默认。
    类型严格：declared / cli_override 只接受 bool 或 None。

    基准模型保护：基准模型 + 生效值 False 且未 allow_benchmark_off →
    PolicyViolation（裁决把三基准模型的视频定为审计回放通道，不允许无声关闭）。
    """
    if not isinstance(model, str) or not model.strip():
        raise PolicyViolation(
            "video policy requires a non-empty model name "
            f"(got {model!r}); resolve it from manifest tasks[].model "
            "or declare it in the profile")
    for name, value in (("declared", declared),
                        ("cli_override", cli_override)):
        if value is not None and type(value) is not bool:
            raise PolicyViolation(
                f"video policy {name} must be a boolean or None (got {value!r})")
    model = model.strip()
    fallback = default_record_video(model)
    if cli_override is not None:
        value, basis = cli_override, BASIS_CLI
    elif declared is not None:
        value, basis = declared, BASIS_DECLARED
    else:
        value, basis = fallback, (BASIS_BENCHMARK if fallback
                                  else BASIS_NON_BENCHMARK)
    benchmark = is_benchmark_model(model)
    audit_downgrade = benchmark and value is False
    if audit_downgrade and not allow_benchmark_off:
        raise PolicyViolation(
            f"model {model!r} is a benchmark (saturation-judgment) model: its "
            f"whole-scenario video is the audit replay channel and stays ON by "
            f"user ruling 2026-11-16 17:00. Disabling it requires an explicit "
            f"acknowledgment (--allow-benchmark-video-off / "
            f"allow_benchmark_off=True); the decision will be recorded as an "
            f"audit downgrade.")
    audit_upgrade = (not benchmark) and value is True and basis in (
        BASIS_DECLARED, BASIS_CLI)
    return VideoPolicyDecision(
        model=model, record_video=value, basis=basis, default=fallback,
        declared=declared, cli_override=cli_override,
        audit_downgrade=audit_downgrade, audit_upgrade=audit_upgrade)


# ------------------------------------------------------------------ CLI 面

def add_cli_arguments(parser: argparse.ArgumentParser) -> None:
    """把视频策略 CLI 覆盖参数加进一个 argparse parser（与既有参数共存）。"""
    override = parser.add_mutually_exclusive_group()
    override.add_argument(
        "--record-video", action="store_true", default=None,
        help="override the video policy: record whole-scenario video this run")
    override.add_argument(
        "--no-record-video", dest="record_video", action="store_false",
        help="override the video policy: disable video recording this run "
             "(benchmark models additionally require --allow-benchmark-video-off)")
    parser.add_argument(
        "--allow-benchmark-video-off", action="store_true",
        help="explicitly acknowledge disabling video on a benchmark "
             "(saturation-judgment) model — an audit downgrade")


def cli_override_from_args(args) -> tuple[bool | None, bool]:
    """从已解析的 args 提取 (cli_override, allow_benchmark_off)。"""
    override = getattr(args, "record_video", None)
    allow = bool(getattr(args, "allow_benchmark_video_off", False))
    if override is not None:
        override = bool(override)
    return override, allow


def main(argv=None) -> int:
    """独立 CLI：解析策略并打印 decision record（供 manifest 作者与运维）。"""
    parser = argparse.ArgumentParser(
        prog="video_policy",
        description="HardBench37 selective video-recording policy resolver",
        allow_abbrev=False)
    parser.add_argument("--model", required=True,
                        help="evaluated model name (e.g. opus5.5 / opus5 / "
                             "gpt6astra / any non-benchmark model id)")
    add_cli_arguments(parser)
    parser.add_argument("--declared", choices=["on", "off"], default=None,
                        help="profile-declared record_video value to resolve "
                             "against (on/off)")
    parser.add_argument("--explain", action="store_true",
                        help="print the human-readable explanation too")
    args = parser.parse_args(argv)
    cli_override, allow = cli_override_from_args(args)
    declared = (args.declared == "on") if args.declared is not None else None
    try:
        decision = resolve_record_video(
            args.model, declared=declared, cli_override=cli_override,
            allow_benchmark_off=allow)
    except PolicyViolation as error:
        print(f"video policy violation: {error}", file=sys.stderr)
        return 2
    print(json.dumps(decision.decision_record(), indent=2, ensure_ascii=True))
    if args.explain:
        print(decision.explain())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
