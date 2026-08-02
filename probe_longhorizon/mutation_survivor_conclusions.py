"""mutation_survivor_conclusions.py — 变异幸存项逐条结论（后续工作安排 C-8 的执行端）。

用法：
    .venv/bin/python probe_longhorizon/mutation_survivor_conclusions.py --suite <id>
    .venv/bin/python probe_longhorizon/mutation_survivor_conclusions.py --all

对 admission 目录里的 mutation_gate.json 的每条 SURVIVED 逐条出结论：

- **M4_block_assets 幸存**：该断言对应的 golden 文件不引用任何 `.glb` → "预期"
  （无论 suite 是否声明资产池，oracle 实现本身不加载 GLB，屏蔽资产请求自然无影响，
  断言照过不是防线漏洞）；golden 真引用了 `.glb` 还全过 → "需复核"
  （资产被屏蔽行为居然不变——确认该断言是否本应依赖资产）。
- **M5_kill_raf 幸存**：找到断言原文，`sampling: final` 且 op 是静态比较 → "预期"
  （杀掉 rAF 后游戏冻结在待命/初始态，断言读的本来就是静态初值，如待命态 speed==10、
  paused 初始 false）；`delta/max_during/sustained` 采样还能幸存 → "需复核"
  （冻结的游戏不该有行为变化，行为断言幸存可疑）。
- 其他 mutation 幸存：一律 "需复核"。

结论写 `artifacts/admission/<suite>/MUTATION_SURVIVORS.md`（含逐条表 + 复核清单），
并回写 mutation_gate.json 的 `survivor_conclusions` 段（needs_review 计数供聚合器读取）。
suite_admission 检测到结论文件后，把"幸存需逐条出结论"的审点降为 info（有 needs_review
时保持 warning 并列出条目）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from probe_longhorizon.admission_schema import (
    ADMISSION_ROOT,
    admission_artifact_dir,
    load_json,
    write_json,
)

STATIC_OPS = {"==", "!=", ">=", "<=", ">", "<", "is_true", "is_false", "exists",
              "is_number", "matches_regex", "absent"}


def _assertion_index(suite_id: str) -> dict[str, dict]:
    """assertion 定位表：'criterion_id/assertion_id' → 断言对象（基础判据 + replace 版都收，
    replace 后写入会覆盖同 id 的旧版——mutation gate 跑的是各判据当前生效版本）。"""
    entry = json.loads((ROOT / "benchmarks" / suite_id / "suite.json").read_text())["prompts"][0]
    index: dict[str, dict] = {}
    for c in entry.get("criteria", []):
        for a in c.get("assertions") or []:
            index[f"{c['id']}/{a.get('id')}"] = a
    for t in entry.get("changes", []):
        for cid, rc in (t.get("criteria_replaced") or {}).items():
            for a in rc.get("assertions") or []:
                index[f"{cid}/{a.get('id')}"] = a
    return index


def _golden_uses_glb(suite_id: str, golden_name: str | None, cache: dict[str, bool | None]) -> bool | None:
    """该断言实际回放的 golden 是否引用 .glb；文件缺失返回 None（无从判断）。"""
    if not golden_name:
        return None
    key = f"{suite_id}/{golden_name}"
    if key not in cache:
        p = ROOT / "benchmarks" / suite_id / "golden" / golden_name
        cache[key] = (".glb" in p.read_text(errors="ignore")) if p.exists() else None
    return cache[key]


def classify(suite_id: str, survivor: dict, assertions: dict[str, dict],
             golden_of: dict[str, str], glb_cache: dict[str, bool | None],
             results: dict | None = None) -> tuple[str, str]:
    """(verdict, reason)；verdict ∈ {expected, needs_review}。"""
    a_id = survivor.get("assertion")
    mutation = survivor.get("mutation")
    a = assertions.get(a_id or "")
    if mutation == "M4_block_assets":
        uses_glb = _golden_uses_glb(suite_id, golden_of.get(a_id or ""), glb_cache)
        if uses_glb is False:
            return "expected", "该断言的 golden 不引用任何 .glb：屏蔽资产请求本就无影响，非防线漏洞"
        if uses_glb is None:
            return "needs_review", "golden 文件未定位到，无法判断是否依赖资产"
        return "needs_review", "golden 引用了 .glb 但屏蔽后断言仍过——确认该断言是否本应依赖资产"
    if mutation == "M5_kill_raf":
        if a is None:
            return "needs_review", "断言原文未在 suite.json 中定位到，需人工确认来源"
        sampling = a.get("sampling", "final")
        if sampling == "final" and a.get("op") in STATIC_OPS:
            return "expected", (f"静态读值断言（sampling=final, op={a.get('op')}）：杀掉 rAF 后游戏冻结在"
                                f"待命/初始态，断言读的本来就是静态初值")
        # 负向/不变式断言（"X 不动" delta_le、"不超上限" <=/<）：冻结世界平凡满足，
        # M5 天生杀不死这类断言——前提是它的判别力已被 M3 验证（fake_telemetry KILLED）。
        if a.get("op") in ("delta_le", "<=", "<") :
            m3 = (results or {}).get("M3_fake_telemetry")
            if m3 == "KILLED":
                return "expected", (f"负向/不变式断言（op={a.get('op')}）：冻结世界平凡满足'不变/不超'，"
                                    f"M5 结构上杀不死；判别力已由 M3=KILLED 验证")
            return "needs_review", (f"负向断言且 M3={m3}（非 KILLED）——判别力未被其他变异验证，需人工看")
        return "needs_review", (f"行为类采样（sampling={sampling}, op={a.get('op')}）在游戏循环被杀后仍通过"
                                f"——冻结世界不该有行为变化，可疑")
    return "needs_review", f"非常规 mutation {mutation} 幸存，无自动分类规则"


def conclude(suite_id: str) -> dict | None:
    adm_dir = admission_artifact_dir(suite_id)
    mg_path = adm_dir / "mutation_gate.json"
    mg = load_json(mg_path)
    if not mg:
        print(f"skip {suite_id}: 无 mutation_gate.json")
        return None
    survivors = mg.get("survived") or []
    assertions = _assertion_index(suite_id)
    golden_of = {f"{x.get('criterion_id')}/{x.get('assertion_id')}": x.get("golden")
                 for x in mg.get("assertions") or []}
    results_of = {f"{x.get('criterion_id')}/{x.get('assertion_id')}": x.get("results") or {}
                  for x in mg.get("assertions") or []}
    glb_cache: dict[str, bool | None] = {}

    rows = []
    for s in survivors:
        verdict, reason = classify(suite_id, s, assertions, golden_of, glb_cache,
                                   results=results_of.get(s.get("assertion") or ""))
        rows.append({**s, "conclusion": verdict, "reason": reason})
    needs = [r for r in rows if r["conclusion"] == "needs_review"]

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "suite_sha1": mg.get("suite_sha1"),
        "total": len(rows),
        "expected": len(rows) - len(needs),
        "needs_review": len(needs),
        "items": rows,
    }
    mg["survivor_conclusions"] = summary
    write_json(mg_path, mg)

    lines = [
        f"# {suite_id} 变异幸存逐条结论（自动分类，mutation_survivor_conclusions.py）",
        "",
        f"生成：{summary['generated_at'][:19]}Z　对应 mutation 报告 sha：`{summary['suite_sha1']}`",
        f"共 {summary['total']} 条幸存：预期 {summary['expected']} / 需复核 {summary['needs_review']}",
        "",
        "| assertion | mutation | 结论 | 理由 |",
        "|---|---|---|---|",
    ]
    for r in rows:
        mark = "✅ 预期" if r["conclusion"] == "expected" else "⚠️ 需复核"
        lines.append(f"| {r.get('assertion')} | {r.get('mutation')} | {mark} | {r['reason']} |")
    if needs:
        lines += ["", "## ⚠️ 需人工复核的条目", ""]
        lines += [f"- {r.get('assertion')} × {r.get('mutation')}: {r['reason']}" for r in needs]
    else:
        lines += ["", "全部幸存项均为预期行为，无需人工跟进。"]
    (adm_dir / "MUTATION_SURVIVORS.md").write_text("\n".join(lines) + "\n")
    print(f"{suite_id}: {summary['total']} 条 → 预期 {summary['expected']} / 需复核 {summary['needs_review']}")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    if not args.suite and not args.all:
        ap.error("需要 --suite <id> 或 --all")
    if args.all:
        suite_ids = sorted(d.name for d in ADMISSION_ROOT.iterdir()
                           if (d / "mutation_gate.json").exists())
    else:
        suite_ids = [args.suite]
    total_needs = 0
    for sid in suite_ids:
        s = conclude(sid)
        if s:
            total_needs += s["needs_review"]
    print(f"\n全部完成；需人工复核共 {total_needs} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
