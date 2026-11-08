"""Create a reviewable per-atom evaluation plan before any scoring starts."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.evidence_routing import (CODE_KINDS, RUNTIME_KINDS, UNSUPPORTED_RUNTIME_KINDS,
                                      alternative_evidence, common_evidence,
                                      evidence_selection, unresolved_reason)

SCHEMA = "atom-evaluation-plan/v1"
NUMERIC = re.compile(r"\d+(?:\.\d+)?")
UNIVERSAL = re.compile(r"始终|全程|所有|任意|任何|均|每次|always|every|any\b", re.IGNORECASE)
STATIC_FACT = re.compile(
    r"单文件|依赖|源码|源文件|变量|常量|字段|函数|接口|导出|导入|事件监听|代码|脚本|"
    r"localStorage|package|importmap|\b(?:source|file|constant|field|function|variable|import|export)\b", re.IGNORECASE)
RUNTIME_BEHAVIOR = re.compile(
    r"按|移动|命中|伤害|位置|状态|重置|切换|生成|消失|得分|解锁|碰撞|冷却|计时|速度|方向|坐标|血量|耐久|运行|玩家|敌人|"
    r"\b(?:press(?:ed|ing)?|mov(?:e[sd]?|ing)|hit[st]?|damage|position|state|reset[st]?|switch(?:es|ed)?|"
    r"spawn[st]?|disappear[st]?|score|unlock[st]?|collision|cooldown|timer?|speed|direction|coordinates?|"
    r"health|HP|runtime|player|enemy|projectile|velocity)\b", re.IGNORECASE)
# A declaration can contain identifiers such as MAX_HP, audioEnabled or localStorage.
# Actual behavior in the same claim still needs observed evidence.
RUNTIME_ACTION = re.compile(
    r"重载|刷新|播放|发声|听到|按(?:下|住|键|\s*[A-Za-z])|移动|命中|造成伤害|碰撞|递增|减少|增加|消失|重置后|触发后|实际运行|"
    r"\b(?:press(?:ed|ing)?|moves?|moving|hits?|collid(?:es?|ing)|increases?|decreases?|"
    r"disappears?|reload(?:s|ed)?|persists?|plays?|hears?|after\s+reset|at\s+runtime|while\s+running)\b", re.IGNORECASE)
VISUAL_APPEARANCE = re.compile(
    r"画面|可见|外观|颜色|字体|图标|动画|遮挡|视觉|渲染|残影|浮字|镜头|标题|显示|呈现|展示|HUD|布局|旗|形状|图像|截图|"
    r"\b(?:visible|appearance|colou?r|font|icon|animation|rendered|display(?:s|ed)?|title|screenshot|image|layout)\b", re.IGNORECASE)
AUDIO_BEHAVIOR = re.compile(r"声音|音效|音频|\b(?:audio|sound)\b", re.IGNORECASE)
EXACT_GEOMETRY = re.compile(
    r"坐标系|坐标|拓扑|邻接|挂点|刻印(?:的)?(?:精确|局部|相对)?(?:位置|坐标|朝向|对齐)|局部(?:坐标|空间)|精确位置|"
    r"几何(?:精度|测量|约束|误差)|(?:精确|精密|保留|保持).{0,8}几何|几何.{0,8}(?:不变|一致|精确|精度|误差|完全相同)|"
    r"\b(?:coordinates?|topology|adjacency|local\s+(?:space|coordinates?))\b|"
    r"\b(?:exact|precise|preserve[sd]?|retain[sd]?|keep)\b.{0,24}\bgeometr(?:y|ic(?:al)?)\b|"
    r"\bgeometr(?:y|ic(?:al)?)\s+(?:precision|accuracy|measurements?|constraints?|remains?\s+unchanged)\b", re.IGNORECASE)
# Geometry can name a visible object, not a measurement obligation. Remove only
# explicitly excluded assessment scope; prohibitions such as 不得更改拓扑 still bind.
GEOMETRY_EXCLUDED_SCOPE = re.compile(
    r"(?:不重复判定|不要求|不检查|不评估)"
    r"(?:(?!但|然而|不过|同时|而且|并且|且|仍|却|必须|需要|应当|须)[^，,；;。.!?\n])*")
GEOMETRY_NOUN = re.compile(r"几何|\b(?:geometry|geometric)\b", re.IGNORECASE)
GEOMETRY_APPEARANCE_NOUN = re.compile(
    r"基础几何(?=构成|后备)|几何(?=呈|仍呈|外观|轮廓|回退|的可辨识表现)|"
    r"\b(?:geometry|geometric)\b(?=\s+(?:appearance|silhouette|outline|looks?|appears?)\b)", re.IGNORECASE)
SOURCE_DECLARATION = re.compile(
    r"(?:源码|源文件|代码).*(?:声明|定义|使用|导入|导出)|(?:常量|变量|字段)\s*[A-Za-z_]|"
    r"\bsource\b.*\b(?:declares?|defines?|imports?|exports?|uses?)\b|\b(?:constant|field|variable)\b", re.IGNORECASE)
DISPLAYED_TEXT = re.compile(r"文本|文字|文案|教程卡|标签|\b(?:text|label|caption|tutorial\s+card)\b", re.IGNORECASE)


# Process continuity is distinct from a static scene containing a continuous road.
TEMPORAL_OBLIGATION = re.compile(
    r"逐帧|每(?:个)?(?:对应)?(?:模拟|仿真)?帧|"
    r"(?:切换|变化|动画|轨迹|运动|镜头|相机|跟随).{0,24}(?:平滑|连续|突跳|抖动)|"
    r"(?:连续|平滑).{0,12}(?:切换|过渡|动画|轨迹|变化|追踪|跟踪)|"
    r"保持.{0,40}(?:直到|直至)|"
    r"\b(?:each|every)\s+(?:(?:corresponding|simulation)\s+)*frame\b|\bframe[- ]by[- ]frame\b|"
    r"\b(?:follows?|transitions?|moves?|changes?|camera).{0,60}\b(?:smooth(?:ly)?|continuous(?:ly)?|jumps?|shaking)\b|"
    r"\bremains?\s+unchanged\b.{0,80}\buntil\b", re.IGNORECASE)


def classify_claim(atom):
    contract = atom.get("contract") or {}
    expected = str(contract.get("expected") or "")
    observable = str((atom.get("template") or {}).get("observable") or "")
    text = expected + " " + observable
    temporal = ((atom.get("template") or {}).get("throughout")
                or (atom.get("template") or {}).get("temporal_mode")
                or (contract.get("observation") or {}).get("clock"))
    if (STATIC_FACT.search(text) and not RUNTIME_ACTION.search(text) and not temporal
            and (not RUNTIME_BEHAVIOR.search(text) or SOURCE_DECLARATION.search(text))):
        return "static_fact"
    if AUDIO_BEHAVIOR.search(text):
        return "audio_behavior"
    if DISPLAYED_TEXT.search(text) and VISUAL_APPEARANCE.search(text):
        return "visual_appearance"
    geometry_scope = ";".join(GEOMETRY_EXCLUDED_SCOPE.sub("", part) for part in (expected, observable))
    if (EXACT_GEOMETRY.search(geometry_scope)
            or GEOMETRY_NOUN.search(GEOMETRY_APPEARANCE_NOUN.sub("", geometry_scope))):
        return "exact_geometry"
    if NUMERIC.search(text) or temporal:
        return "quantitative_runtime"
    if VISUAL_APPEARANCE.search(text):
        return "visual_appearance"
    if RUNTIME_BEHAVIOR.search(text):
        return "runtime_behavior"
    return "declared_evidence"


def atom_plan(parent, atom):
    contract = atom.get("contract") or {}
    common = common_evidence(atom)
    alternatives = alternative_evidence(atom)
    selection = evidence_selection(atom)
    route = selection["route"]
    unresolved = unresolved_reason(atom)
    errors, warnings, risks = [], [], []
    if not str(contract.get("expected") or "").strip():
        errors.append("missing_expected")
    if not str(contract.get("input_or_trigger") or "").strip():
        errors.append("missing_input_or_trigger")
    if not contract.get("conditions"):
        warnings.append("missing_conditions")
    if not atom.get("source_refs"):
        warnings.append("missing_source_refs")
    if unresolved:
        warnings.append("legacy_unresolved_requires_rubric_review")
    if not common and not alternatives and not unresolved:
        errors.append("missing_evidence_contract")
    if route == "runtime_unsupported":
        warnings.append("capability_gap_runtime_channel_not_captured")
    if parent.get("unresolved"):
        warnings.append("parent_has_unresolved_requirements")
    template = atom.get("template") or {}
    observation = contract.get("observation") or {}
    if template.get("throughout") or template.get("temporal_mode") or observation.get("clock"):
        risks.append("temporal_coverage")
    expected = str(contract.get("expected") or "")
    if TEMPORAL_OBLIGATION.search(expected + " " + str(template.get("observable") or "")) and "temporal_coverage" not in risks:
        risks.append("temporal_coverage")
    if UNIVERSAL.search(expected):
        risks.append("universal_claim")
    if re.search(r"至少|全局|整个|全过程|期间|持续", expected):
        risks.append("window_coverage")
    if NUMERIC.search(expected) or "geometry" in common:
        risks.append("quantitative_measurement")
    if len(common & (RUNTIME_KINDS | CODE_KINDS)) >= 3 and not alternatives:
        warnings.append("review_minimal_evidence")
    claim_type = classify_claim(atom)
    suggested_route = route
    if claim_type == "exact_geometry" and route != "runtime_unsupported":
        route = "runtime_unsupported"
        warnings.append("capability_gap_exact_geometry_requires_measurement")
    if claim_type == "audio_behavior" and route != "runtime_unsupported":
        route = "runtime_unsupported"
        warnings.append("capability_gap_audio_requires_audio_channel")
    if claim_type == "static_fact" and route != "static_source":
        warnings.append("static_fact_declares_runtime_evidence")
    if route == "static_source" and claim_type in {
            "quantitative_runtime", "runtime_behavior", "visual_appearance", "audio_behavior"}:
        route = "runtime_unsupported"
        suggested_route = "runtime_unsupported" if claim_type == "audio_behavior" else "runtime_state"
        errors.append("claim_requires_runtime_evidence_but_contract_is_code_only")
    rationale = {
        "native_visual": "The selected evidence branch requires rendered screenshots.",
        "static_source": "The contract declares only code/source evidence.",
        "runtime_state": "The selected evidence branch requires observed state/event evidence.",
        "runtime_unsupported": "The contract requires evidence outside the available static/native capture channels.",
    }[route]
    shared_execution = atom.get("shared_execution_id")
    grouping_basis = shared_execution or json.dumps(
        [parent["criterion_id"], contract.get("input_or_trigger") or "",
         contract.get("conditions") or [], observation], ensure_ascii=False, sort_keys=True)
    group_eligible = False  # Shared execution does not authorize grouped judgments.
    group_key = (hashlib.sha256(grouping_basis.encode("utf-8")).hexdigest()[:16]
                 if group_eligible else atom["id"])
    grouping = {"eligible": group_eligible, "group_key": group_key,
                "max_group_size": 1, "shared_execution_key": hashlib.sha256(grouping_basis.encode("utf-8")).hexdigest()[:16],
                "basis": ("shared_execution_id" if shared_execution else
                          "same_parent_trigger_window" if group_eligible else "single_atom")}
    return {"atom_id": atom["id"], "criterion_id": parent["criterion_id"],
            "dimension": atom.get("dimension"), "claim_type": claim_type,
            "route": route, "suggested_route": suggested_route, "grouping": grouping,
            "required_evidence": sorted(common), "alternative_evidence": [sorted(route) for route in alternatives],
            "common_evidence": selection["common_evidence"],
            "selected_evidence_route": selection["selected_evidence_route"],
            "selected_evidence": selection["selected_evidence"],
            "static_code_required": route != "runtime_unsupported" and selection["static_code_required"],
            "unresolved_reason": unresolved, "rationale": rationale,
            "risks": risks, "warnings": warnings, "errors": errors}


def plan_specification(spec, spec_sha256):
    parents = spec["detailed_rubrics"]["rubrics"]
    empty_parent_ids = [parent["criterion_id"] for parent in parents if not parent["atoms"]]
    atoms = [atom_plan(parent, atom) for parent in parents
             for atom in parent["atoms"]]
    ids = [atom["atom_id"] for atom in atoms]
    duplicates = sorted(atom_id for atom_id, count in Counter(ids).items() if count > 1)
    errors = [{"atom_id": atom["atom_id"], "errors": atom["errors"]} for atom in atoms if atom["errors"]]
    warnings = [{"atom_id": atom["atom_id"], "warnings": atom["warnings"]} for atom in atoms if atom["warnings"]]
    task = checkpoint = None
    if atoms:
        parts = atoms[0]["atom_id"].split(".")
        if len(parts) >= 2 and parts[1].startswith("cp"):
            task, checkpoint = parts[0], int(parts[1][2:])
    return {"schema": SCHEMA, "spec_sha256": spec_sha256, "task": task, "checkpoint": checkpoint,
            "formal_ranking": False,
            "route_counts": dict(Counter(atom["route"] for atom in atoms)), "atom_count": len(atoms),
            "empty_parent_ids": empty_parent_ids,
            "duplicate_atom_ids": duplicates, "atoms_with_errors": errors,
            "atoms_with_warnings": warnings,
            "ready_for_evaluation": bool(atoms) and not empty_parent_ids and not duplicates and not errors
                                    and all(row["route"] != "runtime_unsupported" for row in atoms),
            "grouping_policy": {"default": "single_atom", "optional_max_group_size": 1, "shared_execution_only": True,
                                "requires_same_route_trigger_window": True,
                                "temporal_or_quantitative_atoms_stay_single": True},
            "atoms": atoms}


def verified_plan_rows(spec, plan):
    generated_rows = plan_specification(spec, "")["atoms"]
    generated = {row["atom_id"]: row for row in generated_rows}
    supplied_rows = plan.get("atoms", [])
    supplied = {row["atom_id"]: row for row in supplied_rows}
    if (len(generated) != len(generated_rows) or len(supplied) != len(supplied_rows)
            or set(generated) != set(supplied)):
        raise ValueError("evaluation plan atom IDs differ from the frozen specification or contain duplicates")
    atoms = {atom["id"]: atom for parent in spec["detailed_rubrics"]["rubrics"] for atom in parent["atoms"]}
    verified = {}
    for atom_id, row in supplied.items():
        route = row.get("route")
        if route not in {"native_visual", "static_source", "runtime_state", "runtime_unsupported"}:
            raise ValueError(f"invalid planned route for {atom_id}")
        original = generated[atom_id]
        if original["route"] == "runtime_unsupported" and route != original["route"]:
            raise ValueError(f"route override cannot bypass unsupported evidence for {atom_id}; repair the specification")
        if route != original["route"] and not (str(row.get("override_reason") or "").strip() and str(row.get("reviewed_by") or "").strip()):
            raise ValueError(f"route override for {atom_id} requires override_reason and reviewed_by")
        branch_supplied = "selected_evidence_route" in row
        branch = row.get("selected_evidence_route")
        # Legacy plans without branch identity can retain their reviewed route. New
        # plans must name a branch; a route alone cannot distinguish two state routes.
        selection = (evidence_selection(atoms[atom_id], route, selected_evidence_route=branch)
                     if branch_supplied else evidence_selection(atoms[atom_id], route))
        changed = (route != original["route"] or
                   selection["selected_evidence_route"] != original["selected_evidence_route"])
        if changed:
            if not (str(row.get("override_reason") or "").strip() and str(row.get("reviewed_by") or "").strip()):
                raise ValueError(f"route override for {atom_id} requires override_reason and reviewed_by")
            if original["route"] == "runtime_unsupported":
                raise ValueError(f"route override cannot bypass unsupported evidence for {atom_id}; repair the specification")
        if "selected_evidence" in row and set(row["selected_evidence"]) != set(selection["selected_evidence"]):
            raise ValueError(f"selected_evidence differs from selected_evidence_route for {atom_id}")
        # A supplied evidence list is descriptive, never a way to change the branch.
        # Recompute capability fields so metadata cannot drop a common AND requirement.
        verified[atom_id] = {**row, **original, **selection}

    return verified


def preserve_reviewed_overrides(plan, output):
    if not output.exists():
        return
    previous = json.loads(output.read_text(encoding="utf-8-sig"))
    previous_atoms = {row["atom_id"]: row for row in previous.get("atoms", [])}
    reviewed = {atom_id: row for atom_id, row in previous_atoms.items()
                if row.get("override_reason") and row.get("reviewed_by")}
    if previous.get("spec_sha256") != plan.get("spec_sha256"):
        if reviewed:
            raise ValueError(f"specification changed; reviewed route overrides in {output} need a fresh review")
        return
    preserved = []
    for row in plan["atoms"]:
        old = reviewed.get(row["atom_id"])
        if old and (old.get("route") != row["route"] or
                    old.get("selected_evidence_route") != row.get("selected_evidence_route")):
            row.update(route=old["route"], override_reason=old["override_reason"],
                       reviewed_by=old["reviewed_by"])
            if "selected_evidence" in old:
                row["selected_evidence"] = old["selected_evidence"]
            if "selected_evidence_route" in old:
                row["selected_evidence_route"] = old["selected_evidence_route"]
            else:
                row.pop("selected_evidence_route", None)
            preserved.append(row["atom_id"])
    if preserved:
        plan["preserved_overrides"] = preserved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--specification", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--spec-root", type=Path, help="Existing frozen specifications to batch-plan")
    parser.add_argument("--output-root", type=Path, help="Per-round plan output directory")
    parser.add_argument("--pattern", default="*.json", help="Specification filename pattern under --spec-root")
    args = parser.parse_args()
    if args.spec_root or args.output_root:
        if not (args.spec_root and args.output_root) or args.specification or args.output:
            parser.error("use either --specification/--output or --spec-root/--output-root")
        plans = []
        skipped = []
        outputs = set()
        for path in sorted(args.spec_root.rglob(args.pattern)):
            raw = path.read_bytes()
            spec = json.loads(raw.decode("utf-8-sig"))
            if "detailed_rubrics" not in spec:
                skipped.append(str(path))
                continue
            plan = plan_specification(spec, hashlib.sha256(raw).hexdigest())
            name = (f"{plan['task']}-cp{plan['checkpoint']:02d}"
                    if plan.get("task") and plan.get("checkpoint") else path.stem)
            if name in outputs:
                raise ValueError(f"multiple specifications map to the same plan name: {name}")
            outputs.add(name)
            output = args.output_root / f"{name}.plan.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            preserve_reviewed_overrides(plan, output)
            plan["atoms"] = list(verified_plan_rows(spec, plan).values())
            plan["route_counts"] = dict(Counter(row["route"] for row in plan["atoms"]))
            plan["ready_for_evaluation"] = plan["ready_for_evaluation"] and not plan["route_counts"].get("runtime_unsupported", 0)
            output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            plans.append(plan)
        print(json.dumps({"plans": len(plans), "atoms": sum(plan["atom_count"] for plan in plans),
                          "ready": sum(plan["ready_for_evaluation"] for plan in plans),
                          "skipped_non_specifications": skipped}, ensure_ascii=False))
        return
    if not (args.specification and args.output):
        parser.error("--specification and --output are required")
    raw = args.specification.read_bytes()
    spec = json.loads(raw.decode("utf-8-sig"))
    plan = plan_specification(spec, hashlib.sha256(raw).hexdigest())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    preserve_reviewed_overrides(plan, args.output)
    plan["atoms"] = list(verified_plan_rows(spec, plan).values())
    plan["route_counts"] = dict(Counter(row["route"] for row in plan["atoms"]))
    plan["ready_for_evaluation"] = plan["ready_for_evaluation"] and not plan["route_counts"].get("runtime_unsupported", 0)
    args.output.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: plan[key] for key in
                      ("atom_count", "route_counts", "ready_for_evaluation")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
