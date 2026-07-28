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
import hashlib
import json
import re
import subprocess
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
                      "input": "interaction", "keyboard": "interaction", "mouse": "interaction",
                      "state_monitoring": "state_change", "state_transition": "state_change",
                      "state_comparison": "state_change"}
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
    def __init__(self, sev: str, rule: str, msg: str, crit: str | None = None,
                 ms: str | None = None, quote: str | None = None):
        self.sev, self.rule, self.msg = sev, rule, msg  # sev in {"E","W","I"}
        self.crit, self.ms, self.quote = crit, ms, quote  # 人审上下文锚点

    def __repr__(self):
        return f"[{self.sev}-{self.rule}] {self.msg}"

    def to_dict(self) -> dict:
        return {"sev": self.sev, "rule": self.rule, "msg": self.msg,
                "crit": self.crit, "ms": self.ms, "quote": self.quote}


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


# ══════════════════════ LLM 层（B=语义抽取器，C=设计评审员）══════════════════════
# 原则：LLM 永远不直接当准入法官。
#   B 层只做"换说法的引用 → 精确字段/资产名"的映射，可见性判定仍由确定性规则做出；
#   C 层只产 advisory findings（W 级），可以把题压到 B-需人审，不能单独发 ERROR。
# 防幻觉闸：每个 LLM finding 必须携带从原文一字不差抄出的 quote，脚本用子串匹配复核，
#   复核不过直接丢弃并计数。响应按 prompt 哈希落盘缓存（llm_cache/），重跑稳定且留审计痕迹。

LLM_CACHE = ARTIFACTS / "task_audit" / "llm_cache"


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def llm_call(prompt: str, model: str) -> str:
    LLM_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{model}\n{prompt}".encode()).hexdigest()
    cache = LLM_CACHE / f"{key}.txt"
    if cache.exists():
        return cache.read_text()
    r = subprocess.run(["qwen", "-p", "-m", model], input=prompt, text=True,
                       capture_output=True, timeout=300,
                       env={"PATH": "/Users/yuanhang.xiao/.local/bin:/usr/bin:/bin",
                            "HOME": str(Path.home()),
                            "QWEN_CODE_SUPPRESS_YOLO_WARNING": "1"})
    out = r.stdout
    cache.write_text(out)
    return out


def extract_json(text: str):
    """从 LLM 输出里捞 JSON：优先 ```json 围栏，其次第一个 { 到最后一个 } 的最大块。"""
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    cand = [m.group(1)] if m else []
    a, b = text.find("{"), text.rfind("}")
    if a != -1 and b > a:
        cand.append(text[a:b + 1])
    for c in cand:
        try:
            return json.loads(c)
        except Exception:
            continue
    return None


def quote_ok(quote: str, *sources: str) -> bool:
    q = _norm(quote or "")
    return bool(q) and len(q) >= 6 and any(q in _norm(s) for s in sources)


def llm_layer_b(crits: dict, fields_all: list[str], a_toks: dict, cum_fields, cum_assets,
                crit_ms: dict, spec: list[dict], declares_assets: bool,
                model: str, strict: bool) -> tuple[list[Issue], int]:
    """B 层：LLM 找换说法的字段/资产引用（附引文）→ 确定性可见性判定。"""
    clist = "\n".join(f"- id: {cid}\n  description: {c.get('description','')}\n  hint: {c.get('verification_hint','')}"
                      for cid, c in crits.items())
    prompt = f"""你是 benchmark 语义审查器。下面是一个 3D 游戏任务的状态字段全集、资产全集，和全部判据。
任务：找出每条判据在【语义上】依赖、但没有写出精确名字的状态字段/资产引用（如 "the car speeds up"→speed_kmh，"gems"→某资产）。
规则：
- field 只能取自字段全集，asset 只能取自资产全集，列表外的一律不输出
- 字面上已写出字段名/资产名的不要输出（精确匹配已有规则负责），只要【换说法的隐式引用】
- 每个引用必须带 quote：从该判据 description 或 hint 原文一字不差抄出的短片段（<=80字符）
- 拿不准的不输出，宁缺毋滥
只输出 JSON：{{"criteria":[{{"id":"...","field_refs":[{{"field":"...","quote":"..."}}],"asset_refs":[{{"asset":"...","quote":"..."}}]}}]}}

状态字段全集: {json.dumps(fields_all, ensure_ascii=False)}
资产全集: {json.dumps(list(a_toks), ensure_ascii=False)}
判据:
{clist}"""
    data = extract_json(llm_call(prompt, model))
    issues: list[Issue] = []
    dropped = 0
    if not isinstance(data, dict):
        return [Issue("I", "B0", "B 层 LLM 响应无法解析为 JSON，本层跳过")], 0
    sev_hint = "E" if strict else "W"
    for item in data.get("criteria", []):
        cid = item.get("id")
        c = crits.get(cid)
        mi = crit_ms.get(cid)
        if c is None or mi is None:
            continue
        desc, hint = c.get("description", ""), c.get("verification_hint", "")
        for ref in item.get("field_refs", []) or []:
            f, q = ref.get("field"), ref.get("quote", "")
            if f not in fields_all or not quote_ok(q, desc, hint):
                dropped += 1
                continue
            if f in cum_fields[mi]:
                continue  # 可见，无事
            owner = next((m["id"] for m in spec if f in m.get("state_fields", [])), "?")
            sev = sev_hint if quote_ok(q, hint) else "W"
            issues.append(Issue(sev, "R2L", f"{cid}(→{spec[mi]['id']}) 隐式引用字段 {f!r}（属 {owner}，该 cp 不可见）"
                                            f" 证据: “{q[:60]}”", crit=cid, ms=spec[mi]["id"], quote=q))
        for ref in item.get("asset_refs", []) or []:
            a, q = ref.get("asset"), ref.get("quote", "")
            if a not in a_toks or not quote_ok(q, desc, hint) or not declares_assets:
                dropped += 1
                continue
            if a in cum_assets[mi]:
                continue
            sev = sev_hint if quote_ok(q, hint) else "W"
            issues.append(Issue(sev, "R3L", f"{cid}(→{spec[mi]['id']}) 隐式要求资产 {a!r}（该 cp 不可见）"
                                            f" 证据: “{q[:60]}”", crit=cid, ms=spec[mi]["id"], quote=q))
    return issues, dropped


def llm_layer_c(entry: dict, spec: list[dict], crits: dict, model: str) -> tuple[list[Issue], int]:
    """C 层：设计评审（依赖链/hint 可操作性/里程碑文本充分性），advisory only。

    输入喂每个里程碑【自己的 sections 原文，不截断】——不要用 split_milestones 的 text
    （那份每个里程碑都重复带 preamble，白白膨胀 5 倍；截断则会诱发假 SUFF finding）。
    """
    try:
        ms_mod.split_milestones(entry, spec)  # 只为确认 S1 过了
        _, sections, _ = ms_mod.parse_sections(entry["text"])
    except Exception:
        return [Issue("I", "C0", "S1 未过，C 层设计评审跳过")], 0
    blocks = []
    for m in spec:
        body = "\n".join(sections[n] for n in sorted(m.get("sections", [])) if n in sections)
        cl = "\n".join(f"  - {cid}: {crits[cid].get('description','')} || hint: {crits[cid].get('verification_hint','')}"
                       for cid in m.get("criteria", []) if cid in crits)
        blocks.append(f"### {m['id']} ({m.get('title','')})\nstate_fields(本里程碑新增): {m.get('state_fields')}\n判据:\n{cl}\nspec 原文:\n{body}")
    prompt = f"""你是长程增量 3D 游戏 benchmark 的设计评审员。每个里程碑是一次增量开发请求；每个 checkpoint 会把至今全部判据重判一遍以测回归（前面建好的功能被后面改坏）。
逐项评审，只输出 JSON：
1. dep: 对每个 i>=2 的里程碑，实现它是否【必须修改】更早里程碑已建的代码（而非旁边加独立模块）？score: 2=必须(note 里说改哪个系统), 1=可能, 0=完全独立(该环节测不出回归)
2. hint: 哪些判据的验证动作对自动 judge 不可稳定操作（前置靠运气、无界时长、位置随生成变化而不可知）？
3. suff: 哪些判据要求的行为在其所属里程碑的 spec 文本里没有描述（模型无从知道要建）？
每个 finding 带 quote（从上文一字不差抄出，<=80字符）。拿不准不输出。
格式: {{"dep":[{{"milestone":"...","score":0,"note":"...","quote":"..."}}],"hint":[{{"criterion":"...","note":"...","quote":"..."}}],"suff":[{{"criterion":"...","note":"...","quote":"..."}}]}}

{chr(10).join(blocks)}"""
    data = extract_json(llm_call(prompt, model))
    if not isinstance(data, dict):
        return [Issue("I", "C0", "C 层 LLM 响应无法解析为 JSON，本层跳过")], 0
    fulltext = "\n".join(b for b in blocks)
    issues: list[Issue] = []
    dropped = 0
    for d in data.get("dep", []) or []:
        if d.get("score") not in (0, 1) or not quote_ok(d.get("quote", ""), fulltext):
            dropped += d.get("score") in (0, 1)
            continue
        sev = "W" if d["score"] == 0 else "I"
        issues.append(Issue(sev, "C-DEP", f"{d.get('milestone')}: 依赖链评分 {d['score']}/2 — {d.get('note','')[:120]}",
                            ms=d.get("milestone"), quote=d.get("quote")))
    for h in data.get("hint", []) or []:
        if h.get("criterion") not in crits or not quote_ok(h.get("quote", ""), fulltext):
            dropped += 1
            continue
        issues.append(Issue("W", "C-HINT", f"{h['criterion']}: 验证动作可操作性存疑 — {h.get('note','')[:120]}",
                            crit=h["criterion"], quote=h.get("quote")))
    for s in data.get("suff", []) or []:
        if s.get("criterion") not in crits or not quote_ok(s.get("quote", ""), fulltext):
            dropped += 1
            continue
        issues.append(Issue("W", "C-SUFF", f"{s['criterion']}: 所属里程碑 spec 未覆盖其要求 — {s.get('note','')[:120]}",
                            crit=s["criterion"], quote=s.get("quote")))
    return issues, dropped


def audit_suite(suite_id: str, suite: dict, llm: dict | None = None) -> dict:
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
            issues.append(Issue("W", "R1", f"{m['id']} state_fields 为空（若非纯展示里程碑则有问题）", ms=m["id"]))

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
            issues.append(Issue("E", "R6", f"{cid}: 无 check_type/evidence_channel，judge 只能按默认 scene_graph 路由", crit=cid))
        elif ct not in ROUTED_CHECK_TYPES:
            issues.append(Issue("E", "R6", f"{cid}: check_type={ct_raw!r} 不在 judge 证据路由表内（judge 会自由发挥证据通道）", crit=cid))

        if mi is None:
            continue  # S1 已报未归属

        vis = cum_fields[mi]
        # R2: hint 引用不可见字段 = ERROR（hint 是 judge 的指令）；仅 description 引用 = WARN
        hint_f, desc_f = word_hits(fields_all, hint), word_hits(fields_all, desc)
        own_new = set(spec[mi].get("state_fields", []))
        for f in sorted(hint_f - vis):
            owner = next((m["id"] for m in spec if f in m.get("state_fields", [])), "?")
            issues.append(Issue("E", "R2", f"{cid}(→{spec[mi]['id']}) hint 用了字段 {f!r}，"
                                           f"但它属 {owner}，cp{mi+1} 时模型未被告知要暴露它", crit=cid, ms=spec[mi]["id"]))
        for f in sorted(desc_f - vis - hint_f):
            owner = next((m["id"] for m in spec if f in m.get("state_fields", [])), "?")
            issues.append(Issue("W", "R2", f"{cid}(→{spec[mi]['id']}) description 提及未可见字段 {f!r}（属 {owner}）", crit=cid, ms=spec[mi]["id"]))

        # R3: 资产可见性，同样 hint=ERROR / description=WARN
        if declares_assets:
            for key, toks in a_toks.items():
                in_hint = any(word_hits([t], hint) for t in toks)
                in_desc = any(word_hits([t], desc) for t in toks)
                if key not in cum_assets[mi]:
                    if in_hint:
                        issues.append(Issue("E", "R3", f"{cid}(→{spec[mi]['id']}) hint 要求资产 {key!r}，该里程碑不可见", crit=cid, ms=spec[mi]["id"]))
                    elif in_desc:
                        issues.append(Issue("W", "R3", f"{cid}(→{spec[mi]['id']}) description 要求资产 {key!r}，该里程碑不可见", crit=cid, ms=spec[mi]["id"]))

        # R4: single-source rule — if assertions exist, description must NOT contain thresholds
        desc_cmp = set(CMP_NUM_RE.findall(desc))
        has_assertions = bool(c.get("assertions"))
        if has_assertions and desc_cmp:
            issues.append(Issue("E", "R4", f"{cid}: description 含比较阈值 {sorted(desc_cmp)}，"
                                           f"但已有 assertions → 阈值只许出现在 assertions（单源规则）", crit=cid))
        elif not has_assertions:
            hint_nums = set(NUM_RE.findall(hint))
            stray = sorted(desc_cmp - hint_nums)
            if stray:
                issues.append(Issue("W", "R4", f"{cid}: description 含比较阈值 {stray}，hint 中无对应数字 → 双源阈值疑似矛盾", crit=cid))

        # R2 extension: assertions.field also counts as field references for visibility check
        assertion_fields: set[str] = set()
        for a in (c.get("assertions") or []):
            f = a.get("field")
            if f and f != "__arena_state":  # __arena_state is the container, always exists
                # Handle dot-paths: take the root field name
                assertion_fields.add(f.split(".")[0])
        for f in sorted(assertion_fields - vis):
            owner = next((m["id"] for m in spec if f in m.get("state_fields", [])), "?")
            issues.append(Issue("E", "R2", f"{cid}(→{spec[mi]['id']}) assertion 引用字段 {f!r}，"
                                           f"但它属 {owner}，cp{mi+1} 时模型未被告知要暴露它", crit=cid, ms=spec[mi]["id"]))

        # R5 素材：本判据是否引用了所属里程碑自己新增的字段
        if own_new and not ((hint_f | desc_f) & own_new):
            issues.append(Issue("W", "R5", f"{cid}(→{spec[mi]['id']}) 未引用本里程碑任何新增字段 {sorted(own_new)[:4]}…", crit=cid, ms=spec[mi]["id"]))

        # Assertion schema validation (lightweight, no jsonschema dep)
        VALID_MODES = {"deterministic", "agent"}
        VALID_OPS = {">", ">=", "<", "<=", "==", "!=", "exists", "is_number", "is_true",
                     "is_false", "increases", "decreases", "delta_gt", "matches_regex"}
        VALID_SAMPLING = {"final", "max_during", "delta", "sustained"}
        for ai, a in enumerate(c.get("assertions") or []):
            a_id = a.get("id", f"assertion[{ai}]")
            if not a.get("id"):
                issues.append(Issue("E", "R8", f"{cid}: assertion #{ai} 缺 id"))
            mode = a.get("mode")
            if mode not in VALID_MODES:
                issues.append(Issue("E", "R8", f"{cid}/{a_id}: mode={mode!r} 不合法（须 deterministic|agent）"))
            if mode == "deterministic":
                if not a.get("field"):
                    issues.append(Issue("E", "R8", f"{cid}/{a_id}: deterministic 缺 field"))
                if a.get("op") not in VALID_OPS:
                    issues.append(Issue("E", "R8", f"{cid}/{a_id}: op={a.get('op')!r} 不合法"))
            samp = a.get("sampling", "final")
            if samp not in VALID_SAMPLING:
                issues.append(Issue("E", "R8", f"{cid}/{a_id}: sampling={samp!r} 不合法"))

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
        issues.append(Issue("W", "A1", f"{cid}: 判据无任何状态字段锚点（纯语义判定，judge 方差高危）", crit=cid))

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

    # ── LLM 层（可选）：B=语义抽取→规则终判，C=设计评审 advisory ──────────────
    llm_dropped = 0
    if llm:
        try:
            bi, d1 = llm_layer_b(crits, fields_all, a_toks, cum_fields, cum_assets,
                                 crit_ms, spec, declares_assets, llm["model"], llm["strict"])
            ci, d2 = llm_layer_c(entry, spec, crits, llm["model"])
            issues += bi + ci
            llm_dropped = d1 + d2
        except Exception as e:
            issues.append(Issue("I", "L0", f"LLM 层异常跳过: {type(e).__name__}: {e}"))

    n_e = sum(1 for i in issues if i.sev == "E")
    n_w = sum(1 for i in issues if i.sev == "W")
    tier = "C-需修" if n_e else ("B-需人审" if n_w else "A-待补断言")
    ctx = {
        "criteria": {cid: {"description": c.get("description", ""),
                           "hint": c.get("verification_hint", ""),
                           "check_type": c.get("check_type") or c.get("evidence_channel"),
                           "milestone": spec[crit_ms[cid]]["id"] if cid in crit_ms else None,
                           "has_assertions": bool(c.get("assertions"))}
                     for cid, c in crits.items()},
        "milestones": [{"id": m["id"], "title": m.get("title", ""),
                        "state_fields": m.get("state_fields", []),
                        "assets": m.get("assets", []), "criteria": m.get("criteria", [])}
                       for m in spec],
    }
    return {"suite": suite_id, "tier": tier, "s1": s1_ok, "errors": n_e, "warns": n_w,
            "criteria": len(crits), "milestones": len(spec),
            "det_pct": round(100 * det_n / total_cl) if total_cl else 0,
            "strat_pct": round(100 * strat_n / total_cl) if total_cl else 0,
            "sem_pct": round(100 * sem_n / total_cl) if total_cl else 0,
            "coupling": round(coupling, 2), "tested": tested,
            "llm_dropped": llm_dropped, "issues": issues, "ctx": ctx}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--md", default=str(REPORT))
    ap.add_argument("--llm", action="store_true",
                    help="启用 LLM 语义层（B=隐式引用抽取→规则终判 W 级，C=设计评审 advisory）")
    ap.add_argument("--llm-model", default="qwen3.7-plus")
    ap.add_argument("--strict-llm", action="store_true",
                    help="B 层 hint 锚定的隐式引用升级为 ERROR（默认 WARN，因抽取层含 LLM）")
    args = ap.parse_args()
    llm = {"model": args.llm_model, "strict": args.strict_llm} if args.llm else None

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
        results.append(audit_suite(d.name, suite, llm=llm))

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

    # ── findings.json（机器可读）+ review.html（人审工作台）──────────────────
    import datetime
    payload = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "llm_enabled": bool(llm),
        "llm_model": (llm or {}).get("model"),
        "suites": [],
    }
    for r in results:
        items = []
        for i in r["issues"]:
            d = i.to_dict()
            d["id"] = hashlib.sha1(f"{r['suite']}|{d['rule']}|{d['msg']}".encode()).hexdigest()[:12]
            d["source"] = "llm" if d["rule"] in ("R2L", "R3L", "C-DEP", "C-HINT", "C-SUFF", "B0", "C0", "L0") else "rule"
            items.append(d)
        payload["suites"].append({k: r[k] for k in ("suite", "tier", "s1", "errors", "warns",
                                                    "criteria", "milestones", "det_pct", "strat_pct",
                                                    "sem_pct", "coupling", "tested")}
                                 | {"issues": items, "ctx": r["ctx"]})
    fj = out.parent / "findings.json"
    fj.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    print(f"结构化 findings → {fj}")
    try:
        from admission_review import render_html
        hp = out.parent / "review.html"
        render_html(payload, hp)
        print(f"人审工作台 → {hp}   （浏览器直接打开；决议存 localStorage，可导出 JSON）")
    except Exception as e:
        print(f"review.html 生成失败（findings.json 仍可用）: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
