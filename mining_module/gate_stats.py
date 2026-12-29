"""Stage 2 scoring helpers: atom scores, weighted means and coverage."""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_STATS_CONFIG: dict[str, Any] = {
    "effective_min": 0.60,
    "delta_min": 0.10,
    # SOTA 参照组：末轮难度带按这组模型的逐个分数判定
    "sota_models": ["opus5.5", "opus5"],
    # 达标需要多少个 SOTA 模型同时 <= stretch_max
    "sota_required_below": 2,
    "stretch_max": 0.65,
    "target_max": 0.75,
    "warning_max": 0.80,
    # 每题至少要有多少个 mined 父项（保证 weakness 覆盖）
    "min_mined_parents": 1,
    # 诊断：overall 不参与判定
    "sota_max": 0.75,
    "mined_absolute_max": 0.60,
    "target_mined_count": 10,
    "unverifiable_sensitivity": 0.5,
    "default_parent_weight": 1.0,
}

_CONFIG_SECTIONS = ("stage2", "stage2_stats", "stats", "thresholds")
_CONFIG_ALIASES = {
    "effective_min": (
        "effective_rate_min",
        "min_effective_rate",
        "effective_min_rate",
        "effective_rate_threshold",
        "min_effective_judgement_rate",
        "min_effective_judgment_rate",
    ),
    "delta_min": ("delta_point_min", "min_delta", "delta_threshold"),
    "unverifiable_sensitivity": (
        "unverifiable_score",
        "unverifiable_credit",
        "unverifiable_value",
    ),
    "default_parent_weight": ("default_weight", "fallback_parent_weight"),
}
_MISSING = object()


def _config_sources(config: Mapping[str, Any] | None) -> Iterable[Mapping[str, Any]]:
    if not isinstance(config, Mapping):
        return
    yield config
    for section in _CONFIG_SECTIONS:
        value = config.get(section)
        if isinstance(value, Mapping):
            yield value


def resolve_setting(
    config: Mapping[str, Any] | None,
    key: str,
    default: Any = None,
    *,
    aliases: Sequence[str] = (),
) -> Any:
    """Read a flat or nested setting, accepting the former key names."""
    fallback = DEFAULT_STATS_CONFIG.get(key, default)
    raw = _MISSING
    for source in _config_sources(config):
        for name in (key, *aliases, *_CONFIG_ALIASES.get(key, ())):
            if name in source:
                raw = source[name]
                break
        if raw is not _MISSING:
            break
    if raw is _MISSING:
        return fallback
    if key not in DEFAULT_STATS_CONFIG:
        return raw
    if key in {"sota_required_below", "min_mined_parents"}:
        if isinstance(raw, bool):
            return fallback
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return fallback
        return value if value > 0 else fallback
    if key == "sota_models":
        if not isinstance(raw, (list, tuple)):
            return fallback
        names = [str(item).strip() for item in raw if str(item).strip()]
        return names or fallback
    if key == "target_mined_count":
        if isinstance(raw, bool):
            return fallback
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return fallback
        return value if value > 0 and float(raw) == value else fallback
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(value):
        return fallback
    if key != "default_parent_weight" and 1.0 < value <= 100.0:
        value /= 100.0
    if key == "default_parent_weight":
        return value if value > 0 else fallback
    return value if 0.0 <= value <= 1.0 else fallback


def stats_config(config: Mapping[str, Any] | None) -> dict[str, Any]:
    return {key: resolve_setting(config, key) for key in DEFAULT_STATS_CONFIG}


MEASURED_VERDICTS = {"PASS": 1.0, "PARTIAL": 0.5, "FAIL": 0.0}


def normalise_verdict(value: Any) -> str:
    return "" if value is None else str(value).strip().upper()


def verdict_to_score(value: Any, unverifiable_as: float | None = None) -> float | None:
    verdict = normalise_verdict(value)
    if verdict in MEASURED_VERDICTS:
        return MEASURED_VERDICTS[verdict]
    if verdict == "UNVERIFIABLE" and unverifiable_as is not None:
        return float(unverifiable_as)
    return None


def parent_measurement(
    parent: Mapping[str, Any],
    weight: Any,
    *,
    unverifiable_sensitivity: float = 0.5,
    default_weight: float = 1.0,
) -> dict[str, Any]:
    """Recompute a strict parent from atoms; supplied parent scores are ignored."""
    try:
        parent_weight = float(weight)
    except (TypeError, ValueError):
        parent_weight = default_weight
    if not math.isfinite(parent_weight) or parent_weight <= 0:
        parent_weight = default_weight

    atoms = parent.get("atoms")
    if not isinstance(atoms, list):
        atoms = []
    measured: list[float] = []
    verdicts: list[str] = []
    unverifiable = 0
    missing = 0
    for atom in atoms:
        verdict = normalise_verdict(atom.get("verdict") if isinstance(atom, Mapping) else None)
        score = verdict_to_score(verdict)
        if score is not None:
            measured.append(score)
        verdicts.append(verdict)
        if verdict == "UNVERIFIABLE":
            unverifiable += 1
        elif verdict_to_score(verdict, unverifiable_sensitivity) is None:
            missing += 1

    has_failure = any(verdict in {"FAIL", "PARTIAL"} for verdict in verdicts)
    has_unmeasured = unverifiable > 0 or missing > 0
    if has_failure:
        score = 0.0
        sensitivity_score = 0.0
    elif has_unmeasured:
        score = None
        sensitivity_score = unverifiable_sensitivity if unverifiable > 0 and missing == 0 else None
    else:
        score = 1.0 if atoms else None
        sensitivity_score = score

    parent_id = parent.get("parent_id", parent.get("id", ""))
    return {
        "parent_id": str(parent_id),
        "weight": parent_weight,
        "score": score,
        "sensitivity_score": sensitivity_score,
        "judged_atoms": len(measured),
        "total_atoms": len(atoms),
        "unverifiable_atoms": unverifiable,
        "missing_atoms": missing,
    }


def weighted_summary(records: Iterable[Mapping[str, Any]], key: str = "score") -> dict[str, Any]:
    """Return a weighted mean and parent-weight effective judgement rate."""
    measured_weight = 0.0
    declared_weight = 0.0
    weighted_score = 0.0
    measured_parents = 0
    total_parents = 0
    for record in records:
        weight = float(record.get("weight", 1.0))
        declared_weight += weight
        total_parents += 1
        score = record.get(key)
        if score is not None:
            measured_weight += weight
            weighted_score += weight * float(score)
            measured_parents += 1
    return {
        "average": weighted_score / measured_weight if measured_weight else None,
        "effective_rate": measured_weight / declared_weight if declared_weight else None,
        "measured_weight": measured_weight,
        "declared_weight": declared_weight,
        "measured_parents": measured_parents,
        "total_parents": total_parents,
    }


def atom_summary(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    judged = 0
    total = 0
    unverifiable = 0
    missing = 0
    for record in records:
        judged += int(record.get("judged_atoms", 0))
        total += int(record.get("total_atoms", 0))
        unverifiable += int(record.get("unverifiable_atoms", 0))
        missing += int(record.get("missing_atoms", 0))
    return {
        "effective_rate": judged / total if total else None,
        "judged_atoms": judged,
        "total_atoms": total,
        "unverifiable_atoms": unverifiable,
        "missing_atoms": missing,
    }


def fixed_model_block(
    models: Mapping[str, Any], names: Sequence[str]
) -> dict[str, Any]:
    """Aggregate a FIXED SOTA model set.

    The SOTA reference must not be chosen by the scores being measured: picking
    "whichever model merged-score is highest" lets the measurement change the
    referee, so the same models anchor every task and every rerun.

    Final-round quantities only need the last round to be scored; overall
    quantities need the whole trajectory.  They are therefore aggregated over
    two different subsets, and a task with a missing earlier round can still be
    judged on its final round instead of collapsing to INSUFFICIENT_DATA.
    """
    present = [name for name in names if name in models]
    missing = [name for name in names if name not in models]
    usable_final = [
        name
        for name in present
        if models[name].get("public_final_score") is not None
        and models[name].get("merged_final_score") is not None
    ]
    usable_overall = [name for name in present if models[name].get("overall_complete")]
    incomplete_final = [name for name in present if name not in usable_final]
    incomplete_overall = [name for name in present if name not in usable_overall]

    def mean_of(key: str, subset: Sequence[str]) -> float | None:
        values = [models[name].get(key) for name in subset]
        values = [float(v) for v in values if v is not None]
        return sum(values) / len(values) if values else None

    per_model_final: dict[str, float | None] = {}
    for name in names:
        entry = models.get(name)
        value = entry.get("merged_final_score") if isinstance(entry, Mapping) else None
        per_model_final[name] = float(value) if value is not None else None

    return {
        "requested": list(names),
        "used": usable_final,
        "missing": missing,
        "incomplete": incomplete_final,
        "overall_used": usable_overall,
        "overall_incomplete": incomplete_overall,
        "per_model_final": per_model_final,
        "public_overall": mean_of("public_overall", usable_overall),
        "overall": mean_of("overall", usable_overall),
        "public_final_score": mean_of("public_final_score", usable_final),
        "merged_final_score": mean_of("merged_final_score", usable_final),
        "final_delta": mean_of("final_delta", usable_final),
        "overall_delta": mean_of("overall_delta", usable_overall),
        "final_public_effective_rate": min(
            (
                models[name]["round_scores"][-1].get("public_effective_rate")
                for name in usable_final
                if models[name].get("round_scores")
                and models[name]["round_scores"][-1].get("public_effective_rate") is not None
            ),
            default=None,
        ),
        "per_model": {
            name: {
                "public_overall": models[name].get("public_overall"),
                "overall": models[name].get("overall"),
                "public_final_score": models[name].get("public_final_score"),
                "merged_final_score": models[name].get("merged_final_score"),
                "final_delta": models[name].get("final_delta"),
                "overall_delta": models[name].get("overall_delta"),
                "final_round_scored": name in usable_final,
            }
            for name in present
        },
    }


def final_band(
    per_model: Mapping[str, float | None],
    *,
    required_below: int,
    stretch_max: float,
    target_max: float,
    warning_max: float,
) -> dict[str, Any]:
    """Classify the SOTA final-round scores by COUNT, not by their mean.

    A mean lets one strong model hide behind another. The rule is:
    at least `required_below` of the configured SOTA models must be at or
    below `stretch_max`.  If that is not met, the task can still pass when every
    SOTA model is at or below `target_max`, or (with a warning) `warning_max`.
    """
    measured = {
        name: float(value) for name, value in per_model.items() if value is not None
    }
    unmeasured = [name for name, value in per_model.items() if value is None]
    below_stretch = sorted(
        name for name, value in measured.items() if value <= stretch_max + 1e-12
    )
    above_target = sorted(
        name for name, value in measured.items() if value > target_max + 1e-12
    )
    above_warning = sorted(
        name for name, value in measured.items() if value > warning_max + 1e-12
    )
    result: dict[str, Any] = {
        "per_model": measured,
        "unmeasured": unmeasured,
        "stretch_max": stretch_max,
        "target_max": target_max,
        "warning_max": warning_max,
        "required_below": required_below,
        "below_stretch": below_stretch,
        "below_stretch_count": len(below_stretch),
        "above_target": above_target,
        "above_warning": above_warning,
        "max_score": max(measured.values()) if measured else None,
        "min_score": min(measured.values()) if measured else None,
        "mean_score": sum(measured.values()) / len(measured) if measured else None,
    }
    if not measured:
        result.update(band="UNMEASURED", reason="final_round_unmeasured")
        return result
    if len(measured) < required_below:
        result.update(band="UNMEASURED", reason="too_few_sota_models_measured")
        return result
    if len(below_stretch) >= required_below:
        result.update(band="STRETCH", reason=None)
        return result
    if not above_target:
        # 所有模型都 <= target_max，但没凑够 required_below 个 <= stretch
        result.update(band="TARGET", reason="stretch_not_reached")
        return result
    if not above_warning:
        result.update(band="WARNING", reason="final_score_above_target_within_warning")
        return result
    result.update(band="FAIL", reason="final_score_above_warning")
    return result


__all__ = [
    "DEFAULT_STATS_CONFIG",
    "MEASURED_VERDICTS",
    "atom_summary",
    "final_band",
    "fixed_model_block",
    "normalise_verdict",
    "parent_measurement",
    "resolve_setting",
    "stats_config",
    "verdict_to_score",
    "weighted_summary",
]
