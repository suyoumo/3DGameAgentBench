from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

VERDICT_WEIGHTS = {"pass": 1.0, "partial": 0.5, "fail": 0.0}
SCORED_VERDICTS = frozenset((*VERDICT_WEIGHTS, "unknown"))


def objective_score(verdicts: Iterable[str | None], *, total: int | None = None) -> dict[str, Any]:
    values = [value if value in SCORED_VERDICTS else None for value in verdicts]
    point_total = len(values) if total is None else total
    counts = Counter(value for value in values if value is not None)
    evaluated = sum(counts.values())
    unknown = counts["unknown"]
    denominator = point_total - unknown
    numerator = counts["pass"] + counts["partial"] * 0.5
    score = round(numerator / denominator, 6) if denominator else None
    return {
        "pass": counts["pass"],
        "partial": counts["partial"],
        "fail": counts["fail"],
        "unknown": unknown,
        "unevaluated": max(0, point_total - evaluated),
        "evaluated": evaluated,
        "total": point_total,
        "numerator": numerator,
        "denominator": denominator,
        "score": score,
    }


def score_text(score: dict[str, Any]) -> str:
    unknown = int(score["unknown"])
    if not score["denominator"]:
        return f"无法计算（{unknown} 个点全部无法判断）"
    numerator = float(score["numerator"])
    numerator_text = str(int(numerator)) if numerator.is_integer() else str(numerator)
    suffix = f"（还有 {score['unevaluated']} 点未评；无法判断 {unknown} 点）"
    return f"{numerator_text}/{score['denominator']}{suffix}"
