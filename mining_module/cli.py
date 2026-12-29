#!/usr/bin/env python3
"""挖掘评分点验收 CLI：stdout 为一份 JSON，退出码为 0/1/2。"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from mining_module.gate_common import EXIT_BY_VERDICT, SCHEMA_VERSION, make_check, make_report
from mining_module.gate_config import CONFIG_FILENAME, ConfigError, canonical_values, config_sha256, load_config

PROG = "arena-mining-gate"
SCRIPT_DIR = Path(__file__).resolve().parent


class UsageError(Exception):
    pass


class InputError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--task", required=True, help="题目编号，如 T013")
    parser.add_argument("--group", required=True, help="组别，如 7组")
    parser.add_argument("--config", help=f"JSON 配置，默认使用脚本同目录的 {CONFIG_FILENAME} 或内置默认值")
    parser.add_argument("--dataset-root", help="覆盖 dataset_root")
    parser.add_argument("--suggestions", help="覆盖 suggestions_path")
    parser.add_argument("--output", help="将同一份 JSON 另存到路径")


def build_parser() -> argparse.ArgumentParser:
    parser = Parser(prog=PROG, description="判断新增 mined 评分点是否达到验收门槛")
    commands = parser.add_subparsers(dest="command", required=True)

    stage1 = commands.add_parser(
        "stage1", help="评分前结构预检",
        description="检查评分点和本地证据。仅在配置中显式开启 validator_enabled 时执行数据集附带的 "
                    "validate_submission.py，请先确认其可信。",
    )
    _common(stage1)
    stage1.add_argument("--mined", required=True, help="rubric-mined/v1 JSON")

    stage2 = commands.add_parser("stage2", help="评分后验收")
    _common(stage2)
    stage2.add_argument("--score-current", required=True, help="本轮评分 JSON")
    stage2.add_argument("--score-history", help="历史评分 JSON，用于增量一致性检查")
    stage2.add_argument("--mined", help="挖掘点 JSON，缺省时返回 INSUFFICIENT_DATA")
    stage2.add_argument("--stretch-max", type=float, help="达标线，默认 0.65")
    stage2.add_argument("--target-max", type=float, help="可接受上限，默认 0.75")
    stage2.add_argument("--warning-max", type=float, help="容忍上限，默认 0.80")
    stage2.add_argument(
        "--required-below",
        type=int,
        help="末轮分数不高于 stretch_max 的 SOTA 模型最少数量，默认 2",
    )
    stage2.add_argument(
        "--sota-model",
        action="append",
        dest="sota_models",
        help="固定 SOTA 模型名，可重复；默认 opus5.5 与 opus5",
    )

    audit = commands.add_parser(
        "audit", help="评分点有效性体检：找出分数不可信、必须先补评分的题"
    )
    audit.add_argument("--task", help="只查单题，如 T063")
    audit.add_argument("--group", help="配合 --task 使用，如 3组")
    audit.add_argument("--config", help=f"配置路径，默认 {CONFIG_FILENAME}")
    audit.add_argument("--dataset-root", help="覆盖 dataset_root")
    audit.add_argument("--output", help="将同一份 JSON 另存到路径")
    audit.add_argument(
        "--round-effective-min",
        type=float,
        help="单轮有效判定率下限，默认取 effective_min（0.60）",
    )
    audit.add_argument(
        "--sota-model",
        action="append",
        dest="sota_models",
        help="要体检的模型名，可重复；默认 opus5.5 与 opus5",
    )
    audit.add_argument(
        "--all-tasks",
        action="store_true",
        help="扫描整个 dataset；省略时需给 --task/--group",
    )
    return parser


def _path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_jsonable(item) for item in sorted(value, key=str)]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _error(stage: str, task: str, group: str, check_id: str, message: str, insufficient: bool = False) -> dict[str, Any]:
    verdict = "INSUFFICIENT_DATA" if insufficient else "FAIL"
    status = verdict
    return make_report(
        stage,
        task,
        group,
        verdict,
        [make_check(check_id, status, errors=[message])],
        diagnostics={"error": message},
    )


def _emit(report: Mapping[str, Any], output: Path | None) -> int:
    payload = _jsonable(report)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if output is not None:
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8")
        except OSError as exc:
            payload = _jsonable(_error(str(report.get("stage") or "cli"), str(report.get("task") or ""), str(report.get("group") or ""), "OUTPUT", f"无法写入输出文件：{exc}"))
            text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    sys.stdout.write(text)
    return int(payload.get("exit_code", EXIT_BY_VERDICT.get(payload.get("verdict"), 1)))


def _inputs(args: argparse.Namespace) -> dict[str, Path | None]:
    result: dict[str, Path | None] = {
        "mined": _path(args.mined) if args.mined else None,
        "score_current": _path(args.score_current) if args.command == "stage2" else None,
        "score_history": _path(args.score_history) if args.command == "stage2" and args.score_history else None,
    }
    required = [("mined", result["mined"])] if args.command == "stage1" else [("score_current", result["score_current"])]
    required += [("score_history", result["score_history"]), ("mined", result["mined"])] if args.command == "stage2" else []
    for name, path in required:
        if path is not None and not path.is_file():
            raise InputError(f"{name} 输入不存在或不是文件：{path}")
    return result


def _dispatch_audit(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    from mining_module.gate_audit import audit_dataset, audit_task
    from mining_module.gate_data import GateConfig

    models = list(config["sota_models"])
    threshold = args.round_effective_min if args.round_effective_min is not None else float(config["effective_min"])
    if not 0 <= threshold <= 1:
        raise ConfigError("--round-effective-min must be between 0 and 1")
    dataset_root = GateConfig.from_config(config).dataset_root

    if args.all_tasks:
        if args.task or args.group:
            raise UsageError("--all-tasks cannot be combined with --task or --group")
        report = audit_dataset(dataset_root, models, round_min=threshold)
        if not report["task_count"]:
            raise InputError(f"No task score files found under {dataset_root}")
        blocked = report["blocked"]
        critical = report["critical"]
        verdict = "FAIL" if blocked or critical else "PASS"
        checks = [
            make_check(
                "AUDIT-1",
                verdict,
                metrics={
                    "task_count": report["task_count"],
                    "summary": report["summary"],
                    "round_effective_min": threshold,
                    "models": models,
                },
                evidence=[
                    f"{item['task']}({item['group']}) rate={item.get('final_effective_rate')}"
                    for item in blocked[:30]
                ],
                errors=[f"blocked:{item['task']}" for item in blocked],
            )
        ]
        return make_report(
            "audit",
            "",
            "",
            verdict,
            checks,
            diagnostics=report,
            provenance={"inputs": [], "config": config, "replay_only": False},
        )

    task = (args.task or "").strip()
    group = (args.group or "").strip()
    if not task or not group:
        raise UsageError("audit requires --all-tasks or both --task and --group")
    score_path = dataset_root / "分工包" / group / "提交" / f"{task}.score.json"
    if not score_path.is_file():
        raise InputError(f"score 文件不存在：{score_path}")
    doc = json.loads(score_path.read_text(encoding="utf-8"))
    report = audit_task(doc, models, round_min=threshold)
    verdict = "FAIL" if report["severity"] in {"BLOCKER", "CRITICAL"} else "PASS"
    checks = [
        make_check(
            "AUDIT-1",
            verdict,
            metrics={
                "task": task,
                "group": group,
                "severity": report["severity"],
                "final_effective_rate": report.get("final_effective_rate"),
                "round_effective_min": threshold,
                "next_action": report.get("next_action"),
                "usable_for_mining": report.get("usable_for_mining"),
            },
            evidence=[str(report["reasons"])],
            errors=list(report["reasons"]) if verdict == "FAIL" else [],
        )
    ]
    return make_report(
        "audit",
        task,
        group,
        verdict,
        checks,
        diagnostics=report,
        provenance={"inputs": [], "config": config, "replay_only": False},
    )


def _dispatch(args: argparse.Namespace, paths: Mapping[str, Path | None], config: dict[str, Any]) -> dict[str, Any]:
    stage = args.command
    if stage == "audit":
        return _dispatch_audit(args, config)
    if stage == "stage1":
        from mining_module.gate_stage1 import run_stage1

        return run_stage1(task=args.task.strip(), group=args.group.strip(), mined_path=paths["mined"], config=config)
    from mining_module.gate_stage2 import run_stage2

    return run_stage2(
        task=args.task.strip(),
        group=args.group.strip(),
        score_current=paths["score_current"],
        score_history=paths["score_history"],
        mined_path=paths["mined"],
        config=config,
    )


def _verdict(checks: Sequence[Mapping[str, Any]]) -> str:
    statuses = {check.get("status") for check in checks}
    if "FAIL" in statuses:
        return "FAIL"
    if "INSUFFICIENT_DATA" in statuses:
        return "INSUFFICIENT_DATA"
    return "PASS"


def _simple_stage1(report: dict[str, Any]) -> dict[str, Any]:
    checks = []
    for original in report.get("checks", []):
        check = dict(original)
        if check.get("id") == "S1-1":
            check["warnings"] = list(check.get("warnings") or []) + list(check.get("errors") or []) + ["挖掘数量仅提示，不参与验收"]
            check["errors"] = []
            check["status"] = "WARN"
        checks.append(check)
    report["checks"] = checks
    report["verdict"] = _verdict(checks)
    report["exit_code"] = EXIT_BY_VERDICT[report["verdict"]]
    if isinstance(report.get("diagnostics"), dict):
        report["diagnostics"]["check_statuses"] = {c["id"]: c["status"] for c in checks}
    return report


def _simple_stage2(report: dict[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
    diagnostics = report.get("diagnostics") or {}
    if diagnostics.get("fatal_error"):
        verdict = report.get("verdict") if report.get("verdict") in EXIT_BY_VERDICT else "FAIL"
        report["checks"] = [make_check("S2", verdict, errors=[str(diagnostics["fatal_error"])])]
        report["diagnostics"] = {"error": diagnostics["fatal_error"]}
        report["exit_code"] = EXIT_BY_VERDICT[verdict]
        return report

    old_checks = {check.get("id"): check for check in report.get("checks", [])}
    summary = diagnostics.get("summary") or {}
    anchor = diagnostics.get("main_anchor") or {}
    model_details = diagnostics.get("models") or {}
    mined = summary.get("mined") or {}

    effective_check = dict(old_checks.get("S2-1") or make_check("S2-1", "INSUFFICIENT_DATA"))
    effective_check["metrics"] = {
        "effective_rate": mined.get("effective_rate"),
        "effective_min": float(config["effective_min"]),
        "public_effective_rate": (summary.get("public") or {}).get("effective_rate"),
        # 保留完整明细：mined 覆盖率、权重构成、原子级统计
        "mined": mined or None,
        "public": summary.get("public") or None,
        "merged": summary.get("merged") or None,
        "mined_atoms": summary.get("mined_atoms") or None,
        "min_mined_parents": anchor.get("min_mined_parents"),
        "public_final_effective_rate": anchor.get("public_final_effective_rate"),
        "mined_count": anchor.get("mined_count"),
    }
    overall_check = dict(old_checks.get("S2-2") or make_check("S2-2", report["verdict"]))
    overall_check["metrics"] = {
        # 主锚：固定 SOTA 模型组的末轮难度带
        "sota_models_requested": anchor.get("sota_models_requested"),
        "sota_models_used": anchor.get("sota_models_used"),
        "sota_models_missing": anchor.get("sota_models_missing"),
        "sota_model_set": anchor.get("sota_model_set"),
        "sota_final_score": anchor.get("sota_final_score"),
        "sota_public_final": anchor.get("sota_public_final"),
        "stretch_max": anchor.get("stretch_max"),
        "target_max": anchor.get("target_max"),
        "warning_max": anchor.get("warning_max"),
        "sota_required_below": anchor.get("sota_required_below"),
        "below_stretch": anchor.get("below_stretch"),
        "below_stretch_count": anchor.get("below_stretch_count"),
        "above_target": anchor.get("above_target"),
        "above_warning": anchor.get("above_warning"),
        "sota_final_max": anchor.get("sota_final_max"),
        "sota_final_min": anchor.get("sota_final_min"),
        "sota_per_model_final": anchor.get("sota_per_model_final"),
        "min_mined_parents": anchor.get("min_mined_parents"),
        "public_final_effective_rate": anchor.get("public_final_effective_rate"),
        "final_band": anchor.get("final_band"),
        "final_round_target_reached": anchor.get("final_round_target_reached"),
        # 诊断：overall 不参与判定
        "public_overall": anchor.get("public_overall"),
        "overall": anchor.get("overall"),
        "overall_score": anchor.get("overall_score"),
        "overall_delta": anchor.get("overall_delta"),
        "overall_delta_ceiling": anchor.get("overall_delta_ceiling"),
        "round_total": anchor.get("round_total"),
        "delta_min": float(config["delta_min"]),
        "sota_model": anchor.get("sota_model"),
        "sota_score": anchor.get("sota_score"),
        "sota_max": float(config["sota_max"]),
        "public_final_score": anchor.get("public_final_score"),
        "merged_final_score": anchor.get("merged_final_score"),
        "final_delta": anchor.get("final_delta"),
        "mining_effective": report.get("mining_effective"),
        "difficulty_target_reached": report.get("difficulty_target_reached"),
        "mined_average": mined.get("average"),
        "mined_score": mined.get("average"),
        "mined_count": anchor.get("mined_count"),
        "target_mined_count": anchor.get("target_mined_count"),
        "acceptance_scope": report.get("acceptance_scope"),
        "overall_delta_verified": report.get("overall_delta_verified"),
        "sota_band_verified": report.get("sota_band_verified"),
        "reason": report.get("reason"),
        "next_action": report.get("next_action"),
    }
    consistency = old_checks.get("S2-4") or make_check("S2-4", "INSUFFICIENT_DATA", errors=["缺少增量一致性结果"])
    report["checks"] = [effective_check, overall_check, consistency]
    if consistency.get("status") == "FAIL":
        report["verdict"] = "FAIL"
    elif consistency.get("status") == "INSUFFICIENT_DATA" and report["verdict"] == "PASS":
        report["verdict"] = "INSUFFICIENT_DATA"
    report["exit_code"] = EXIT_BY_VERDICT[report["verdict"]]
    report["diagnostics"] = {
        "formula": "count(sota_models with merged_final<=stretch_max) >= sota_required_below",
        "formula_details": diagnostics.get("formulas") or {},
        "summary": summary,
        "main_anchor": anchor,
        "models": {
            model: {
                "public_overall": data.get("public_overall"),
                "overall": data.get("overall"),
                "overall_score": data.get("overall_score"),
                "overall_delta": data.get("overall_delta"),
                "overall_complete": data.get("overall_complete"),
                "public_final_score": data.get("public_final_score"),
                "merged_final_score": data.get("merged_final_score"),
                "final_delta": data.get("final_delta"),
                "mined_score": data.get("mined_score"),
                "round_scores": data.get("round_scores") or [],
            }
            for model, data in model_details.items()
        },
        "models_scored": sorted(model_details),
        "mined_parent_ids": diagnostics.get("mined_parent_ids") or [],
        "unverifiable": {
            "primary": "unmeasured",
            "sensitivity_score": config["unverifiable_sensitivity"],
        },
    }
    return report


def _normalize(report: Any, args: argparse.Namespace, config: dict[str, Any], config_path: Path | None) -> dict[str, Any]:
    if not isinstance(report, dict):
        raise TypeError("stage 必须返回 dict")
    report.setdefault("schema_version", SCHEMA_VERSION)
    report["stage"] = args.command
    report["task"] = (getattr(args, "task", None) or "").strip()
    report["group"] = (getattr(args, "group", None) or "").strip()
    verdict = str(report.get("verdict") or "").upper()
    if verdict not in EXIT_BY_VERDICT:
        raise ValueError(f"stage 返回非法 verdict：{verdict!r}")
    report["verdict"] = verdict
    report["exit_code"] = EXIT_BY_VERDICT[verdict]
    provenance = report.get("provenance") if isinstance(report.get("provenance"), dict) else {}
    provenance["config"] = {
        "source": str(config_path) if config_path else "builtin-defaults",
        "sha256": config_sha256(config),
        "values": canonical_values(config),
    }
    provenance.setdefault("replay_only", False)
    report["provenance"] = provenance
    return report


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(raw)
    except UsageError as exc:
        return _emit(_error("cli", "", "", "CLI_USAGE", f"参数错误：{exc}"), None)

    output = _path(args.output) if args.output else None
    try:
        config_path = _path(args.config) if args.config else SCRIPT_DIR / CONFIG_FILENAME
        if not args.config and not config_path.is_file():
            config_path = None
        overrides = {
            "dataset_root": str(_path(args.dataset_root)) if args.dataset_root else None,
            "suggestions_path": (
                str(_path(args.suggestions))
                if getattr(args, "suggestions", None)
                else None
            ),
            "stretch_max": getattr(args, "stretch_max", None),
            "target_max": getattr(args, "target_max", None),
            "warning_max": getattr(args, "warning_max", None),
            "sota_required_below": getattr(args, "required_below", None),
            "sota_models": getattr(args, "sota_models", None),
        }
        config = load_config(config_path, overrides)
        # audit 不需要 score/mined 输入文件，走自己的分发
        if args.command == "audit":
            report = _dispatch_audit(args, config)
        else:
            paths = _inputs(args)
            report = _dispatch(args, paths, config)
        if args.command == "stage1":
            report = _simple_stage1(report)
        elif args.command == "stage2":
            report = _simple_stage2(report, config)
        # audit 自带上报结构，不需要再经过 stage 的简化层
        report = _normalize(report, args, config, config_path)
    except UsageError as exc:
        report = _error(args.command, args.task or "", args.group or "", "CLI_USAGE", str(exc))
    except InputError as exc:
        report = _error(args.command, args.task or "", args.group or "", "INPUT", str(exc), insufficient=True)
    except ConfigError as exc:
        report = _error(args.command, args.task, args.group, "CONFIG", str(exc))
    except FileNotFoundError as exc:
        report = _error(args.command, args.task, args.group, "INPUT", str(exc), insufficient=True)
    except Exception as exc:
        report = _error(args.command, args.task, args.group, "EXCEPTION", f"{type(exc).__name__}: {exc}")
    return _emit(report, output)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(1)
