#!/usr/bin/env python3
"""Decide whether a judged task needs the adversarial verify pass.

    needs_verify.py <KEY>      → prints "VERIFY: <reason>" or "SKIP: <reason>" (no model names)

Across the first 68 tasks the verifier changed 115 individual verdicts but never a
retention recommendation (max |ΔSOTA| 0.029), so verification is only worth its cost
near a decision threshold: SOTA near 0.60/0.75/0.85, spread near 0.30/0.40, or a
strong candidate with many unverifiable items.
"""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aggregate as ag  # noqa: E402


def decide(key):
    audit = ag.load_json(ag.OUT / "run_audit.json", {}).get("runs", {})
    review = ag.load_json(ag.OUT / "reviews" / f"{key}.json", None)
    if not review or not review.get("candidates"):
        return "SKIP: 无初审结果"
    blind = ag.load_json(ag.OUT / "_private" / "blind_map.json", {}).get(key, {})
    valid = {}
    for letter, cand in review["candidates"].items():
        run = audit.get(f"{key}|{blind.get(letter)}", {})
        cum, _ = ag.score(cand.get("should_have", []))
        fine = ag.fine_score(cum, ag.score(cand.get("atomic", []))[0], ag.score(cand.get("general", []))[0])
        cum = fine if fine is not None else cum
        if cum is None or run.get("status") in ("INVALID", "LOW_EFFORT"):
            continue
        n_unv = sum(i.get("verdict") == "UNVERIFIABLE" for i in cand.get("should_have", []))
        valid[blind.get(letter)] = (cum, n_unv)
    strong = [valid[m][0] for m in ag.STRONG if m in valid]
    if not strong:
        return "SKIP: 无有效的强模型候选，复核不改变结论"
    sota = max(strong)
    spread = max(v[0] for v in valid.values()) - min(v[0] for v in valid.values()) if len(valid) >= 2 else None
    if 0.55 <= sota < 0.90:
        return f"VERIFY: SOTA {sota:.2f} 靠近难度阈值"
    if spread is not None and 0.20 <= spread <= 0.50:
        return f"VERIFY: 区分度 {spread:.2f} 靠近保留阈值"
    if any(m in ag.STRONG and n >= 3 for m, (_, n) in valid.items()):
        return "VERIFY: 强候选有 ≥3 条无法判定"
    # Leniency audit: a fixed ~1/6 sample is verified regardless of distance from thresholds,
    # so "far from every threshold" is itself checked rather than assumed.
    if int(hashlib.sha256(key.encode()).hexdigest(), 16) % 6 == 0:
        return f"VERIFY: 抽检（约 1/6 的题无论分数都复核，用于度量评审是否偏松；SOTA {sota:.2f}）"
    return f"SKIP: SOTA {sota:.2f}、区分度 {'—' if spread is None else f'{spread:.2f}'} 均远离阈值，复核不会改变结论"


if __name__ == "__main__":
    print(decide(sys.argv[1]))
