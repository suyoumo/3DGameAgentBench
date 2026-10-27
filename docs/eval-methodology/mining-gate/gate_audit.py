"""评分点有效性体检：整库扫描，找出"分数不可信"的题。

背景：一道题报告 SOTA 末轮 1.000，但末轮 11 个父项只有 2 个被真正判定过，
这个 1.000 是 18% 覆盖率上的结论。实测题库里有 10 道题落在 0.08~0.46 的
有效率区间，它们不能直接进入挖掘流程，必须先补评分。

本模块不判断"挖掘是否达标"，只回答一个问题：
**这道题当前的分数，是否建立在足够的判定覆盖之上。**
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from gate_stats import parent_measurement, stats_config, weighted_summary

AUDIT_DEFAULTS: dict[str, Any] = {
    "effective_min": 0.60,
    # 低于这个值的轮次记为"覆盖不足"，必须补评分
    "round_effective_min": 0.60,
    # 末轮必须有分，且覆盖率达标
    "require_final_round": True,
}

SEVERITY_ORDER = {"BLOCKER": 0, "CRITICAL": 1, "WARNING": 2, "OK": 3}


def _round_number(round_doc: Mapping[str, Any] | None) -> int | None:
    if not isinstance(round_doc, Mapping):
        return None
    value = round_doc.get("round", round_doc.get("checkpoint"))
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _model_entry(round_doc: Mapping[str, Any], model: str) -> Mapping[str, Any] | None:
    models = round_doc.get("models")
    if not isinstance(models, Mapping):
        return None
    entry = models.get(model)
    return entry if isinstance(entry, Mapping) else None


def _parent_records(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    parents = entry.get("parents")
    if not isinstance(parents, list):
        return []
    records = []
    for parent in parents:
        if not isinstance(parent, Mapping):
            continue
        records.append(parent_measurement(parent, parent.get("weight", 1)))
    return records


def audit_round(round_doc: Mapping[str, Any], models: Sequence[str]) -> dict[str, Any]:
    """Measure how much of one round was actually judged."""
    detail: dict[str, Any] = {}
    worst: float | None = None
    for model in models:
        entry = _model_entry(round_doc, model)
        if entry is None:
            detail[model] = {"measured": False, "reason": "model_absent"}
            continue
        status = str(entry.get("round_status") or "").strip().lower()
        records = _parent_records(entry)
        if not records:
            detail[model] = {"measured": False, "reason": "no_parents", "round_status": status}
            continue
        summary = weighted_summary(records)
        rate = summary["effective_rate"]
        detail[model] = {
            "measured": rate is not None,
            "effective_rate": rate,
            "measured_parents": summary["measured_parents"],
            "total_parents": summary["total_parents"],
            "measured_weight": summary["measured_weight"],
            "declared_weight": summary["declared_weight"],
            "score": summary["average"],
            "round_status": status,
        }
        if rate is not None:
            worst = rate if worst is None else min(worst, rate)
    return {"round": _round_number(round_doc), "worst_effective_rate": worst, "models": detail}


def audit_task(
    score_doc: Mapping[str, Any],
    models: Sequence[str],
    *,
    round_min: float = 0.60,
    require_final: bool = True,
) -> dict[str, Any]:
    """Audit every round of one task for judgment coverage.

    Distinguishes three failure modes that v1 collapsed into "low coverage":

    - ``not_run``     : the round was never executed for that model
    - ``unverifiable``: it ran, but nothing could be judged
    - ``unmeasured``  : atoms exist but all came back UNVERIFIABLE/MISSING

    They need different fixes (rerun vs fix the rubric vs fix the evidence),
    so they must not be reported as one bucket.
    """
    rounds = [
        item for item in (score_doc.get("rounds") or []) if isinstance(item, Mapping)
    ]
    rounds.sort(key=lambda item: _round_number(item) or 0)
    if not rounds:
        return {
            "severity": "BLOCKER",
            "reasons": ["no_rounds"],
            "rounds": [],
            "usable_for_mining": False,
        }

    audited = [audit_round(item, models) for item in rounds]
    reasons: list[str] = []
    bad_rounds: list[int | None] = []
    not_run_rounds: list[int | None] = []
    unverifiable_rounds: list[int | None] = []

    for item in audited:
        rate = item["worst_effective_rate"]
        statuses = {
            info.get("round_status")
            for info in (item["models"] or {}).values()
            if isinstance(info, Mapping)
        }
        if rate is None:
            if statuses and statuses <= {"not_run"}:
                not_run_rounds.append(item["round"])
            elif "unverifiable" in statuses:
                unverifiable_rounds.append(item["round"])
            else:
                bad_rounds.append(item["round"])
            continue
        if rate + 1e-12 < round_min:
            if statuses and statuses <= {"not_run"}:
                not_run_rounds.append(item["round"])
            elif "unverifiable" in statuses:
                unverifiable_rounds.append(item["round"])
            else:
                bad_rounds.append(item["round"])

    if bad_rounds:
        reasons.append("round_effective_rate_below_threshold")
    if unverifiable_rounds:
        reasons.append("round_unverifiable")
    if not_run_rounds:
        reasons.append("round_not_run")

    final = audited[-1]
    final_rate = final["worst_effective_rate"]
    final_models = final["models"] or {}
    final_not_run = bool(final_models) and all(
        (info or {}).get("round_status") == "not_run"
        for info in final_models.values()
        if isinstance(info, Mapping)
    )
    final_unverifiable = any(
        (info or {}).get("round_status") == "unverifiable"
        for info in final_models.values()
        if isinstance(info, Mapping)
    )

    if require_final and (final_rate is None or final_rate + 1e-12 < round_min):
        # 末轮覆盖率不足最严重：末轮锚的分数直接不可用
        severity = "BLOCKER"
        if final_not_run:
            reasons.append("final_round_not_run")
        elif final_unverifiable:
            reasons.append("final_round_unverifiable")
    elif bad_rounds:
        severity = "CRITICAL"
    elif unverifiable_rounds or not_run_rounds:
        severity = "CRITICAL"
    else:
        severity = "OK"

    # 修复动作不同，判定书要给出一条明确指引
    if final_not_run:
        next_action = "rerun_final_round"
    elif final_unverifiable:
        next_action = "fix_rubric_or_evidence_then_rerun"
    elif final_rate is not None and final_rate + 1e-12 < round_min:
        next_action = "complete_atomic_judgement"
    elif severity == "OK":
        next_action = None
    else:
        next_action = "repair_non_final_rounds"

    return {
        "severity": severity,
        "reasons": reasons,
        "final_effective_rate": final_rate,
        "bad_rounds": bad_rounds,
        "unverifiable_rounds": unverifiable_rounds,
        "not_run_rounds": not_run_rounds,
        "round_min": round_min,
        "rounds": audited,
        "next_action": next_action,
        "usable_for_mining": severity == "OK",
    }


def _iter_score_files(root: Path) -> Iterable[Path]:
    """Yield 分工包/*/提交/*.score.json, skipping duplicate historical copies."""
    base = root / "分工包"
    if not base.is_dir():
        base = root
    for path in sorted(base.glob("*/提交/*.score.json")):
        if "24题_chenrunkun" in str(path):
            # 历史重复副本，不计入主口径
            continue
        yield path


def audit_dataset(
    dataset_root: str | Path,
    models: Sequence[str],
    *,
    round_min: float = 0.60,
) -> dict[str, Any]:
    """Scan every task in the dataset and report judgment coverage."""
    root = Path(dataset_root).expanduser()
    results: list[dict[str, Any]] = []
    for path in _iter_score_files(root):
        task_name = path.name.split(".")[0]
        group = path.parent.parent.name
        try:
            score_doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            results.append(
                {
                    "task": task_name,
                    "group": group,
                    "path": str(path),
                    "severity": "BLOCKER",
                    "reasons": ["unreadable_score"],
                    "error": str(exc),
                    "usable_for_mining": False,
                }
            )
            continue
        report = audit_task(score_doc, models, round_min=round_min)
        results.append(
            {"task": task_name, "group": group, "path": str(path), **report}
        )

    summary = {key: 0 for key in SEVERITY_ORDER}
    for item in results:
        summary[item["severity"]] += 1
    return {
        "dataset_root": str(root),
        "models": list(models),
        "round_min": round_min,
        "task_count": len(results),
        "summary": summary,
        "blocked": [item for item in results if item["severity"] == "BLOCKER"],
        "critical": [item for item in results if item["severity"] == "CRITICAL"],
        "warning": [item for item in results if item["severity"] == "WARNING"],
        "tasks": results,
    }


__all__ = [
    "AUDIT_DEFAULTS",
    "SEVERITY_ORDER",
    "audit_dataset",
    "audit_round",
    "audit_task",
]
