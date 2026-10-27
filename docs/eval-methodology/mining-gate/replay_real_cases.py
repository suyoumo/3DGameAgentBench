#!/usr/bin/env python3
"""Replay the strict all-round overall acceptance gate on real data.

Production uses only real mined files and real mined scores. Without either,
its verdict is INSUFFICIENT_DATA. The optional proxy replay borrows existing
hidden parents, is always marked replay_only=true and
production_acceptance=false, and demonstrates strict round scores, overall_delta,
SOTA and effective judgment rates without becoming production acceptance.

Usage:
    python3 replay_real_cases.py
    python3 replay_real_cases.py --mode production
    python3 replay_real_cases.py --mode replay_only --write-specs

Exit codes: 0 only when every case is a production PASS; 1 when any case is
FAIL; 2 otherwise. Proxy replay always exits 2.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_DATASET_ROOT = Path(os.environ.get("MINING_GATE_DATASET_ROOT", "")) if os.environ.get("MINING_GATE_DATASET_ROOT") else None
DEFAULT_OUT = SCRIPT_DIR / "examples" / "outputs"
DEFAULT_SPEC_DIR = SCRIPT_DIR / "examples" / "proxy_specs"
DEFAULT_MINED_DIR = SCRIPT_DIR / "examples" / "inputs"

CASES = (
    {"task": "T013", "group": "7组", "documented_suggested": 9, "note": "hidden 少、opus5.5 饱和（0.99）"},
    {"task": "T089", "group": "8组", "documented_suggested": 8, "note": "饱和 + 已有 7 个 hidden（opus5.5 1.00）"},
    {"task": "T068", "group": "3组", "documented_suggested": 4, "note": "UNVERIFIABLE 高（约 42-48%），历史无 hidden"},
)
VERDICT_EXIT = {"PASS": 0, "FAIL": 1, "INSUFFICIENT_DATA": 2}
TRACKS = ("public_sharpened", "hidden_implicit")
CATEGORIES = ("adversarial", "implicit_consistency", "regression_break", "regression_break", "implicit_common_sense")
SIMPLE_METRICS = (
    "effective_min",
    "delta_min",
    "sota_max",
    "mined_absolute_max",
    "target_mined_count",
    "public_average",
    "merged_average",
    "mined_average",
    "delta",
    "public_overall",
    "overall",
    "overall_score",
    "sota_model",
    "sota_score",
    "overall_delta",
    "mined_count",
    "public_baseline_complete",
    "acceptance_scope",
    "sota_band_verified",
    "overall_delta_verified",
    "unverifiable_sensitivity",
    "mismatch_count",
    "mismatches",
)


def log(message: str) -> None:
    print(f"[replay] {message}", file=sys.stderr)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def sha256_file(path: Path) -> str | None:
    try:
        return __import__("hashlib").sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def load_gate_config(dataset_root: Path) -> dict[str, Any]:
    try:
        import gate_config
    except ImportError as exc:
        raise SystemExit(f"缺少 gate_config.py（应与本脚本同目录）：{exc}") from exc
    return gate_config.load_config(path=None, overrides={"dataset_root": str(dataset_root)})


def stage_runner(stage: str):
    module_name = "gate_stage1" if stage == "stage1" else "gate_stage2"
    entry = "run_stage1" if stage == "stage1" else "run_stage2"
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        return None, f"缺少模块 {module_name}：{exc}"
    runner = getattr(module, entry, None)
    if runner is None:
        return None, f"模块 {module_name} 未提供 {entry}()"
    return runner, None


def submission_paths(dataset_root: Path, group: str, task: str) -> tuple[Path, Path]:
    base = dataset_root / "分工包" / group / "提交"
    return base / f"{task}.decomposition.json", base / f"{task}.score.json"


def last_round(rounds: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    if not rounds:
        return None
    try:
        return max(rounds, key=lambda item: int(item.get("round") or 0))
    except (TypeError, ValueError):
        return rounds[-1]


def hidden_parents_of(decomposition: Mapping[str, Any]) -> list[dict[str, Any]]:
    round_doc = last_round(decomposition.get("rounds") or [])
    if not round_doc:
        return []
    return [dict(parent) for parent in round_doc.get("hidden_parents") or [] if isinstance(parent, dict)]


def decomposition_weights(decomposition: Mapping[str, Any]) -> dict[str, float]:
    weights: dict[str, float] = {}
    for round_doc in decomposition.get("rounds") or []:
        for key in ("parents", "hidden_parents"):
            for parent in round_doc.get(key) or []:
                if not isinstance(parent, dict):
                    continue
                parent_id = str(parent.get("parent_id") or "")
                if not parent_id:
                    continue
                try:
                    weights[parent_id] = float(parent.get("weight", 1))
                except (TypeError, ValueError):
                    weights[parent_id] = 1.0
    return weights


def score_last_round(score: Mapping[str, Any]) -> Mapping[str, Any] | None:
    return last_round(score.get("rounds") or [])


def proxy_spec(
    proxy_parents: Sequence[Mapping[str, Any]],
    *,
    task: str,
    group: str,
    round_no: int,
    decomposition_rel: str,
) -> dict[str, Any]:
    parents: list[dict[str, Any]] = []
    for index, parent in enumerate(proxy_parents):
        item = dict(parent)
        text = str(item.get("parent_text") or item.get("parent_name") or item.get("parent_id"))
        quote = text.splitlines()[-1][:160] if text else ""
        item["origin"] = "hidden"
        item["mined_track"] = TRACKS[index % len(TRACKS)]
        item["category"] = CATEGORIES[index % len(CATEGORIES)]
        item.setdefault("weight", 1)
        item["would_fail"] = {
            "evidence_refs": [{"file": decomposition_rel, "quote": quote}],
            "proxy": "replay_only: 借用已有 hidden 父项原文，非真实挖掘取证",
        }
        item["atoms"] = [dict(atom) for atom in item.get("atoms") or [] if isinstance(atom, dict)]
        parents.append(item)
    return {
        "schema_version": "rubric-mined/v1",
        "task_key": task,
        "group": group,
        "rounds": [{"round": round_no, "hidden_parents": parents}],
        "notes": "REPLAY_ONLY proxy：仅演示逐轮 strict 分数、overall_delta、SOTA 与有效判定率，不得用于验收、提交或排名。",
    }


def strict_parent_score(parent: Mapping[str, Any]) -> float | None:
    verdicts = [
        str(atom.get("verdict") or "").strip().upper()
        for atom in parent.get("atoms") or []
        if isinstance(atom, Mapping)
    ]
    if any(verdict in {"FAIL", "PARTIAL"} for verdict in verdicts):
        return 0.0
    if not verdicts or any(verdict != "PASS" for verdict in verdicts):
        return None
    return 1.0


def proxy_statistics(
    score: Mapping[str, Any],
    decomposition: Mapping[str, Any],
    proxy_ids: Sequence[str],
) -> dict[str, Any]:
    models = (score_last_round(score) or {}).get("models") or {}
    weights = decomposition_weights(decomposition)
    decomp_rounds = [item for item in decomposition.get("rounds") or [] if isinstance(item, Mapping)]
    score_rounds = {
        int(item.get("round")): item
        for item in score.get("rounds") or []
        if isinstance(item, Mapping) and item.get("round") is not None
    }
    final_round = int((last_round(decomp_rounds) or {}).get("round") or 0)
    wanted = set(proxy_ids)

    def new_bucket() -> dict[str, float]:
        return {"score_sum": 0.0, "measured_weight": 0.0, "declared_weight": 0.0}

    def add(bucket: dict[str, float], weight: float, value: float | None) -> None:
        bucket["declared_weight"] += weight
        if value is not None:
            bucket["score_sum"] += weight * value
            bucket["measured_weight"] += weight

    def merge(target: dict[str, float], source: Mapping[str, float]) -> None:
        for key in target:
            target[key] += source[key]

    def measure(
        specs: Sequence[Mapping[str, Any]],
        scored: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, float]:
        bucket = new_bucket()
        for spec in specs:
            parent_id = str(spec.get("parent_id") or "")
            if not parent_id:
                continue
            weight = float(spec.get("weight", weights.get(parent_id, 1.0)))
            add(bucket, weight, strict_parent_score(scored.get(parent_id, {})))
        return bucket

    def average(bucket: Mapping[str, float]) -> float | None:
        denominator = bucket["measured_weight"]
        return bucket["score_sum"] / denominator if denominator else None

    def effective(bucket: Mapping[str, float]) -> float | None:
        denominator = bucket["declared_weight"]
        return bucket["measured_weight"] / denominator if denominator else None

    buckets = {name: new_bucket() for name in ("public", "mined", "merged")}
    atom_counts = {"unverifiable_atoms": 0, "total_atoms": 0}
    model_metrics: dict[str, Any] = {}
    for model in models:
        public_averages: list[float | None] = []
        merged_averages: list[float | None] = []
        public_rates: list[float | None] = []
        round_scores: list[dict[str, Any]] = []
        trajectory_complete = bool(decomp_rounds)
        for decomp_round in decomp_rounds:
            round_no = int(decomp_round.get("round") or 0)
            block = (score_rounds.get(round_no, {}).get("models") or {}).get(model)
            block = block if isinstance(block, Mapping) else {}
            status = block.get("round_status")
            round_scored = str(status).lower() == "scored" if status is not None else bool(block.get("parents"))
            scored = {
                str(parent.get("parent_id") or ""): parent
                for parent in block.get("parents") or []
                if isinstance(parent, Mapping) and parent.get("parent_id")
            }
            public_specs = [item for item in decomp_round.get("parents") or [] if isinstance(item, Mapping)]
            hidden_specs = [item for item in decomp_round.get("hidden_parents") or [] if isinstance(item, Mapping)]
            proxy_specs = [item for item in hidden_specs if str(item.get("parent_id")) in wanted]
            public = measure(public_specs, scored)
            merged = measure([*public_specs, *hidden_specs, *proxy_specs], scored)
            merge(buckets["public"], public)
            merge(buckets["merged"], merged)
            if round_no == final_round:
                mined = measure(proxy_specs, scored)
                merge(buckets["mined"], mined)
                for spec in proxy_specs:
                    parent = scored.get(str(spec.get("parent_id")), {})
                    atoms = [atom for atom in parent.get("atoms") or [] if isinstance(atom, Mapping)]
                    atom_counts["total_atoms"] += len(atoms)
                    atom_counts["unverifiable_atoms"] += sum(
                        str(atom.get("verdict") or "").strip().upper() not in {"PASS", "PARTIAL", "FAIL"}
                        for atom in atoms
                    )
            public_average = average(public)
            merged_average = average(merged)
            public_averages.append(public_average)
            merged_averages.append(merged_average)
            public_rates.append(effective(public))
            trajectory_complete = trajectory_complete and round_scored
            round_scores.append(
                {
                    "round": round_no,
                    "scored": round_scored,
                    "public_round_score": public_average,
                    "merged_round_score": merged_average,
                    "public_effective_rate": effective(public),
                    "merged_effective_rate": effective(merged),
                }
            )
        public_complete = trajectory_complete and all(value is not None for value in public_averages)
        overall_complete = trajectory_complete and all(value is not None for value in merged_averages)
        public_overall = sum(public_averages) / len(public_averages) if public_complete and public_averages else None
        overall = sum(merged_averages) / len(merged_averages) if overall_complete and merged_averages else None
        public_rate = (
            sum(public_rates) / len(public_rates)
            if trajectory_complete and public_rates and all(rate is not None for rate in public_rates)
            else None
        )
        model_metrics[str(model)] = {
            "round_scores": round_scores,
            "trajectory_complete": trajectory_complete,
            "public_overall_complete": public_complete,
            "overall_complete": overall_complete,
            "public_overall_effective_rate": public_rate,
            "public_overall": public_overall,
            "overall": overall,
            "overall_score": overall,
            "overall_delta": public_overall - overall if public_overall is not None and overall is not None else None,
        }
    comparable = [
        model
        for model, metrics in model_metrics.items()
        if wanted and metrics["overall_complete"]
    ]
    sota_model = max(comparable, key=lambda model: model_metrics[model]["overall"]) if comparable else None
    sota_metrics = model_metrics.get(sota_model, {}) if sota_model else {}
    public_average = average(buckets["public"])
    mined_average = average(buckets["mined"])
    return {
        "public_average": public_average,
        "merged_average": average(buckets["merged"]),
        "mined_average": mined_average,
        "delta": public_average - mined_average if public_average is not None and mined_average is not None else None,
        "public_overall": sota_metrics.get("public_overall"),
        "overall": sota_metrics.get("overall"),
        "overall_score": sota_metrics.get("overall"),
        "sota_model": sota_model,
        "sota_score": sota_metrics.get("overall"),
        "overall_delta": sota_metrics.get("overall_delta"),
        "models": model_metrics,
        "effective_rate": effective(buckets["mined"]),
        "public_effective_rate": effective(buckets["public"]),
        "model_count": len(models),
        **atom_counts,
    }


def inputs(paths: Mapping[str, Path | None]) -> list[dict[str, Any]]:
    result = []
    for role, path in paths.items():
        if path is None:
            continue
        result.append({"role": role, "path": str(path), "sha256": sha256_file(path), "exists": path.is_file()})
    return result


def compact_stage2(report: Mapping[str, Any]) -> dict[str, Any]:
    checks = []
    for check in report.get("checks") or []:
        if not isinstance(check, Mapping):
            continue
        raw_metrics = check.get("metrics") or {}
        metrics = {key: raw_metrics[key] for key in SIMPLE_METRICS if key in raw_metrics}
        for bucket_name, output_key in (("public", "public_effective_rate"), ("mined", "effective_rate")):
            bucket = raw_metrics.get(bucket_name)
            if isinstance(bucket, Mapping) and "effective_rate" in bucket:
                metrics[output_key] = bucket["effective_rate"]
        checks.append(
            {
                "id": check.get("id"),
                "status": check.get("status"),
                "metrics": metrics,
                "errors": list(check.get("errors") or []),
            }
        )
    diagnostics: dict[str, Any] = {}
    consistency = (report.get("diagnostics") or {}).get("consistency")
    if isinstance(consistency, Mapping):
        diagnostics["consistency"] = {
            "status": consistency.get("status"),
            "mismatches": consistency.get("mismatches") or [],
        }
    return {
        "verdict": report.get("verdict", "INSUFFICIENT_DATA"),
        "exit_code": report.get("exit_code", 2),
        "reason": report.get("reason"),
        "next_action": report.get("next_action"),
        "acceptance_scope": report.get("acceptance_scope"),
        "sota_band_verified": report.get("sota_band_verified"),
        "overall_delta_verified": report.get("overall_delta_verified"),
        "checks": checks,
        "diagnostics": diagnostics,
        "replay_only": bool((report.get("provenance") or {}).get("replay_only")),
        "production_acceptance": False,
    }


def run_production(
    case: Mapping[str, Any],
    *,
    dataset_root: Path,
    mined_dir: Path,
    config: dict[str, Any],
) -> dict[str, Any]:
    task, group = case["task"], case["group"]
    decomp_path, score_path = submission_paths(dataset_root, group, task)
    mined_path = mined_dir / f"{task}.{group}.mined.json"
    report: dict[str, Any] = {
        "mode": "production",
        "replay_only": False,
        "production_acceptance": False,
        "task": task,
        "group": group,
        "note": case["note"],
        "documented_suggested": case["documented_suggested"],
        "mined_file": {"path": str(mined_path), "exists": mined_path.is_file()},
        "notes": [],
    }
    if not decomp_path.is_file() or not score_path.is_file():
        report.update(
            verdict="INSUFFICIENT_DATA",
            reason="dataset_files_missing",
            stage1={"skipped": True, "reason": "dataset_files_missing"},
            stage2={"skipped": True, "reason": "dataset_files_missing"},
            inputs=inputs({"decomposition": decomp_path, "score": score_path}),
            exit_code=2,
        )
        return report

    score = read_json(score_path)
    report["inputs"] = inputs({"decomposition": decomp_path, "score": score_path, "mined": mined_path})
    if mined_path.is_file():
        runner, problem = stage_runner("stage1")
        if runner is None:
            report["stage1"] = {"verdict": "INSUFFICIENT_DATA", "error": problem}
        else:
            try:
                report["stage1"] = runner(task=task, group=group, mined_path=mined_path, config=config)
            except Exception as exc:
                report["stage1"] = {"verdict": "INSUFFICIENT_DATA", "error": f"{type(exc).__name__}: {exc}"}
    else:
        report["stage1"] = {
            "skipped": True,
            "reason": "mined_file_absent",
            "verdict": "INSUFFICIENT_DATA",
        }

    runner, problem = stage_runner("stage2")
    if runner is None:
        raw_stage2: dict[str, Any] = {"verdict": "INSUFFICIENT_DATA", "error": problem}
    else:
        try:
            raw_stage2 = runner(
                task=task,
                group=group,
                score_current=score_path,
                score_history=None,
                mined_path=mined_path if mined_path.is_file() else None,
                config=config,
            )
        except Exception as exc:
            raw_stage2 = {"verdict": "INSUFFICIENT_DATA", "error": f"{type(exc).__name__}: {exc}"}
    report["stage2"] = compact_stage2(raw_stage2)

    mined_scored_ids: set[str] = set()
    if mined_path.is_file():
        try:
            spec = read_json(mined_path)
            spec_ids = {
                str(parent.get("parent_id"))
                for round_doc in spec.get("rounds") or []
                for parent in round_doc.get("hidden_parents") or round_doc.get("parents") or []
                if isinstance(parent, Mapping)
            }
            spec_ids |= {
                str(parent.get("parent_id")) for parent in spec.get("parents") or [] if isinstance(parent, Mapping)
            }
            round_doc = score_last_round(score) or {}
            for block in (round_doc.get("models") or {}).values():
                for parent in block.get("parents") or []:
                    if isinstance(parent, Mapping) and str(parent.get("parent_id")) in spec_ids:
                        if strict_parent_score(parent) is not None:
                            mined_scored_ids.add(str(parent.get("parent_id")))
        except Exception as exc:
            report["notes"].append(f"mined 文件无法读取：{type(exc).__name__}: {exc}")

    stage2_verdict = str(raw_stage2.get("verdict") or "INSUFFICIENT_DATA")
    if not mined_path.is_file():
        verdict, reason = "INSUFFICIENT_DATA", "mined_score_unavailable"
        report["notes"].append("没有真实 mined 文件：强制 INSUFFICIENT_DATA，不构造替代输入。")
    elif not mined_scored_ids:
        verdict, reason = "INSUFFICIENT_DATA", "mined_points_not_scored"
    elif stage2_verdict == "PASS":
        verdict, reason = "PASS", "production_pass"
    else:
        verdict = stage2_verdict if stage2_verdict in VERDICT_EXIT else "INSUFFICIENT_DATA"
        reason = "stage2_verdict"
    report["verdict"] = verdict
    report["reason"] = reason
    report["mined_scored_parents"] = sorted(mined_scored_ids)
    report["production_acceptance"] = verdict == "PASS"
    report["exit_code"] = VERDICT_EXIT[verdict]
    return report


def run_replay_only(
    case: Mapping[str, Any],
    *,
    dataset_root: Path,
    spec_dir: Path,
    config: dict[str, Any],
    write_specs: bool,
    dry_run: bool = False,
) -> dict[str, Any]:
    task, group = case["task"], case["group"]
    decomp_path, score_path = submission_paths(dataset_root, group, task)
    report: dict[str, Any] = {
        "mode": "replay_only",
        "replay_only": True,
        "production_acceptance": False,
        "task": task,
        "group": group,
        "note": case["note"],
        "documented_suggested": case["documented_suggested"],
        "verdict_semantics": "replay_only proxy — never an acceptance verdict",
        "notes": ["代理输入仅演示逐轮 strict 分数、overall_delta、SOTA 与有效判定率，禁止用于验收、提交或排名。"],
    }
    if not decomp_path.is_file() or not score_path.is_file():
        report.update(
            verdict="INSUFFICIENT_DATA",
            reason="dataset_files_missing",
            stage2={"skipped": True, "reason": "dataset_files_missing"},
            inputs=inputs({"decomposition": decomp_path, "score": score_path}),
            exit_code=2,
        )
        return report

    decomposition = read_json(decomp_path)
    score = read_json(score_path)
    hidden = hidden_parents_of(decomposition)
    proxy_ids = [str(parent.get("parent_id")) for parent in hidden]
    round_doc = last_round(decomposition.get("rounds") or []) or {}
    round_no = int(round_doc.get("round") or 1)
    decomposition_rel = str(decomp_path.relative_to(dataset_root)) if decomp_path.is_relative_to(dataset_root) else str(decomp_path)
    report["inputs"] = inputs({"decomposition": decomp_path, "score": score_path})
    report["proxy_parent_ids"] = proxy_ids
    report["proxy_statistics"] = proxy_statistics(score, decomposition, proxy_ids)

    if not proxy_ids:
        report.update(
            proxy_available=False,
            reason="no_existing_hidden_parents",
            stage2={"skipped": True, "reason": "no_existing_hidden_parents", "verdict": "INSUFFICIENT_DATA"},
            verdict="INSUFFICIENT_DATA",
            exit_code=2,
        )
        report["notes"].append("该题没有已有 hidden 父项，不能构造代理 mined；仅展示 public 有效判定率。")
        return report

    spec = proxy_spec(hidden, task=task, group=group, round_no=round_no, decomposition_rel=decomposition_rel)
    spec_path = spec_dir / f"{task}.{group}.proxy_mined.json"
    if write_specs:
        write_json(spec_path, spec)
        report["proxy_spec"] = {"path": str(spec_path), "sha256": sha256_file(spec_path)}
    else:
        report["proxy_spec"] = {"path": None, "sha256": None}
    report["proxy_available"] = True
    if dry_run or not write_specs:
        reason = "dry_run_spec_only" if dry_run else "proxy_spec_not_written"
        report.update(
            stage2={"skipped": True, "reason": reason},
            verdict="INSUFFICIENT_DATA",
            reason=reason,
            exit_code=2,
        )
        return report

    runner, problem = stage_runner("stage2")
    if runner is None:
        stage2: dict[str, Any] = {"verdict": "INSUFFICIENT_DATA", "error": problem}
    else:
        try:
            replay_config = dict(config)
            replay_config["replay_only"] = True
            stage2 = runner(
                task=task,
                group=group,
                score_current=score_path,
                score_history=None,
                mined_path=spec_path,
                config=replay_config,
            )
        except Exception as exc:
            stage2 = {"verdict": "INSUFFICIENT_DATA", "error": f"{type(exc).__name__}: {exc}"}
    report["stage2"] = compact_stage2(stage2)
    report["stage2"]["replay_only"] = True
    verdict = str(stage2.get("verdict") or "INSUFFICIENT_DATA")
    report["verdict"] = verdict if verdict in VERDICT_EXIT else "INSUFFICIENT_DATA"
    report["reason"] = "replay_only_proxy"
    report["exit_code"] = 2
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="用真实 T013/T089/T068 数据回放简化验收口径。",
        epilog="生产模式缺少真实 mined/score 时返回 INSUFFICIENT_DATA；代理回放永远不是生产验收。",
    )
    parser.add_argument("--mode", choices=("production", "replay_only", "all"), default="all")
    parser.add_argument("--dataset-root", default=str(DEFAULT_DATASET_ROOT))
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="判定书输出目录")
    parser.add_argument("--mined-dir", default=str(DEFAULT_MINED_DIR), help="真实 mined 文件目录（生产模式）")
    parser.add_argument("--spec-dir", default=str(DEFAULT_SPEC_DIR), help="代理 spec 目录")
    parser.add_argument("--write-specs", action="store_true", help="写入代理 spec（默认行为）")
    parser.add_argument("--no-write-specs", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="只构造代理 spec，不调用 Stage2")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    dataset_root = Path(args.dataset_root).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    spec_dir = Path(args.spec_dir).expanduser().resolve()
    mined_dir = Path(args.mined_dir).expanduser().resolve()
    write_specs = not args.no_write_specs
    try:
        config = load_gate_config(dataset_root)
    except SystemExit:
        raise
    except Exception as exc:
        log(f"配置加载失败：{type(exc).__name__}: {exc}")
        return 2

    modes = ("production", "replay_only") if args.mode == "all" else (args.mode,)
    if args.dry_run:
        modes = ("replay_only",)
    generated_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    summary: dict[str, Any] = {
        "schema_version": "mining-gate-replay/v1",
        "generated_at": generated_at,
        "dataset_root": str(dataset_root),
        "modes": list(modes),
        "environment": {
            "python": sys.version.split()[0],
            "pyyaml_available": bool(getattr(importlib.import_module("gate_config"), "YAML_AVAILABLE", False)),
        },
        "cases": [],
    }
    if not dataset_root.is_dir():
        log(f"数据集根目录不存在：{dataset_root}")
        summary["error"] = "dataset_root_missing"
        write_json(out_dir / "replay_summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2

    for case in CASES:
        for mode in modes:
            if mode == "production":
                result = run_production(case, dataset_root=dataset_root, mined_dir=mined_dir, config=config)
            else:
                result = run_replay_only(
                    case,
                    dataset_root=dataset_root,
                    spec_dir=spec_dir,
                    config=config,
                    write_specs=write_specs,
                    dry_run=args.dry_run,
                )
            result["generated_at"] = generated_at
            path = write_json(out_dir / f"{case['task']}.{case['group']}.{mode}.json", result)
            summary["cases"].append(
                {
                    "task": case["task"],
                    "group": case["group"],
                    "mode": mode,
                    "verdict": result.get("verdict"),
                    "reason": result.get("reason"),
                    "replay_only": result.get("replay_only"),
                    "production_acceptance": result.get("production_acceptance"),
                    "proxy_available": result.get("proxy_available"),
                    "delta": (result.get("proxy_statistics") or {}).get("delta"),
                    "overall_delta": (result.get("proxy_statistics") or {}).get("overall_delta"),
                    "sota_score": (result.get("proxy_statistics") or {}).get("sota_score"),
                    "sota_model": (result.get("proxy_statistics") or {}).get("sota_model"),
                    "effective_rate": (result.get("proxy_statistics") or {}).get("effective_rate"),
                    "output": str(path),
                }
            )
            log(f"{case['task']}/{case['group']} {mode}: {result.get('verdict')} ({result.get('reason')}) -> {path}")

    verdicts = [item.get("verdict") for item in summary["cases"]]
    if not verdicts:
        exit_code = 2
    elif any(verdict == "FAIL" for verdict in verdicts):
        exit_code = 1
    elif all(verdict == "PASS" for verdict in verdicts) and modes == ("production",):
        exit_code = 0
    else:
        exit_code = 2
    summary["exit_code"] = exit_code
    write_json(out_dir / "replay_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
