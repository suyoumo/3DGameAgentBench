#!/usr/bin/env python3
"""Static measurability lint for frozen rubric decomposition artifacts.

Layer-1 probe: flags atoms whose contracts are statically knowable to be
unjudgeable (or fragile) under the scene-harness evidence rules, BEFORE any
browser/model money is spent. Pure structural checks on detailed_rubrics JSON
(frozen spec's `detailed_rubrics` section, or Golden20 accepted_rubrics batches);
imports nothing from the app so it runs from any checkout/branch.

Rules (grounded in app/services/atomic_scene.py EVIDENCE_CAPABILITIES):
  VIDEO_REQUIRES_FRAMES evidence requires video; raw video is archived only, but
                   the judge accepts timestamped rendered frame sequences. Verify
                   acquisition coverage rather than declaring it unmeasurable. [MED]
  TEMPORAL_NO_CLOCK temporal_mode duration/interval/response_delay with
                   observation.clock unspecified — timing relation has no bound
                   clock to be measured against.                 [HIGH]
  THROUGHOUT_NO_STREAM  throughout=true without sampling or event evidence —
                   endpoint snapshots cannot prove the interior of the interval. [HIGH]
  SEQUENCE_NO_ALIGNMENT temporal_mode=sequence without sampling and without
                   event-kind evidence — ordering cannot be established. [MED]
  UNBOUND_TEMPORAL_PROSE explicit interval/coverage language without structured
                   timing metadata. Review the wording; do not infer a route. [MED]
  RESPONSE_DELAY_UNPROVABLE  response_delay is only provable for original
                   page-load (navigation); action-triggered response delay is
                   explicitly non-inferable. Flag unless trigger mentions
                   navigation/page load.                          [MED]
  NO_EVIDENCE_PLAN evidence entries carry no concrete acquisition plan
                   (empty requirement text).                       [LOW]
Informational counters: unresolved fragments, open questions, null weights.

Usage:
  python3 static_measurability_lint.py INPUT [--json-out PATH]
    INPUT = frozen spec JSON (uses .detailed_rubrics) or accepted_rubrics.json
            (uses .batches[].detailed_rubrics), or a bare detailed_rubrics JSON.
Exit code 0 always; the report is the product.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

NAV_HINTS = re.compile(r"导航|页面加载|初始加载|navigation|page.?load|刷新|首次打开", re.I)
INTERVAL_EXPECTATION = re.compile(r"任意时刻|每一帧|\bat all times\b|\bat any (?:time|instant)\b|\bevery frame\b", re.I)
PEAK_COVERAGE = re.compile(r"采样覆盖[^。；\n]{0,24}连续峰值|\bcover[^.;\n]{0,32}consecutive peaks\b", re.I)


def iter_rubric_sets(doc: dict):
    """Yield (batch_label, detailed_rubrics_dict) from any known container."""
    if isinstance(doc.get("detailed_rubrics"), dict):
        yield ("artifact", doc["detailed_rubrics"])
    elif isinstance(doc.get("batches"), list):
        for b in doc["batches"]:
            yield (f"{b.get('task', '?')}/{b.get('batch', '?')}", b["detailed_rubrics"])
    elif isinstance(doc.get("rubrics"), list):
        yield ("artifact", doc)


def lint_atom(atom: dict) -> list[tuple[str, str]]:
    """Return [(rule, detail)] findings for one atom."""
    findings = []
    tpl = atom.get("template") or {}
    contract = atom.get("contract") or {}
    evidence = contract.get("evidence") or []
    kinds = [e.get("kind") for e in evidence if isinstance(e, dict)]
    obs = contract.get("observation") or {}
    clock, sampling = obs.get("clock"), obs.get("sampling")

    if "video" in kinds:
        findings.append(("VIDEO_REQUIRES_FRAMES", "原始 video 不传给 judge；需采集足够的带时间戳截图序列，覆盖不足时 UNKNOWN"))

    tmode = tpl.get("temporal_mode")
    if tmode in ("duration", "interval") and not clock:
        findings.append(("TEMPORAL_NO_CLOCK", f"temporal_mode={tmode} 但 observation.clock 为空，时长/间隔无可绑定时钟"))
    if tmode == "response_delay":
        trig = contract.get("input_or_trigger") or ""
        if not NAV_HINTS.search(trig):
            findings.append(("RESPONSE_DELAY_UNPROVABLE", "response_delay 仅页面加载(navigation)上界可证；动作触发型按规则不可推断"))
    if tmode == "sequence" and not sampling and "event" not in kinds:
        findings.append(("SEQUENCE_NO_ALIGNMENT", "sequence 无采样也无事件证据，先后顺序无法建立"))

    if tpl.get("throughout") and not sampling and "event" not in kinds:
        findings.append(("THROUGHOUT_NO_STREAM", "throughout=true 但无采样/事件流；两端快照不能证明区间内部成立"))

    if not (tmode or tpl.get("throughout")) and (
        INTERVAL_EXPECTATION.search(contract.get("expected") or "")
        or any(PEAK_COVERAGE.search(text or "") for text in (obs.get("start"), obs.get("sampling")))
    ):
        findings.append(("UNBOUND_TEMPORAL_PROSE", "正文要求时序覆盖，但没有结构化时序标记；请核对触发、时钟及采样范围，不自动改规则"))

    if evidence and all(not (e.get("requirement") or "").strip() for e in evidence if isinstance(e, dict)):
        findings.append(("NO_EVIDENCE_PLAN", "evidence 条目没有任何获取方案描述"))
    return findings


SEVERITY = {"VIDEO_REQUIRES_FRAMES": "MED", "TEMPORAL_NO_CLOCK": "HIGH", "THROUGHOUT_NO_STREAM": "HIGH",
            "SEQUENCE_NO_ALIGNMENT": "MED", "RESPONSE_DELAY_UNPROVABLE": "MED",
            "UNBOUND_TEMPORAL_PROSE": "MED", "NO_EVIDENCE_PLAN": "LOW"}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input", type=Path)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()
    doc = json.loads(args.input.read_text(encoding="utf-8"))

    atoms_total = findings = high_atoms = 0
    rule_counts, sev_counts, dim_counts, cat_counts = Counter(), Counter(), Counter(), Counter()
    unresolved_total = open_q_total = null_weight = 0
    rows = []

    for label, dr in iter_rubric_sets(doc):
        for rubric in dr.get("rubrics", []):
            unresolved_total += len(rubric.get("unresolved") or [])
            if rubric.get("weight") is None:
                null_weight += 1
            for atom in rubric.get("atoms", []):
                atoms_total += 1
                open_q_total += len(atom.get("open_questions") or [])
                found = lint_atom(atom)
                if found:
                    findings += len(found)
                    sev = max((SEVERITY.get(r, "LOW") for r, _ in found), key=lambda s: {"LOW": 0, "MED": 1, "HIGH": 2}[s])
                    if sev == "HIGH":
                        high_atoms += 1
                        dim_counts[atom.get("dimension")] += 1
                        cat_counts[atom.get("category")] += 1
                    for rule, detail in found:
                        rule_counts[rule] += 1
                        sev_counts[SEVERITY.get(rule, "LOW")] += 1
                    rows.append({"batch": label, "criterion": rubric.get("criterion_id"),
                                 "atom": atom.get("id"), "dimension": atom.get("dimension"),
                                 "category": atom.get("category"),
                                 "findings": [{"rule": r, "severity": SEVERITY.get(r, "LOW"), "detail": d} for r, d in found]})

    report = {
        "atoms_total": atoms_total,
        "atoms_with_findings": len(rows),
        "atoms_with_high": high_atoms,
        "static_high_risk_rate": round(high_atoms / atoms_total, 4) if atoms_total else None,
        "findings_total": findings,
        "by_rule": dict(rule_counts), "by_severity": dict(sev_counts),
        "high_by_dimension": dict(dim_counts), "high_by_category": dict(cat_counts),
        "unresolved_fragments": unresolved_total, "open_questions": open_q_total,
        "null_weight_rubrics": null_weight,
        "atoms": rows,
    }
    print(json.dumps({k: v for k, v in report.items() if k != "atoms"}, ensure_ascii=False, indent=2))
    print(f"\n高险原子明细（前 20 条）：")
    for row in [r for r in rows if any(f["severity"] == "HIGH" for f in r["findings"])][:20]:
        rules = ",".join(f["rule"] for f in row["findings"])
        print(f"  [{row['batch']}] {row['criterion']} / {row['atom']} ({row['dimension']}/{row['category']}): {rules}")
    if args.json_out:
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n完整报告已写入 {args.json_out}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
