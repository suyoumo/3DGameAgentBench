"""task_admission.py — 题目质量准入评估器（TASK_STANDARD S1-S5 的可执行版）

对 benchmarks/ 下所有带 milestones 标注的 suite 做准入评估，输出每题定档 + 违规明细。

今天就能全自动测的：S1（结构）、S2（语义对齐）、S3/S4 的静态代理、S5 的产物存在性。
测不了留给人/机时的：S3 的变异门（需 Phase2/3 工具）、S4 的设计意图审、S5 的实跑。

定档规则：
  C-需修        存在 ERROR（判定链会在这道题上冤枉模型或被骗）
  B-需人审      无 ERROR 但有 WARN，或回归耦合信号为 0
  A-待补断言    无 ERROR 无 WARN（进实验前仍需按 TASK_STANDARD 补 assertions）

用法：
  .venv/bin/python probe_longhorizon/task_admission.py            # 全量 + 写 AUDIT_TABLE.md
  .venv/bin/python probe_longhorizon/task_admission.py --suite racing_time_trial -v
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import milestones as ms_mod  # split_milestones / parse_sections / STATE_RE / RACING_MILESTONES

BENCH = HERE.parent / "benchmarks"
ARTIFACTS = HERE / "artifacts"
SANDBOX = HERE.parent / "sandbox"
REPORT = ARTIFACTS / "task_audit" / "AUDIT_TABLE.md"

# judge.py 的证据路由表词表（判据的 check_type 归一化后必须落在这里，否则 judge 无表可查）
CHECK_TYPE_ALIASES = {"state_diff": "state_change", "console_errors": "console_error",
                      "input": "interaction", "keyboard": "interaction", "mouse": "interaction"}
ROUTED_CHECK_TYPES = {"visual", "scene_graph", "state_change", "interaction", "input_response",
                      "physics", "ai_behavior", "audio", "console_error", "performance"}
# 以 state 为主证据通道的类型：这些判据若无任何字段锚点才算高方差风险（visual/scene_graph 看 mesh/截图，无锚点是正常的）
STATE_ROUTED = {"state_change", "interaction", "input_response", "physics", "ai_behavior",
                "performance", "state_monitoring", "state_transition", "state_comparison"}

CMP_NUM_RE = re.compile(r"[><≥≤]=?\s*(\d+(?:\.\d+)?)")
NUM_RE = re.compile(r"\d+(?:\.\d+)?")
STRATEGY_RE = re.compile(
    r"\b(drive|driving|complete|completing|get to|reach(es|ing)?|approach|aim|swing"
    r"|navigate|collect|climb|carry|catch|escort|survive|until|around the|over a|near a"
    r"|within \d+\s*m|from the front|full lap|lap 1)\b", re.I)
SEMANTIC_RE = re.compile(
    r"\b(look(s)?|visual(ly)?|natural|proper(ly)?|smooth(ly)?|distinct|realistic|plausible"
    r"|closed loop|prevent|readable|aesthetic|convincing|appears?)\b", re.I)
QUANT_RE = re.compile(r"([><≥≤]=?|==|!=|\bexists\b|\bis a number\b|\bis true\b|\bis false\b"
                      r"|\bincrement(s|ed)?\b|\bincrease(s|d)?\b|\bdecrease(s|d)?\b|\bbecomes\b|\d)")


class Issue:
    def __init__(self, sev: str, rule: str, msg: str):
        self.sev, self.rule, self.msg = sev, rule, msg  # sev in {"E","W","I"}

    def __repr__(self):
        return f"[{self.sev}-{self.rule}] {self.msg}"


def word_hits(names: list[str], text: str) -> set[str]:
    """在 text 里按整词边界找已知名字（state 字段名 / 资产名）。只做精确词匹配，不做 NLU。"""
    hits = set()
    for n in names:
        if re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", text):
            hits.add(n)
    return hits


def asset_tokens(suite: dict) -> dict[str, list[str]]:
    """asset key → 它在判据文本里可能出现的写法（key、key 去下划线、glb 文件名主干）。"""
    out = {}
    assets = suite.get("assets") or {}
    items = assets.items() if isinstance(assets, dict) else [(a.get("name", ""), a) for a in assets]
    for key, meta in items:
        toks = {key, key.replace("_", " ")}
        url = (meta or {}).get("url", "") if isinstance(meta, dict) else ""
        stem = Path(url).stem
        if stem:
            toks.add(stem)
            toks.add(stem.replace("_", " "))
        out[key] = sorted(t for t in toks if t)
    return out


def get_state_fields(entry: dict) -> list[str]:
    """suite 自己的 state 合约字段全集。优先走 parse_sections；解析不了退化为全局正则。"""
    try:
        _, sections, _ = ms_mod.parse_sections(entry["text"])
        _, fields = ms_mod.find_state_section(sections)
        return list(fields)
    except Exception:
        m = ms_mod.STATE_RE.search(entry.get("text", ""))
        if not m:
            return []
        return ms_mod.FIELD_RE.findall(m.group(2))


def audit_suite(suite_id: str, suite: dict) -> dict:
    entry = suite["prompts"][0]
    spec = entry.get("milestones")
    issues: list[Issue] = []
    crits = {c["id"]: c for c in entry.get("criteria", [])}
    fields_all = get_state_fields(entry)

    # ── S1 结构：直接调 split_milestones 的 4 道校验 ──────────────────────────
    s1_ok = True
    try:
        ms_mod.split_milestones(entry, spec)
    except ms_mod.MilestoneSpecError as e:
        s1_ok = False
        issues.append(Issue("E", "S1", str(e)))
    except Exception as e:  # 解析层崩溃也算结构失败
        s1_ok = False
        issues.append(Issue("E", "S1", f"{type(e).__name__}: {e}"))

    # 每条判据属于哪个里程碑 + 各里程碑的累积可见字段/资产
    crit_ms: dict[str, int] = {}
    cum_fields: list[set[str]] = []
    cum_assets: list[set[str]] = []
    acc_f: set[str] = set()
    acc_a: set[str] = set()
    declares_assets = all("assets" in m for m in spec)
    for i, m in enumerate(spec):
        acc_f |= set(m.get("state_fields", []))
        acc_a |= set(m.get("assets", []) if declares_assets else [])
        cum_fields.append(set(acc_f))
        cum_assets.append(set(acc_a))
        for cid in m.get("criteria", []):
            crit_ms[cid] = i

    # ── S2 语义对齐 ──────────────────────────────────────────────────────────
    # R1: 空 state_fields 只 WARN（纯展示里程碑合法，milestones.py 明文允许）
    for m in spec:
        if not m.get("state_fields"):
            issues.append(Issue("W", "R1", f"{m['id']} state_fields 为空（若非纯展示里程碑则有问题）"))

    a_toks = asset_tokens(suite)
    if not declares_assets:
        issues.append(Issue("W", "R3", "milestones 未声明 assets 分区 → 资产全量下发，防泄露第三层失效"))
    elif spec and cum_assets and len(cum_assets[0]) == len(a_toks) and len(a_toks) > 1:
        issues.append(Issue("W", "R3", "m1 的 assets 已含全部资产 → 资产过滤形同虚设"))

    det_n = strat_n = sem_n = other_n = 0
    no_anchor: list[str] = []
    coupling_hits = 0
    coupling_total = 0

    for cid, c in crits.items():
        mi = crit_ms.get(cid)
        desc, hint = c.get("description", ""), c.get("verification_hint", "")

        # R6: check_type 归一化后必须在 judge 路由表内
        ct_raw = c.get("check_type") or c.get("evidence_channel")
        ct = CHECK_TYPE_ALIASES.get(ct_raw, ct_raw)
        if ct is None:
            issues.append(Issue("E", "R6", f"{cid}: 无 check_type/evidence_channel，judge 只能按默认 scene_graph 路由"))
        elif ct not in ROUTED_CHECK_TYPES:
            issues.append(Issue("E", "R6", f"{cid}: check_type={ct_raw!r} 不在 judge 证据路由表内（judge 会自由发挥证据通道）"))

        if mi is None:
            continue  # S1 已报未归属

        vis = cum_fields[mi]
        # R2: hint 引用不可见字段 = ERROR（hint 是 judge 的指令）；仅 description 引用 = WARN
        hint_f, desc_f = word_hits(fields_all, hint), word_hits(fields_all, desc)
        own_new = set(spec[mi].get("state_fields", []))
        for f in sorted(hint_f - vis):
            owner = next((m["id"] for m in spec if f in m.get("state_fields", [])), "?")
            issues.append(Issue("E", "R2", f"{cid}(→{spec[mi]['id']}) hint 用了字段 {f!r}，"
                                           f"但它属 {owner}，cp{mi+1} 时模型未被告知要暴露它"))
        for f in sorted(desc_f - vis - hint_f):
            owner = next((m["id"] for m in spec if f in m.get("state_fields", [])), "?")
            issues.append(Issue("W", "R2", f"{cid}(→{spec[mi]['id']}) description 提及未可见字段 {f!r}（属 {owner}）"))

        # R3: 资产可见性，同样 hint=ERROR / description=WARN
        if declares_assets:
            for key, toks in a_toks.items():
                in_hint = any(word_hits([t], hint) for t in toks)
                in_desc = any(word_hits([t], desc) for t in toks)
                if key not in cum_assets[mi]:
                    if in_hint:
                        issues.append(Issue("E", "R3", f"{cid}(→{spec[mi]['id']}) hint 要求资产 {key!r}，该里程碑不可见"))
                    elif in_desc:
                        issues.append(Issue("W", "R3", f"{cid}(→{spec[mi]['id']}) description 要求资产 {key!r}，该里程碑不可见"))

        # R4: description 里的比较阈值数字必须能在 hint 里找到（>100 vs >50 型双源矛盾）
        desc_cmp = set(CMP_NUM_RE.findall(desc))
        hint_nums = set(NUM_RE.findall(hint))
        stray = sorted(desc_cmp - hint_nums)
        if stray:
            issues.append(Issue("W", "R4", f"{cid}: description 含比较阈值 {stray}，hint 中无对应数字 → 双源阈值疑似矛盾"))

        # R5 素材：本判据是否引用了所属里程碑自己新增的字段
        if own_new and not ((hint_f | desc_f) & own_new):
            issues.append(Issue("W", "R5", f"{cid}(→{spec[mi]['id']}) 未引用本里程碑任何新增字段 {sorted(own_new)[:4]}…"))

        # S3 代理：判据可操作化画像（按子句分类，strategy 优先于 det）
        for clause in re.split(r"[.;]\s+", f"{hint}"):
            if not clause.strip():
                continue
            cf = word_hits(fields_all, clause)
            if STRATEGY_RE.search(clause):
                strat_n += 1
            elif cf and QUANT_RE.search(clause):
                det_n += 1
            elif SEMANTIC_RE.search(clause):
                sem_n += 1
            else:
                other_n += 1
        if not (hint_f or desc_f) and ct in STATE_ROUTED:
            no_anchor.append(cid)

        # S4 代理：i>=2 的判据是否读取更早里程碑的字段（回归的"读者耦合"信号）
        if mi >= 1:
            coupling_total += 1
            earlier = cum_fields[mi - 1]
            if (hint_f | desc_f) & earlier:
                coupling_hits += 1

    for cid in no_anchor:
        issues.append(Issue("W", "A1", f"{cid}: 判据无任何状态字段锚点（纯语义判定，judge 方差高危）"))

    # R7: 标注双源检测（目前只有 racing 在代码里有第二份）
    if suite_id == "racing_time_trial":
        code = {m["id"]: m for m in ms_mod.RACING_MILESTONES}
        js = {m["id"]: m for m in spec}
        for mid in sorted(set(code) | set(js)):
            a, b = code.get(mid), js.get(mid)
            if a is None or b is None:
                issues.append(Issue("E", "R7", f"里程碑 {mid} 只存在于一份标注中"))
                continue
            for k in ("sections", "state_fields", "assets", "criteria"):
                if sorted(map(str, a.get(k, []))) != sorted(map(str, b.get(k, []))):
                    issues.append(Issue("E", "R7", f"{mid}.{k} 双源不一致：milestones.py={a.get(k)} vs suite.json={b.get(k)}"))

    # S5: 有没有实跑证据（产物目录名包含 suite id 或其首词）
    key = suite_id.split("_")[0]
    tested = any(p.name for base in (ARTIFACTS, SANDBOX) if base.exists()
                 for p in base.iterdir() if suite_id in p.name or key in p.name)

    total_cl = det_n + strat_n + sem_n + other_n
    coupling = (coupling_hits / coupling_total) if coupling_total else 0.0
    if coupling_total and coupling == 0.0:
        issues.append(Issue("W", "S4", "后续里程碑判据从不读取更早字段 → 静态看无回归信号（需人审设计文档确认）"))

    n_e = sum(1 for i in issues if i.sev == "E")
    n_w = sum(1 for i in issues if i.sev == "W")
    tier = "C-需修" if n_e else ("B-需人审" if n_w else "A-待补断言")
    return {"suite": suite_id, "tier": tier, "s1": s1_ok, "errors": n_e, "warns": n_w,
            "criteria": len(crits), "milestones": len(spec),
            "det_pct": round(100 * det_n / total_cl) if total_cl else 0,
            "strat_pct": round(100 * strat_n / total_cl) if total_cl else 0,
            "sem_pct": round(100 * sem_n / total_cl) if total_cl else 0,
            "coupling": round(coupling, 2), "tested": tested, "issues": issues}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--md", default=str(REPORT))
    args = ap.parse_args()

    results = []
    for d in sorted(BENCH.iterdir()):
        sj = d / "suite.json"
        if not sj.exists() or (args.suite and d.name != args.suite):
            continue
        suite = json.loads(sj.read_text())
        entry = (suite.get("prompts") or [{}])[0]
        if not isinstance(entry.get("milestones"), list):
            continue
        suite["id"] = d.name
        results.append(audit_suite(d.name, suite))

    for r in results:
        flag = {"A-待补断言": "🟢", "B-需人审": "🟡", "C-需修": "🔴"}[r["tier"]]
        print(f"{flag} {r['suite']:26s} {r['tier']:8s} E={r['errors']:<3d} W={r['warns']:<3d} "
              f"det/strat/sem={r['det_pct']}/{r['strat_pct']}/{r['sem_pct']}%  "
              f"耦合={r['coupling']:.2f}  实跑={'有' if r['tested'] else '无'}")
        if args.verbose or args.suite:
            for i in r["issues"]:
                print(f"    {i}")

    tiers = {}
    for r in results:
        tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
    print(f"\n共 {len(results)} 题：", "  ".join(f"{k}×{v}" for k, v in sorted(tiers.items())))

    # ── AUDIT_TABLE.md ──
    md = ["# 任务准入验收表（task_admission.py 自动生成）\n",
          "定档：C-需修=有 ERROR；B-需人审=有 WARN 或耦合为 0；A-待补断言=干净但 assertions 未迁移。",
          "S3 画像为 hint 子句分类（det=字段+量化可断言 / strat=前置是策略操作 / sem=语义判定）。",
          "S4 耦合=后续里程碑判据读取更早字段的比例（回归信号的静态代理，非充分条件）。\n",
          "| suite | 定档 | S1 | E | W | 判据 | det/strat/sem % | S4耦合 | S5实跑 |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=lambda x: (x["tier"], -x["errors"])):
        md.append(f"| {r['suite']} | {r['tier']} | {'✅' if r['s1'] else '❌'} | {r['errors']} | {r['warns']} "
                  f"| {r['criteria']} | {r['det_pct']}/{r['strat_pct']}/{r['sem_pct']} "
                  f"| {r['coupling']:.2f} | {'有' if r['tested'] else '—'} |")
    md.append("\n## 违规明细\n")
    for r in sorted(results, key=lambda x: (x["tier"], -x["errors"])):
        if not r["issues"]:
            continue
        md.append(f"### {r['suite']} — {r['tier']}")
        md.extend(f"- {i}" for i in r["issues"])
        md.append("")
    out = Path(args.md)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(md))
    print(f"报告 → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
