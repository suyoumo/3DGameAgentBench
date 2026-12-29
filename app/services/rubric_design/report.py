"""Read-only source-audit reports and mechanical export migration; no model calls."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from app.services.scene_harness import write_json

from .schema import (DesignRequest, DesignReview, HiddenDraft, PublicDraft,
                     validate_hidden, validate_public)
from .service import discovery_scope, export_requests, fingerprint, validate_design_input


BUCKETS = {
    "kept": "正常保留",
    "source_conflict": "来源冲突（须核对原表及题面）",
    "measurement_only": "纯测量能力缺口",
    "other_revision_or_note": "其他修订或说明（不等同原题有错）",
}


def verified_design(design, raw_input):
    """Validate frozen source binding before presenting findings as reviewed."""
    if fingerprint({k: v for k, v in design.items() if k != "design_sha256"}) != design["design_sha256"]:
        raise ValueError("frozen design changed")
    request = DesignRequest.model_validate(raw_input)
    serialized = request.model_dump(mode="json")
    # Pre-1.5 frozen inputs did not contain this default field. No other field
    # is omitted or normalized differently for the legacy hash check.
    if "discovery_mode" not in raw_input:
        serialized.pop("discovery_mode")
    if (fingerprint(serialized) != design["input_sha256"] or
            request.task_id != design["task_id"] or len(request.rounds) != design["final_checkpoint"]):
        raise ValueError("design input differs from frozen source")
    if "discovery_scope" in design and design["discovery_scope"] != discovery_scope(request):
        raise ValueError("design discovery scope differs from frozen source")
    if ("discovery_scope" in design.get("readiness", {}) and
            design["readiness"]["discovery_scope"] != discovery_scope(request)):
        raise ValueError("design readiness discovery scope differs from frozen source")
    if request.discovery_mode == "three_candidate_exploratory" and "discovery_scope" not in design:
        raise ValueError("three-candidate exploration requires explicit design scope")
    if design["status"] != "REVIEWED_CALIBRATION_DESIGN":
        raise ValueError("design has not passed independent review")
    for track, checks in [
        ("public", {"original_audit", "public_coverage", "no_added_requirements", "testability", "no_duplicates"}),
        ("hidden", {"hidden_fairness", "testability", "no_duplicates", "final_applicability"}),
    ]:
        review = DesignReview.model_validate(design["independent_review"][track])
        if not review.approved or review.issues or set(review.checks) != checks or len(review.checks) != len(checks):
            raise ValueError(f"{track} independent review rejected or incomplete")
    public = PublicDraft.model_validate({k: design[k] for k in ["original_audit", "public_rubrics", "coverage"]})
    hidden = HiddenDraft.model_validate({k: design[k] for k in ["hidden_rubrics", "rejected_ideas"]})
    validate_public(public, request)
    validate_hidden(hidden, public, request)
    return request, public, hidden


def audit_summary(design, raw_input):
    request, public, hidden = verified_design(design, raw_input)
    originals = {(row.checkpoint, r.id): r.text for row in request.rounds for r in row.original_rubrics}
    parents = []
    for row in public.original_audit:
        kinds = {f.kind for f in row.findings}
        if row.disposition == "keep" and not kinds:
            bucket = "kept"
        elif "PROMPT_CONFLICT" in kinds:
            bucket = "source_conflict"
        elif kinds == {"UNSUPPORTED_EVIDENCE"}:
            bucket = "measurement_only"
        else:
            bucket = "other_revision_or_note"
        parents.append({**row.model_dump(mode="json"), "summary_bucket": bucket,
                        "original_text": originals[row.checkpoint, row.criterion_id]})
    counts = Counter(r["summary_bucket"] for r in parents)
    return {"task_id": request.task_id, "design_sha256": design["design_sha256"],
        "status": "REVIEWED_SOURCE_AUDIT", "formal_ranking_ready": False,
        "discovery_scope": discovery_scope(request),
        "interpretation": "分类仅整理已复核发现，不是坏题率。来源冲突可能位于原表与题面之间，也可能在题面组合内部；测量缺口不自动归罪于题目。",
        "original_count": len(parents), "buckets": {key: counts[key] for key in BUCKETS},
        "dispositions": dict(Counter(r.disposition for r in public.original_audit)),
        "testability": {track: dict(Counter(r.testability.status for r in rows))
                        for track, rows in [("public", public.public_rubrics), ("hidden", hidden.hidden_rubrics)]},
        "unresolved_prompt_requirements": sum(r.disposition == "unresolved" for r in public.coverage),
        "parents": parents}


def render_audit(summary):
    lines = [f"# {summary['task_id']} 原始评分点体检", "",
             f"设计 SHA256：`{summary['design_sha256']}`", "", summary["interpretation"], "",
             "设计审查通过不等同实机可测或可正式排名。", "",
             f"发现模式：`{summary['discovery_scope']['discovery_mode']}`；声明候选数：{summary['discovery_scope']['candidate_count']}；发现CP范围：{summary['discovery_scope']['checkpoints']}。", "",
             "| 分类 | 数量 |", "| --- | ---: |"]
    lines += [f"| {label} | {summary['buckets'][key]} |" for key, label in BUCKETS.items()]
    lines += ["", f"题面未决要求：{summary['unresolved_prompt_requirements']}。", ""]
    for row in summary["parents"]:
        lines += [f"## CP{row['checkpoint']:02d} / {row['criterion_id']} · {row['disposition']}", "",
                  f"分类：{BUCKETS[row['summary_bucket']]}", "", "原始评分点：", "", row["original_text"], ""]
        for finding in row["findings"]:
            lines += [f"**{finding['kind']}**", "", f"原表摘录：{finding['rubric_quote']}", ""]
            lines += [f"题面 CP{ref['checkpoint']:02d}：{ref['quote']}\n" for ref in finding["prompt_refs"]]
            lines += [finding["explanation"], "", f"处理建议：{finding['suggested_action']}", ""]
    return "\n".join(lines)


def report_design(source, destination, *, reexport=False):
    """Write a new report directory; optionally restore reviewed fields to exports."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    design = json.loads((source / "design.json").read_text())
    raw_input = json.loads((source / "input.json").read_text())
    request, public, hidden = verified_design(design, raw_input)
    exports = export_requests(public, hidden, request)
    if set(exports) != set(design["decomposition_request_sha256"]):
        raise ValueError("frozen export manifest differs from reviewed rounds")
    for name in exports:
        payload = json.loads((source / "decomposition-requests" / name).read_text())
        validate_design_input(design, payload, allow_capability_gaps=True)
        if name != f"CP{payload['checkpoint']:02d}.json":
            raise ValueError("frozen export checkpoint differs from manifest filename")
    if reexport:
        previous = design
        design = {**previous, "version": "1.5.0", "discovery_scope": discovery_scope(request),
            "decomposition_request_sha256": {name: fingerprint(payload) for name, payload in exports.items()},
            "export_migration": {"source_directory": str(source),
                "source_design_sha256": previous["design_sha256"],
                "source_version": previous["version"], "reviewed_fields_changed": False,
                "reason": "Preserve reviewed hidden observable and public scoring boundary in downstream parent text; no new semantic review or measurability claim."}}
        design.pop("design_sha256")
        design["design_sha256"] = fingerprint(design)
    summary = audit_summary(design, raw_input)
    destination.mkdir(parents=True, exist_ok=False)
    if reexport:
        write_json(destination / "source-design.json", previous)
        write_json(destination / "input.json", raw_input)
        write_json(destination / "design.json", design)
        (destination / "decomposition-requests").mkdir()
        for name, payload in exports.items():
            write_json(destination / "decomposition-requests" / name, payload)
    write_json(destination / "audit-summary.json", summary)
    (destination / "audit-summary.md").write_text(render_audit(summary), encoding="utf-8")
    return summary
