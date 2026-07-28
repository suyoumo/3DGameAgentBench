"""admission_review.py — 把 task_admission 的 findings.json 渲染成单文件人审工作台 review.html。

设计目标：双击就能用（file:// 打开、零依赖、无服务器）。
- 按 suite 分组的 finding 卡片，带完整上下文（判据 description/hint/check_type、里程碑字段）
- 筛选：定档 / 严重度 / 规则 / 来源(规则|LLM) / 审阅状态 / 全文搜索
- 逐条决议：✅确认需修 / ❌驳回误报 / 备注 —— 存 localStorage（key 为 finding 稳定哈希，
  重新生成 HTML 不丢决议），可导出/导入 decisions JSON（回灌给干活 agent 的工单输入），
  可导出"已确认清单.md"。

用法：
  .venv/bin/python probe_longhorizon/admission_review.py [findings.json] [review.html]
  （task_admission.py 跑完会自动调用本模块）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>题目准入人审工作台</title>
<style>
:root { --e:#d33; --w:#b80; --i:#888; --ok:#2a7; --rej:#a6a; }
* { box-sizing:border-box; }
body { font:14px/1.5 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif; margin:0; background:#f5f6f8; color:#222; }
header { position:sticky; top:0; z-index:9; background:#fff; border-bottom:1px solid #ddd; padding:10px 18px; }
h1 { font-size:16px; margin:0 0 6px; }
.meta { color:#777; font-size:12px; }
.bar { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; align-items:center; }
.bar select,.bar input[type=text] { padding:4px 8px; border:1px solid #ccc; border-radius:6px; background:#fff; font-size:13px; }
.bar input[type=text] { width:220px; }
.chip { display:inline-block; padding:1px 8px; border-radius:10px; font-size:12px; color:#fff; }
.chip.E{background:var(--e)} .chip.W{background:var(--w)} .chip.I{background:var(--i)}
.chip.llm{background:#46c} .chip.rule{background:#579}
.tier-A{color:#2a7} .tier-B{color:#b80} .tier-C{color:#d33}
.progress { margin-left:auto; font-size:13px; color:#555; }
button { padding:4px 10px; border:1px solid #ccc; border-radius:6px; background:#fff; cursor:pointer; font-size:13px; }
button:hover{background:#eef}
main { padding:14px 18px; max-width:1180px; margin:0 auto; }
details.suite { background:#fff; border:1px solid #ddd; border-radius:10px; margin-bottom:12px; overflow:hidden; }
details.suite>summary { padding:10px 14px; cursor:pointer; font-weight:600; display:flex; gap:10px; align-items:center; }
.scount { font-weight:400; color:#777; font-size:12px; }
.card { border-top:1px solid #eee; padding:10px 14px; display:grid; grid-template-columns:1fr 300px; gap:12px; }
.card.accept{border-left:4px solid var(--ok)} .card.reject{border-left:4px solid var(--rej); opacity:.65}
.card.pending{border-left:4px solid transparent}
.msg{margin:4px 0 6px; font-size:13.5px}
.quote{background:#f4f0e4; border-left:3px solid #d8c27a; padding:4px 8px; font-size:12.5px; margin:4px 0; white-space:pre-wrap}
.ctx{background:#f7f8fa; border:1px solid #e5e8ee; border-radius:8px; padding:8px 10px; font-size:12px; color:#444}
.ctx b{color:#222}
.ctx .lbl{color:#889; margin-right:4px}
.acts{display:flex; gap:6px; margin-top:6px; align-items:center}
.acts button.on-a{background:var(--ok); color:#fff; border-color:var(--ok)}
.acts button.on-r{background:var(--rej); color:#fff; border-color:var(--rej)}
.acts input{flex:1; padding:4px 8px; border:1px solid #ccc; border-radius:6px; font-size:12.5px}
.empty{color:#999; text-align:center; padding:40px}
</style>
</head>
<body>
<header>
  <h1>题目准入人审工作台 <span class="meta" id="genmeta"></span></h1>
  <div class="bar">
    <select id="f_suite"><option value="">全部 suite</option></select>
    <select id="f_tier"><option value="">全部定档</option><option>C-需修</option><option>B-需人审</option><option>A-待补断言</option></select>
    <select id="f_sev"><option value="">全部严重度</option><option value="E">E 错误</option><option value="W">W 警告</option><option value="I">I 信息</option></select>
    <select id="f_rule"><option value="">全部规则</option></select>
    <select id="f_src"><option value="">规则+LLM</option><option value="rule">仅规则层</option><option value="llm">仅 LLM 层</option></select>
    <select id="f_st"><option value="">全部状态</option><option value="pending">未审</option><option value="accept">已确认</option><option value="reject">已驳回</option></select>
    <input type="text" id="f_q" placeholder="搜索 判据id / 字段 / 文本…">
    <button onclick="exportDecisions()">导出决议 JSON</button>
    <button onclick="document.getElementById('imp').click()">导入</button>
    <input type="file" id="imp" style="display:none" accept=".json" onchange="importDecisions(this)">
    <button onclick="exportMd()">导出已确认清单.md</button>
    <span class="progress" id="prog"></span>
  </div>
</header>
<main id="main"></main>
<script>
const DATA = __DATA__;
const LS = "ta_review_v1";
let st = JSON.parse(localStorage.getItem(LS) || "{}");
function save(){ localStorage.setItem(LS, JSON.stringify(st)); }
function dec(id){ return st[id] || {}; }
function setDec(id, v){ const d = dec(id); if (d.v === v) delete d.v; else d.v = v; st[id]=d; save(); render(); }
function setNote(id, n){ const d = dec(id); d.n = n; st[id]=d; save(); refreshProg(); }
function esc(s){ return (s??"").toString().replace(/[&<>"]/g, c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
function allIssues(){ return DATA.suites.flatMap(s => s.issues.map(i => ({...i, _suite:s.suite, _tier:s.tier}))); }
function refreshProg(){
  const all = allIssues(); const done = all.filter(i => dec(i.id).v).length;
  const acc = all.filter(i => dec(i.id).v === "accept").length;
  document.getElementById("prog").textContent = `已审 ${done}/${all.length}（确认 ${acc} · 驳回 ${done-acc}）`;
}
function filters(){
  return { su:f_suite.value, ti:f_tier.value, se:f_sev.value, ru:f_rule.value, sr:f_src.value, stq:f_st.value, q:f_q.value.trim().toLowerCase() };
}
function pass(i, f){
  if (f.su && i._suite !== f.su) return false;
  if (f.ti && i._tier !== f.ti) return false;
  if (f.se && i.sev !== f.se) return false;
  if (f.ru && i.rule !== f.ru) return false;
  if (f.sr && i.source !== f.sr) return false;
  const v = dec(i.id).v || "pending";
  if (f.stq && v !== f.stq) return false;
  if (f.q && !(`${i.msg} ${i.crit||""} ${i.ms||""} ${i.quote||""}`.toLowerCase().includes(f.q))) return false;
  return true;
}
function ctxHtml(s, i){
  const c = i.crit && s.ctx.criteria[i.crit];
  const m = s.ctx.milestones.find(x => x.id === (i.ms || (c && c.milestone)));
  let h = "";
  if (c) h += `<div><span class="lbl">判据</span><b>${esc(i.crit)}</b> <span class="lbl">check_type</span>${esc(c.check_type)}${c.has_assertions?' <span class="lbl">✓assertions</span>':''}</div>
  <div><span class="lbl">description</span>${esc(c.description)}</div>
  <div><span class="lbl">hint</span>${esc(c.hint)}</div>`;
  if (m) h += `<div style="margin-top:4px"><span class="lbl">里程碑</span><b>${esc(m.id)}</b> ${esc(m.title)}<br>
  <span class="lbl">新增字段</span>${esc((m.state_fields||[]).join(", ")||"（无）")}<br>
  <span class="lbl">资产</span>${esc((m.assets||[]).join(", ")||"（无）")}</div>`;
  return h || '<span class="lbl">（suite 级 finding，无判据上下文）</span>';
}
function render(){
  const f = filters(); const root = document.getElementById("main"); root.innerHTML = "";
  let shown = 0;
  for (const s of DATA.suites){
    const items = s.issues.map(i => ({...i, _suite:s.suite, _tier:s.tier})).filter(i => pass(i, f));
    if (!items.length) continue;
    shown += items.length;
    const det = document.createElement("details"); det.className = "suite"; det.open = true;
    det.innerHTML = `<summary><span class="tier-${s.tier[0]}">${s.tier}</span> ${esc(s.suite)}
      <span class="scount">E=${s.errors} W=${s.warns} · 判据 ${s.criteria} · 耦合 ${s.coupling} · det/strat/sem ${s.det_pct}/${s.strat_pct}/${s.sem_pct}% ${s.tested?"· 有实跑":""}（筛中 ${items.length} 条）</span></summary>`;
    for (const i of items){
      const v = dec(i.id).v || "pending";
      const card = document.createElement("div"); card.className = `card ${v}`;
      card.innerHTML = `<div>
        <span class="chip ${i.sev}">${i.sev}</span> <span class="chip ${i.source}">${i.source==="llm"?"LLM":"规则"}</span>
        <b>[${esc(i.rule)}]</b>
        <div class="msg">${esc(i.msg)}</div>
        ${i.quote ? `<div class="quote">“${esc(i.quote)}”</div>` : ""}
        <div class="acts">
          <button class="${v==='accept'?'on-a':''}" onclick="setDec('${i.id}','accept')">✅ 确认需修</button>
          <button class="${v==='reject'?'on-r':''}" onclick="setDec('${i.id}','reject')">❌ 驳回误报</button>
          <input placeholder="备注（修法/理由）…" value="${esc(dec(i.id).n||"")}" onchange="setNote('${i.id}', this.value)">
        </div></div>
        <div class="ctx">${ctxHtml(s, i)}</div>`;
      det.appendChild(card);
    }
    root.appendChild(det);
  }
  if (!shown) root.innerHTML = '<div class="empty">当前筛选无 finding</div>';
  refreshProg();
}
function exportDecisions(){
  const out = { exported: new Date().toISOString(), decisions: [] };
  for (const i of allIssues()){
    const d = dec(i.id);
    if (d.v || d.n) out.decisions.push({ id:i.id, suite:i._suite, rule:i.rule, crit:i.crit, ms:i.ms, verdict:d.v||"pending", note:d.n||"", msg:i.msg });
  }
  dl("review_decisions.json", JSON.stringify(out, null, 1));
}
function importDecisions(inp){
  const fr = new FileReader();
  fr.onload = () => { try {
    for (const d of JSON.parse(fr.result).decisions||[]) st[d.id] = { v: d.verdict==="pending"?undefined:d.verdict, n: d.note };
    save(); render();
  } catch(e){ alert("导入失败: "+e); } };
  fr.readAsText(inp.files[0]);
}
function exportMd(){
  let md = `# 已确认需修清单（人审决议）\n\n生成: ${new Date().toISOString()}\n`;
  for (const s of DATA.suites){
    const acc = s.issues.filter(i => dec(i.id).v === "accept");
    if (!acc.length) continue;
    md += `\n## ${s.suite}（${s.tier}）\n`;
    for (const i of acc) md += `- [${i.sev}-${i.rule}] ${i.msg}${dec(i.id).n?`\n  - 备注: ${dec(i.id).n}`:""}\n`;
  }
  dl("confirmed_fixes.md", md);
}
function dl(name, text){
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], {type:"text/plain"})); a.download = name; a.click();
}
// init
document.getElementById("genmeta").textContent = `生成于 ${DATA.generated} · LLM层 ${DATA.llm_enabled?("已启用("+DATA.llm_model+")"):"未启用"} · ${DATA.suites.length} 题`;
const suites = DATA.suites.map(s=>s.suite);
for (const s of suites) f_suite.add(new Option(s, s));
for (const r of [...new Set(allIssues().map(i=>i.rule))].sort()) f_rule.add(new Option(r, r));
for (const el of ["f_suite","f_tier","f_sev","f_rule","f_src","f_st"]) document.getElementById(el).onchange = render;
f_q.oninput = () => render();
render();
</script>
</body>
</html>
"""


def render_html(payload: dict, out_path: Path | str) -> Path:
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = TEMPLATE.replace("__DATA__", data)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return out


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "artifacts" / "task_audit" / "findings.json"
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.parent / "review.html"
    render_html(json.loads(src.read_text()), dst)
    print(f"review.html → {dst}")
