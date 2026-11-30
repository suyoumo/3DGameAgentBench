"""Cross-tabulate rubric evidence types against real evaluation outcomes.

    python scripts/type_outcome_matrix.py <6组58题归档> <spec-root> --output <dir>

The archive supplies each atom's evidence/type; the shard reports supply what actually happened:
a verdict (PASS/FAIL/UNKNOWN), a judge disagreement, or a task that could not be measured and why.
The result says which evaluator capability is failing, not which model scored well.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

EVIDENCE_LABEL = {"state": "state", "event": "event", "geometry": "geometry", "image": "image",
                  "video": "video", "audio": "audio", "source": "source", "code": "source",
                  "hud": "image", "console": "event", "runtime": "state"}
TEMPORAL_HINT = ("持续", "始终", "全程", "中途", "整个", "每帧", "不停", "不断", "连续",
                 "throughout", "during", "remains", "keeps", "over time")
NUMERIC_HINT = re.compile(r"\d+(?:\.\d+)?\s*(?:ms|毫秒|秒|s\b|像素|px|%|度|米|m\b)")
VERDICT_LINE = re.compile(r"^(?P<atom>[^\[\]]+?) \[(?P<status>PASS|FAIL|UNKNOWN)\]")


def kind_of(evidence) -> str:
    kinds = sorted({EVIDENCE_LABEL.get(str(e).lower(), str(e).lower()) for e in evidence or []})
    return "+".join(kinds) or "unspecified"


def archive_atoms(archive: Path, removed: set[str]) -> dict[tuple[str, str], dict]:
    index = {}
    for task_file in sorted(archive.glob("第*组_*题/T*/*.json")):
        key = task_file.stem
        if key in removed:
            continue
        doc = json.loads(task_file.read_text())
        rounds = doc.get("rounds") or []
        if not rounds:
            continue
        for parent in (rounds[-1].get("parents") or []) + (rounds[-1].get("hidden_parents") or []):
            for atom in parent.get("atoms") or []:
                ident = str(atom.get("atom_id") or "")
                index[(key, ident)] = {
                    "kind": kind_of(atom.get("evidence")),
                    "dimension": atom.get("dimension") or "-",
                    "temporal": any(hint in (atom.get("expect") or "") + (atom.get("check") or "")
                                    for hint in TEMPORAL_HINT),
                    "numeric": bool(NUMERIC_HINT.search((atom.get("expect") or "") + (atom.get("tolerance") or ""))),
                }
    return index


def failure_class(report: dict) -> str | None:
    rounds = report.get("rounds") or []
    row = rounds[-1] if rounds else {}
    status = row.get("task_status")
    if status == "completed":
        return None
    run_error = str(((row.get("run") or {}).get("error") or ""))
    admission = str(((((row.get("run") or {}).get("metrics") or {}).get("scene_evidence") or {})
                     .get("admission_status")) or "")
    if admission == "blocked":
        # The auditor withheld the adapter route: no scene ran, so the host only sees an
        # incomplete judgment. The cause is the route, not a lost judgment slot.
        return "adapter_blocked"
    if run_error == "incomplete_scene_judgments":
        return "incomplete_judgments"
    spec = str(row.get("specification_error") or "")
    attempt = str(((row.get("run") or {}).get("metrics") or {}).get("evaluation_attempt") or "")
    text = spec + " " + attempt
    if "supported api model names are" in text or "invalid_request_error" in text:
        return "provider_model_error"
    if any(marker in text for marker in ("http 401", "http 403", "unauthorized",
                                         "authentication", "subscription does not have access")):
        return "auth_failed"
    if any(marker in text for marker in ("nodename nor servname", "name or service not known",
                                         "errno 8", "temporary failure in name resolution",
                                         "failed to resolve")):
        return "dns_failure"
    if any(marker in text for marker in ("502 bad gateway", "503 service unavailable",
                                         "504 gateway", "gateway time-out", "gateway timeout")):
        return "gateway_timeout"
    if "evaluator code" in text or "does not attest" in text:
        return "evaluator_code_changed"
    if "token limit" in text or "truncated" in text:
        # The judge's own output cap is an evaluator limit, not a plan the builder failed to write.
        return "judge_truncated"
    if "review not published" in text:
        return "adapter_review_rejected"
    if "invalid attempts" in text:
        return "plan_invalid"
    if "acquisition timed out" in text or "acquisition failed" in text:
        return "acquisition_timeout"
    if "quota" in text or "429" in text:
        return "quota"
    if "review already failed" in text or "withheld" in text:
        return "adapter_withheld"
    if False:
        return "acquisition_timeout"
    if "incomplete" in attempt:
        return "interrupted"
    if not text.strip():
        return "no_detail"
    return "other:" + text.strip()[:60]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("spec_root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--removed", nargs="*", default=["T068", "T088"])
    args = parser.parse_args()
    index = archive_atoms(args.archive, set(args.removed or []))

    atoms_by_task = defaultdict(list)
    for (task, atom), meta in index.items():
        atoms_by_task[task].append((atom, meta))

    atom_out = Counter()            # (kind, verdict) -> n
    failures = Counter()            # (kind, failure) -> n
    stability = defaultdict(list)   # kind -> [stability]
    missing = Counter()             # kind -> missing judgments
    judged_shards = 0
    for report_path in sorted(args.spec_root.glob("*/*/parent_shards/*/report*/*.json")):
        task = report_path.parents[4].name
        try:
            report = json.loads(report_path.read_text())
        except ValueError:
            continue
        row = (report.get("rounds") or [{}])[-1]
        evidence = ((row.get("run") or {}).get("metrics") or {}).get("scene_evidence") or {}
        repeat = evidence.get("repeat_summary") or {}
        verdicts = {}
        for entry in (row.get("run") or {}).get("judge_results") or []:
            for line in (entry.get("judge_reasoning") or "").splitlines():
                match = VERDICT_LINE.match(line.strip())
                if match:
                    verdicts[match.group("atom").split("/")[0]] = match.group("status")
        if row.get("task_status") == "completed" and verdicts:
            judged_shards += 1
            for atom, verdict in verdicts.items():
                kind = index.get((task, atom), {}).get("kind", "unknown")
                atom_out[(kind, verdict)] += 1
                if repeat.get("stability") is not None:
                    stability[kind].append(float(repeat["stability"]))
                missing[kind] += int(repeat.get("missing_judgments") or 0)
        else:
            failure = failure_class(report) or "unknown"
            # Attribute the failure to the kinds held by the shard's own parent.
            shard = report_path.parents[1]
            criteria = []
            try:
                spec = json.loads((shard / "prepared/trajectory.json").read_text())
                criteria = [c["id"] for c in spec["rounds"][-1]["criteria"]]
            except (OSError, ValueError, KeyError):
                pass
            kinds = {meta["kind"] for atom, meta in atoms_by_task.get(task, [])
                     if any(f".{c}." in atom for c in criteria)}
            for kind in kinds or {"unknown"}:
                failures[(kind, failure)] += 1

    kinds = sorted({k for k, _ in atom_out} | {k for k, _ in failures})
    lines = ["# 评估点类型 × 真实评估结果", "",
             f"- 已判 shard：**{judged_shards}**", "",
             "| 证据类型 | PASS | FAIL | UNKNOWN | 可判定率 | 平均双判稳定性 | 失败 shard 主因 |",
             "|---|---:|---:|---:|---:|---:|---|"]
    for kind in kinds:
        p, f, u = atom_out[(kind, "PASS")], atom_out[(kind, "FAIL")], atom_out[(kind, "UNKNOWN")]
        total = p + f + u
        rate = f"{(p + f) / total:.0%}" if total else "-"
        st = f"{sum(stability[kind]) / len(stability[kind]):.2f}" if stability[kind] else "-"
        top = [f"{reason}×{count}" for (k, reason), count in failures.most_common()
               if k == kind][:2]
        lines.append(f"| {kind} | {p} | {f} | {u} | {rate} | {st} | {'; '.join(top) or '-'} |")
    lines += ["", "## 失败原因总览", "", "| 原因 | shard 数 |", "|---|---:|"]
    for reason, count in Counter({r: sum(c for (k, rr), c in failures.items() if rr == r)
                                  for r in {rr for _, rr in failures}}).most_common():
        lines.append(f"| {reason} | {count} |")

    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "type_outcome.md").write_text("\n".join(lines) + "\n")
    (args.output / "type_outcome.json").write_text(json.dumps({
        "atoms": {f"{k}/{v}": n for (k, v), n in atom_out.items()},
        "failures": {f"{k}/{r}": n for (k, r), n in failures.items()},
        "stability": {k: (sum(v) / len(v)) for k, v in stability.items() if v},
        "missing_judgments": dict(missing),
    }, ensure_ascii=False, indent=1))
    print(json.dumps({"judged_shards": judged_shards, "kinds": len(kinds)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
