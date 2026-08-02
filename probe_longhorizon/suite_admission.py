from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from probe_longhorizon.admission_schema import (
    ADMISSION_ROOT,
    ARTIFACTS,
    GATE_FAIL,
    GATE_MISSING,
    GATE_PASS,
    GATE_STALE,
    GATE_WARN,
    LONGHORIZON_REQUIRED_GATES,
    admission_artifact_dir,
    gate_freshness_status,
    gate_payload,
    load_json,
    reduce_suite_status,
    suite_json_path,
    suite_sha1,
    write_json,
)
from probe_longhorizon.task_admission import audit_suite


def _load_suite(suite_id: str) -> dict[str, Any]:
    path = suite_json_path(suite_id)
    data = json.loads(path.read_text())
    data["id"] = suite_id
    return data


def _read_task_admission_artifact(suite_id: str) -> dict[str, Any] | None:
    """全库 findings.json 里该题的条目；没有就 None（lint_gate 自己重跑 audit_suite，
    这里只是交叉引用）。优先读 per-suite 的 findings.<suite>.json —— task_admission
    --suite 现在写那个文件，比全量工件更新。"""
    base = ARTIFACTS / "task_audit"
    for path in (base / f"findings.{suite_id}.json", base / "findings.json"):
        findings = load_json(path)
        if not findings:
            continue
        for suite in findings.get("suites") or []:
            if suite.get("suite") == suite_id:
                return suite
    return None


def lint_gate(suite_id: str, suite: dict[str, Any], current_sha1: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    result = audit_suite(suite_id, suite)
    findings_artifact = _read_task_admission_artifact(suite_id)
    review_targets: list[dict[str, Any]] = []
    for issue in result.get("issues") or []:
        sev = getattr(issue, "sev", None)
        rule = getattr(issue, "rule", None)
        msg = getattr(issue, "msg", str(issue))
        if sev in ("E", "W"):
            review_targets.append({
                "kind": "lint",
                "severity": "error" if sev == "E" else "warning",
                "message": msg,
                "source": rule,
                "artifact_ref": "task_admission",
            })
    status = GATE_FAIL if result.get("errors") else (GATE_WARN if result.get("warns") else GATE_PASS)
    artifact_path = str((ARTIFACTS / "task_audit" / "findings.json").relative_to(ARTIFACTS.parent))
    payload = gate_payload(
        status,
        checked_at=datetime.now(timezone.utc).isoformat(),
        suite_id=suite_id,
        suite_sha1=current_sha1,
        artifact_path=artifact_path,
        tier=result.get("tier"),
        errors=result.get("errors", 0),
        warns=result.get("warns", 0),
        kind=result.get("kind"),
        criteria=result.get("criteria"),
        findings_available=bool(findings_artifact),
    )
    return payload, review_targets


def _artifact_gate_from_report(
    suite_id: str,
    current_sha1: str,
    gate_name: str,
    report_path: Path,
    pass_statuses: set[str],
    missing_message: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    report = load_json(report_path)
    if not report:
        return gate_payload(GATE_MISSING, suite_id=suite_id, suite_sha1=current_sha1, message=missing_message), None
    freshness = gate_freshness_status(report, current_sha1)
    if freshness == GATE_STALE:
        return gate_payload(
            GATE_STALE,
            suite_id=suite_id,
            suite_sha1=current_sha1,
            artifact_path=str(report_path.relative_to(ARTIFACTS.parent)),
            report_suite_sha1=report.get("suite_sha1"),
            overall=report.get("overall"),
        ), report
    overall = report.get("overall")
    status = GATE_PASS if overall in pass_statuses else GATE_FAIL
    return gate_payload(
        status,
        suite_id=suite_id,
        suite_sha1=current_sha1,
        artifact_path=str(report_path.relative_to(ARTIFACTS.parent)),
        checked_at=report.get("generated_at"),
        overall=overall,
    ), report


def golden_replay_gate(suite_id: str, current_sha1: str) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
    payload, report = _artifact_gate_from_report(
        suite_id,
        current_sha1,
        "golden_replay",
        ARTIFACTS / "golden_replay" / f"{suite_id}.json",
        {"PASS"},
        "golden replay report missing",
    )
    review_targets: list[dict[str, Any]] = []
    if payload["status"] == GATE_FAIL:
        review_targets.append({
            "kind": "golden_replay",
            "severity": "error",
            "message": f"golden replay overall={payload.get('overall')}",
            "source": "golden_replay",
            "artifact_ref": payload.get("artifact_path"),
        })
    elif payload["status"] == GATE_STALE:
        review_targets.append({
            "kind": "golden_replay",
            "severity": "warning",
            "message": "golden replay report is stale relative to current suite.json",
            "source": "golden_replay",
            "artifact_ref": payload.get("artifact_path"),
        })
    elif payload["status"] == GATE_MISSING:
        review_targets.append({
            "kind": "golden_replay",
            "severity": "warning",
            "message": "golden replay has not been run for this suite",
            "source": "golden_replay",
            "artifact_ref": None,
        })
    return payload, review_targets, report


def flake_gate(suite_id: str, current_sha1: str, replay_report: dict[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    flake = None
    artifact_path = ARTIFACTS / "flake_check" / f"{suite_id}.json"
    report = load_json(artifact_path)
    if report:
        flake = report
    elif isinstance(replay_report, dict):
        embedded = replay_report.get("flake")
        if isinstance(embedded, dict):
            flake = embedded
    if not flake:
        return gate_payload(GATE_MISSING, suite_id=suite_id, suite_sha1=current_sha1,
                            message="flake report missing"), [{
            "kind": "flake",
            "severity": "warning",
            "message": "flake check has not been run for this suite",
            "source": "flake_check",
            "artifact_ref": None,
        }]
    freshness = gate_freshness_status(flake, current_sha1)
    if freshness == GATE_STALE:
        return gate_payload(GATE_STALE, suite_id=suite_id, suite_sha1=current_sha1,
                            artifact_path=str(artifact_path.relative_to(ARTIFACTS.parent)) if artifact_path.exists() else None,
                            report_suite_sha1=flake.get("suite_sha1"),
                            overall=flake.get("overall")), [{
            "kind": "flake",
            "severity": "warning",
            "message": "flake report is stale relative to current suite.json",
            "source": "flake_check",
            "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)) if artifact_path.exists() else None,
        }]
    flaky_count = int(flake.get("flaky_count") or 0)
    status = GATE_PASS if flake.get("overall") in {"STABLE", "PASS"} and flaky_count == 0 else GATE_FAIL
    review_targets: list[dict[str, Any]] = []
    if status != GATE_PASS:
        review_targets.append({
            "kind": "flake",
            "severity": "error",
            "message": f"flake check found {flaky_count} unstable assertion(s)",
            "source": "flake_check",
            "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)) if artifact_path.exists() else "embedded:golden_replay.flake",
        })
    return gate_payload(
        status,
        suite_id=suite_id,
        suite_sha1=current_sha1,
        artifact_path=str(artifact_path.relative_to(ARTIFACTS.parent)) if artifact_path.exists() else "embedded:golden_replay.flake",
        checked_at=flake.get("generated_at"),
        overall=flake.get("overall"),
        rounds=flake.get("rounds"),
        flaky_count=flaky_count,
    ), review_targets


def mutation_gate(suite_id: str, current_sha1: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    artifact_path = admission_artifact_dir(suite_id) / "mutation_gate.json"
    report = load_json(artifact_path)
    if not report:
        legacy_md = ARTIFACTS / "mutation_gate" / "KILL_MATRIX.md"
        return gate_payload(GATE_MISSING, suite_id=suite_id, suite_sha1=current_sha1,
                            message="mutation gate structured report missing",
                            legacy_artifact=str(legacy_md.relative_to(ARTIFACTS.parent)) if legacy_md.exists() else None), [{
            "kind": "mutation",
            "severity": "warning",
            "message": "mutation gate has no per-suite structured report yet",
            "source": "mutation_gate",
            "artifact_ref": str(legacy_md.relative_to(ARTIFACTS.parent)) if legacy_md.exists() else None,
        }]
    freshness = gate_freshness_status(report, current_sha1)
    if freshness == GATE_STALE:
        return gate_payload(
            GATE_STALE,
            suite_id=suite_id,
            suite_sha1=current_sha1,
            artifact_path=str(artifact_path.relative_to(ARTIFACTS.parent)),
            report_suite_sha1=report.get("suite_sha1"),
            overall=report.get("overall"),
        ), [{
            "kind": "mutation",
            "severity": "warning",
            "message": "mutation gate report is stale relative to current suite.json",
            "source": "mutation_gate",
            "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)),
        }]
    m3 = float(report.get("m3_kill_rate") or 0.0)
    status = GATE_PASS if report.get("overall") == "PASS" and m3 >= 1.0 else GATE_FAIL
    review_targets: list[dict[str, Any]] = []
    if status != GATE_PASS:
        review_targets.append({
            "kind": "mutation",
            "severity": "error",
            "message": f"mutation gate overall={report.get('overall')} with M3 kill rate {m3:.0%}",
            "source": "mutation_gate",
            "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)),
        })
    survived_count = int(report.get("survived_count") or 0)
    if survived_count:
        # 非 M3 幸存不是 FAIL（S7 只锚 M3），但每一项都该有结论：
        # mutation_survivor_conclusions.py 出具逐条结论后，无待复核项 → 降为 info；
        # 有待复核项或未出具 → 保持 warning。
        by_mut = report.get("survived_by_mutation") or {}
        breakdown = ", ".join(f"{m}×{n}" for m, n in sorted(by_mut.items())) or f"{survived_count} survivor(s)"
        conclusions = report.get("survivor_conclusions") or {}
        needs = conclusions.get("needs_review")
        conclusions_path = admission_artifact_dir(suite_id) / "MUTATION_SURVIVORS.md"
        if conclusions and conclusions_path.exists() and needs == 0:
            review_targets.append({
                "kind": "mutation_survivors",
                "severity": "info",
                "message": f"mutation survivors all concluded expected ({breakdown}) — see MUTATION_SURVIVORS.md",
                "source": "mutation_survivor_conclusions",
                "artifact_ref": str(conclusions_path.relative_to(ARTIFACTS.parent)),
            })
        elif conclusions and needs:
            review_targets.append({
                "kind": "mutation_survivors",
                "severity": "warning",
                "message": f"{needs} mutation survivor(s) still need human conclusions ({breakdown}) — see MUTATION_SURVIVORS.md",
                "source": "mutation_survivor_conclusions",
                "artifact_ref": str(conclusions_path.relative_to(ARTIFACTS.parent)),
            })
        else:
            review_targets.append({
                "kind": "mutation_survivors",
                "severity": "warning",
                "message": f"non-blocking mutation survivors need per-item conclusions: {breakdown}",
                "source": "mutation_gate",
                "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)),
            })
    return gate_payload(
        status,
        suite_id=suite_id,
        suite_sha1=current_sha1,
        artifact_path=str(artifact_path.relative_to(ARTIFACTS.parent)),
        checked_at=report.get("generated_at"),
        overall=report.get("overall"),
        m3_kill_rate=m3,
        survived_count=report.get("survived_count"),
        survived_by_mutation=report.get("survived_by_mutation"),
    ), review_targets


def human_review_gate(suite_id: str, current_sha1: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    artifact_path = admission_artifact_dir(suite_id) / "human_review.json"
    review = load_json(artifact_path)
    if not review:
        return gate_payload(GATE_MISSING, suite_id=suite_id, suite_sha1=current_sha1,
                            message="human review decision missing"), [{
            "kind": "human_review",
            "severity": "warning",
            "message": "suite admission human review has not been signed off",
            "source": "human_review",
            "artifact_ref": None,
        }]
    review_sha1 = review.get("suite_sha1") or review.get("source_suite_sha1")
    if review_sha1 and review_sha1 != current_sha1:
        return gate_payload(GATE_STALE, suite_id=suite_id, suite_sha1=current_sha1,
                            artifact_path=str(artifact_path.relative_to(ARTIFACTS.parent)),
                            review_suite_sha1=review_sha1,
                            suite_decision=review.get("suite_decision")), [{
            "kind": "human_review",
            "severity": "warning",
            "message": "human review signoff is stale relative to current suite.json",
            "source": "human_review",
            "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)),
        }]
    decision = review.get("suite_decision")
    status = GATE_PASS if decision == "pass" else GATE_FAIL if decision == "fail" else GATE_WARN
    review_targets: list[dict[str, Any]] = []
    if status != GATE_PASS:
        review_targets.append({
            "kind": "human_review",
            "severity": "error" if status == GATE_FAIL else "warning",
            "message": f"human review suite_decision={decision}",
            "source": "human_review",
            "artifact_ref": str(artifact_path.relative_to(ARTIFACTS.parent)),
        })
    return gate_payload(
        status,
        suite_id=suite_id,
        suite_sha1=current_sha1,
        artifact_path=str(artifact_path.relative_to(ARTIFACTS.parent)),
        checked_at=review.get("reviewed_at"),
        reviewer=review.get("reviewer"),
        suite_decision=decision,
    ), review_targets


def build_verdict(suite_id: str) -> dict[str, Any]:
    suite = _load_suite(suite_id)
    current_sha1 = suite_sha1(suite_id)

    # remove 轮双证据检查不在这里重复做：task_admission R17 已作为 lint 规则覆盖，
    # 其 W 级 finding 会经 lint_targets 进入 review_targets。
    lint, lint_targets = lint_gate(suite_id, suite, current_sha1)
    golden, golden_targets, replay_report = golden_replay_gate(suite_id, current_sha1)
    flake, flake_targets = flake_gate(suite_id, current_sha1, replay_report)
    mutation, mutation_targets = mutation_gate(suite_id, current_sha1)
    human, human_targets = human_review_gate(suite_id, current_sha1)

    gates = {
        "lint": lint,
        "golden_replay": golden,
        "flake": flake,
        "mutation": mutation,
        "human_review": human,
    }
    reduced = reduce_suite_status(gates)

    review_targets = [
        *lint_targets,
        *golden_targets,
        *flake_targets,
        *mutation_targets,
        *human_targets,
    ]

    summary = {
        "schema_version": 1,
        "suite_id": suite_id,
        "suite_sha1": current_sha1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": reduced["status"],
        "generic_eval_ready": reduced["generic_eval_ready"],
        "longhorizon_ready": reduced["longhorizon_ready"],
        "policy": {
            "required_gates": list(LONGHORIZON_REQUIRED_GATES),
            "longhorizon_admission_rule": "all required gates must be pass and fresh",
        },
        "gates": gates,
        "blocking_reasons": reduced["blocking_gates"],
        "pending_gates": reduced["pending_gates"],
        "stale_gates": reduced["stale_gates"],
        "warned_gates": reduced["warned_gates"],
        "review_targets": review_targets,
    }
    return summary


def write_summary_markdown(verdict: dict[str, Any], path: Path) -> Path:
    lines = [
        f"# Suite Admission Summary — {verdict['suite_id']}",
        "",
        f"- status: **{verdict['status']}**",
        f"- suite_sha1: `{verdict['suite_sha1']}`",
        f"- generated_at: {verdict['generated_at']}",
        f"- generic_eval_ready: {'yes' if verdict['generic_eval_ready'] else 'no'}",
        f"- longhorizon_ready: {'yes' if verdict['longhorizon_ready'] else 'no'}",
        "",
        "## Gates",
        "",
    ]
    for name, gate in verdict.get("gates", {}).items():
        lines.append(f"- **{name}**: {gate.get('status')}" + (f" — {gate.get('overall')}" if gate.get("overall") else ""))
    if verdict.get("blocking_reasons"):
        lines += ["", "## Blocking reasons", ""]
        lines += [f"- {x}" for x in verdict["blocking_reasons"]]
    if verdict.get("pending_gates"):
        lines += ["", "## Pending gates", ""]
        lines += [f"- {x}" for x in verdict["pending_gates"]]
    if verdict.get("stale_gates"):
        lines += ["", "## Stale gates", ""]
        lines += [f"- {x}" for x in verdict["stale_gates"]]
    if verdict.get("review_targets"):
        lines += ["", "## Review targets", ""]
        for item in verdict["review_targets"]:
            lines.append(f"- [{item.get('severity')}] {item.get('kind')}: {item.get('message')}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def _change_suite_ids() -> list[str]:
    """全部 change suite 的目录名（prompts[0] 带 changes；exemplar 标杆除外）。"""
    out = []
    for d in sorted((ROOT / "benchmarks").iterdir()):
        sj = d / "suite.json"
        if not sj.exists():
            continue
        try:
            suite = json.loads(sj.read_text())
        except Exception:
            continue
        entry = (suite.get("prompts") or [{}])[0]
        if not isinstance(entry.get("changes"), list):
            continue
        tax = suite.get("taxonomy") or {}
        if isinstance(tax, dict) and tax.get("role") == "exemplar":
            continue
        out.append(d.name)
    return out


_GATE_ORDER = ("lint", "golden_replay", "flake", "mutation", "human_review")
_GATE_MARK = {"pass": "✅", "warn": "🟡", "fail": "❌", "missing": "·", "stale": "⏳", "skipped": "·"}


def _blockers(verdict: dict[str, Any]) -> str:
    """一句话说清这题现在缺什么（工作队列语义，不是复述状态）。"""
    todo = []
    for name in _GATE_ORDER:
        g = verdict["gates"].get(name) or {}
        st = g.get("status")
        if st == "pass":
            continue
        if name == "human_review":
            todo.append("人审签字" if st in ("missing", "warn") else f"人审 {st}")
        elif st == "missing":
            todo.append(f"跑 {name}")
        elif st == "stale":
            todo.append(f"重跑 {name}（suite 已改）")
        elif st == "fail":
            todo.append(f"修 {name}")
        elif st == "warn":
            todo.append(f"清 {name} W 项")
    return "、".join(todo) or "—"


def write_fleet_markdown(verdicts: list[dict[str, Any]], path: Path) -> Path:
    order = {"admitted_longhorizon": 0, "stale": 1, "admission_pending": 2,
             "admission_blocked": 3, "generic_eval_ready": 4}
    rows = sorted(verdicts, key=lambda v: (order.get(v["status"], 9), v["suite_id"]))
    counts: dict[str, int] = {}
    for v in rows:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    lines = [
        "# 全库 admission 卡点清单（suite_admission.py --all 自动生成）",
        "",
        f"生成时间：{datetime.now(timezone.utc).isoformat()[:19]}Z　"
        f"状态分布：{'　'.join(f'{k}×{n}' for k, n in sorted(counts.items()))}",
        "",
        "| suite | 状态 | " + " | ".join(_GATE_ORDER) + " | 下一步（卡点） |",
        "|---|---|" + "---|" * len(_GATE_ORDER) + "---|",
    ]
    for v in rows:
        marks = " | ".join(_GATE_MARK.get((v["gates"].get(g) or {}).get("status"), "?")
                           for g in _GATE_ORDER)
        lines.append(f"| {v['suite_id']} | {v['status']} | {marks} | {_blockers(v)} |")
    lines += ["", "图例：✅ pass　🟡 warn　❌ fail　· missing　⏳ stale（suite 改动后未重跑）", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines))
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite")
    ap.add_argument("--all", action="store_true",
                    help="对全部 change suite 生成 verdict，并写全库卡点清单 FLEET.md")
    args = ap.parse_args()
    if not args.suite and not args.all:
        ap.error("需要 --suite <id> 或 --all")

    suite_ids = _change_suite_ids() if args.all else [args.suite]
    verdicts = []
    for sid in suite_ids:
        try:
            verdict = build_verdict(sid)
        except Exception as e:
            print(f"ERROR {sid}: {type(e).__name__}: {e}")
            continue
        out_dir = admission_artifact_dir(sid)
        write_json(out_dir / "verdict.json", verdict)
        write_summary_markdown(verdict, out_dir / "SUMMARY.md")
        verdicts.append(verdict)
        print(f"{verdict['status']:22s} {sid}")

    if args.all and verdicts:
        fleet = write_fleet_markdown(verdicts, ADMISSION_ROOT / "FLEET.md")
        print(f"\n全库卡点清单 → {fleet}")
    elif verdicts:
        out_dir = admission_artifact_dir(verdicts[0]["suite_id"])
        print(f"suite admission verdict → {out_dir / 'verdict.json'}")
        print(f"suite admission summary → {out_dir / 'SUMMARY.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
