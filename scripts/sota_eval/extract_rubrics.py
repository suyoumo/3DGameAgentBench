#!/usr/bin/env python3
"""Structurally extract per-round scoring points (评分点) and the final
cumulative rubric (R/N sets) from task design docs (供题文档.md) into JSON.

Sources:
  * 187-task set  : 新题/累计要跑的带评估点/<date>_<N>_<name>/供题文档.md   -> T{N:03d}
  * user set 2-38 : 新高质量题目/<N>_<name>/供题文档.md                      -> U{N:03d}
  * user set 39-53: 新高质量题目_921/<name>/供题文档.md (fixed numbering)    -> U{N:03d}

Output: OUTPUT_DATA/sota_eval/rubrics/<KEY>.json + _summary.json

Tasks whose docs are too irregular for the generic parser are covered by
hand-written JSON under rubrics/_manual/<KEY>.json; when such a file exists it
replaces the parsed result (extraction_quality="manual").

Usage:  python extract_rubrics.py [--only KEY,KEY] [--set T|U]
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from pathlib import Path

from runtime import OUTPUT_ROOT, require_directory, resolve_path

SET187 = USER_A = USER_B = None
OUT = OUTPUT_ROOT / "rubrics"
MANUAL = OUT / "_manual"

USER_B_MAP = {
    39: "Age of Empires_唐桢桁",
    40: "WarCraft唐桢桁",
    41: "battlegrounds_last_circle_王昊",
    42: "breakfast_shop_3d_鸮",
    43: "desert_ruins_survey_3d_祝修远",
    44: "devil_slayer_Xiatao Sun",
    45: "discover_Jomei",
    46: "neon_rhythm_lanes_3d_祝修远",
    47: "operation_silent_harbor_3d_连泽涛",
    48: "outbreak_command_3d_GeminiLight",
    49: "rtt_Jomei",
    50: "sky_pirates_Xiatao Sun",
    51: "skyport_rush_3d_GeminiLight",
    52: "arctic_station_3d_siyuan",
    53: "night_shift_ward_3d_siyuan",
}

# --------------------------------------------------------------------------
# markdown helpers
# --------------------------------------------------------------------------

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def split_row(line: str) -> list[str]:
    """Split a markdown table row into cells. Honors escaped pipes (\\|) and
    pipes inside `code spans`."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, in_code, i = [], [], False, 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def split_row_plain(line: str) -> list[str]:
    """Same but ignores code spans (fallback when backticks are unbalanced)."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    parts = re.split(r"(?<!\\)\|", s)
    return [p.replace("\\|", "|").strip() for p in parts]


def is_sep(line: str) -> bool:
    return bool(re.match(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$", line)) and "-" in line


def parse_tables(lines: list[str]):
    """Yield dicts {start, end, header, rows:[cells]} for every pipe table.
    Multi-line rows (a row whose text wraps onto following non-pipe lines, or
    a row with fewer cells than the header whose continuation starts on the
    next line) are joined with '\\n'."""
    tables = []
    i, n = 0, len(lines)
    while i < n - 1:
        ln = lines[i]
        if ln.lstrip().startswith("|") and is_sep(lines[i + 1]):
            header = split_row(ln)
            ncol = len(header)
            rows, j = [], i + 2
            while j < n:
                cur = lines[j]
                if not cur.strip():
                    # a stray blank line inside a table: continue if the next line is
                    # another body row with the same column count (not a new table)
                    nxt = lines[j + 1] if j + 1 < n else ""
                    nxt2 = lines[j + 2] if j + 2 < n else ""
                    if nxt.lstrip().startswith("|") and not is_sep(nxt2) and len(split_row(nxt)) == ncol \
                            and rows and rows[-1]["closed"]:
                        j += 1
                        continue
                    break
                if not cur.lstrip().startswith("|"):
                    # continuation of a wrapped row?
                    if rows and not rows[-1]["closed"]:
                        rows[-1]["text"] += "\n" + cur.strip()
                        rows[-1]["closed"] = cur.rstrip().endswith("|")
                        j += 1
                        continue
                    break
                if rows and not rows[-1]["closed"]:
                    # previous row not terminated by '|': treat as continuation
                    rows[-1]["text"] += "\n" + cur.strip()
                    rows[-1]["closed"] = cur.rstrip().endswith("|")
                    j += 1
                    continue
                rows.append({"text": cur.strip(), "closed": cur.rstrip().endswith("|")})
                j += 1
            parsed = []
            for r in rows:
                cells = split_row(r["text"])
                if len(cells) != ncol:
                    alt = split_row_plain(r["text"])
                    if len(alt) == ncol:
                        cells = alt
                if len(cells) > ncol:
                    # unescaped math pipes like '|θ|≤10°': only ' | ' (space both sides) separates cells
                    body = r["text"].strip()
                    body = body[1:] if body.startswith("|") else body
                    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
                    alt = [c.strip() for c in re.split(r"(?<=\s)\|(?=\s)", " " + body + " ")]
                    if len(alt) == ncol:
                        cells = alt
                if len(cells) > ncol >= 2:
                    cells = cells[:ncol - 1] + [" | ".join(cells[ncol - 1:])]
                parsed.append([c.replace("\n", " ").strip() if False else c for c in cells])
            tables.append({"start": i, "end": j, "header": header, "rows": parsed})
            i = j
        else:
            i += 1
    return tables


def headings(lines):
    out = []
    in_fence = False
    for idx, ln in enumerate(lines):
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING_RE.match(ln)
        if m:
            out.append((idx, len(m.group(1)), m.group(2).strip()))
    return out


def strip_md(s: str) -> str:
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    return s.strip()


# --------------------------------------------------------------------------
# column semantics
# --------------------------------------------------------------------------

ID_HDR = re.compile(r"^(#|ID|编号|序号|No\.?|点位|评分点编号|R#|N#|R\s*ID|N\s*ID)$", re.I)
NAME_KW = ["评分点", "条目", "内容", "最终功能", "功能要求", "要求", "不应保留", "不应具备", "不应出现",
           "断言", "检查摘要", "映射", "可观察最终能力", "最终语义", "反向检查", "操作方法", "操作"]
CRIT_KW = ["怎么算对", "判对", "算对", "判定", "判断", "判法", "可观察", "预期", "通过", "看到什么",
           "English criterion", "阈值", "说明"]
SCORE_COL = re.compile(r"(opus|kimi|gpt|codex|cursor|claude|glm|qwen|fable|sol|模型\s*[A-Z]|结果|得分|分值|备注|本轮结果|状态)", re.I)
SOURCE_KW = ["来源", "映射来源", "来源轮", "来源映射", "精确来源"]
CHECK_KW = ["判定操作", "判法", "判定", "对照判法", "判定方式", "检查"]


def col_index(header, kws, exclude=()):
    for kw in kws:
        for k, h in enumerate(header):
            if k in exclude:
                continue
            if kw.lower() in h.lower():
                return k
    return None


def classify_point_table(t):
    """Return mapping {id, name, crit} or None if not a scoring-point table."""
    h = [strip_md(x) for x in t["header"]]
    if not h:
        return None
    id_col = 0 if ID_HDR.match(h[0]) else None
    if id_col is None:
        return None
    rest = [k for k in range(1, len(h))]
    # name column: explicit 评分点 first
    name_col = None
    for kw in ["评分点", "条目", "内容", "检查摘要", "中文"]:
        name_col = col_index(h, [kw], exclude=(0,))
        if name_col is not None:
            break
    crit_col = col_index(h, CRIT_KW, exclude=(0, name_col) if name_col is not None else (0,))
    if name_col is None:
        # "操作方法 | 判对标准" / "操作 | 可观察结果" / "映射 | 操作与可观察预期"
        name_col = col_index(h, ["操作方法", "操作", "映射"], exclude=(0, crit_col) if crit_col is not None else (0,))
    if name_col is None and len(rest) >= 1:
        name_col = rest[0]
    if crit_col is None:
        cands = [k for k in rest if k != name_col and not SCORE_COL.search(h[k])]
        crit_col = cands[0] if cands else None
    return {"id": id_col, "name": name_col, "crit": crit_col, "header": h}


ROUND_HEAD_RE = re.compile(r"^(?:\*\*)?\s*(?:C|R|Round\s*|第\s*)(\d+)\s*(?:轮)?(?![\d#])(.*)$", re.I)
ROUND_EXCLUDE = re.compile(r"取舍注记|操作速查|操作表|评分汇总|视觉谓词")

CHANGE_WORDS = r"(build|add|modify|remove|bind|integrate|refactor|replace|extend|polish|fix|regress\w*|新增|修改|移除|绑定|重构)"


def parse_round_heading(text):
    t = strip_md(text)
    m = re.match(r"^C(\d+)(?![\d#])\s*(.*)$", t)
    if not m:
        m = re.match(r"^第\s*(\d+)\s*轮\s*(.*)$", t)
    if not m:
        m = re.match(r"^Round\s*(\d+)\s*(.*)$", t, re.I)
    if not m:
        return None
    if ROUND_EXCLUDE.search(t):
        return None
    k = int(m.group(1))
    rest = m.group(2).strip()
    change = None
    # parenthetical (Build) / （add，10 点） / ｜Add + Modify｜8 个评分点
    pm = re.search(r"[（(]([^）)]*)[）)]\s*$", rest)
    sub_title = ""
    if pm and re.search(CHANGE_WORDS, pm.group(1), re.I):
        inner = pm.group(1)
        parts = re.split(r"[：:，,；;]|\s+[—–-]+\s+", inner)
        change = parts[0].strip()
        if len(parts) > 1 and not re.search(r"\d+\s*(个)?\s*(评分)?点|项", parts[1]):
            sub_title = parts[1].strip()
        rest = rest[: pm.start()].strip()
    else:
        pm = re.search(r"[｜|]\s*([^｜|]+?)\s*[｜|]", rest)
        if pm and re.search(CHANGE_WORDS, pm.group(1), re.I):
            change = pm.group(1).strip()
            rest = (rest[: pm.start()]).strip()
        elif pm is None:
            pm2 = re.search(r"[（(]([^）)]*)[）)]", rest)
            if pm2 and re.search(CHANGE_WORDS, pm2.group(1), re.I):
                change = re.split(r"[，,；;]", pm2.group(1))[0].strip()
                rest = (rest[: pm2.start()] + rest[pm2.end():]).strip()
    title = re.sub(r"^[—–\-:：·\s]+", "", rest).strip()
    title = re.sub(r"[｜|].*$", "", title).strip()
    if not title and sub_title:
        title = sub_title
    if re.fullmatch(r"[（(][^）)]*[）)]", title or ""):
        title = ""  # only a '(10 点，V 2 个)' note
    return k, title, change


def norm_change(c):
    if not c:
        return None
    c = c.strip().strip("*").strip()
    c = re.sub(r"\s*\d+\s*(个)?\s*(评分)?点.*$", "", c).strip()
    parts = re.split(r"\s*(?:\+|/|、|＋|&| and )\s*", c)
    outp = []
    for p in parts:
        m = re.match(r"([A-Za-z]+)", p)
        if m:
            w = m.group(1).lower()
            outp.append(w.capitalize())
        elif p:
            outp.append(p)
    return " + ".join(outp) if outp else c


# --------------------------------------------------------------------------
# visual detection
# --------------------------------------------------------------------------

def visual_ids_in_block(block: str):
    """Return set of point numbers flagged visual by '（视觉类 #2 #9 = ...）'."""
    ids = set()
    for m in re.finditer(r"视觉[^\n]{0,6}?[类项][^\n#]{0,4}((?:#\s*\d+[\s、,，/]*)+)", block):
        ids |= {int(x) for x in re.findall(r"#\s*(\d+)", m.group(1))}
    for m in re.finditer(r"视觉[^\n]*?并入\s*((?:#\s*\d+[\s、,，/]*)+)", block):
        pass  # merged visual into behaviour points -> not independent visual
    return ids


def global_visual_ids(text: str):
    """'视觉项 5 个（C1#2、C1#9、C3#1…）' -> {(1,2),(1,9),...}"""
    ids = set()
    for m in re.finditer(r"视觉[^\n]{0,20}?(?:项|类)[^\n（(]{0,12}[（(]([^）)]*)[）)]", text):
        for a, b in re.findall(r"C(\d+)\s*#\s*(\d+)", m.group(1)):
            ids.add((int(a), int(b)))
    return ids


VIS_NAME_RE = re.compile(r"^(目视|视觉|画面|美术|氛围)|[【\[]\s*(V|视觉)\s*[】\]]|（视觉）|\(visual\)", re.I)
VIS_ANY_RE = re.compile(r"\*\*\[V\]\*\*|[【\[]\s*V\s*[】\]]|（视觉）|【视觉】")


# --------------------------------------------------------------------------
# non-table point formats
# --------------------------------------------------------------------------

def split_top(s: str, seps: str):
    """Split on any char in seps that is not inside （）()【】「」`…`."""
    out, cur, depth, code = [], [], 0, False
    for ch in s:
        if ch == "`":
            code = not code
        if not code:
            if ch in "（(【「[":
                depth += 1
            elif ch in "）)】」]":
                depth = max(0, depth - 1)
        if ch in seps and depth == 0 and not code:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur).strip())
    return [x for x in out if x]


def name_of(text: str) -> str:
    """Leading label of a list item: '**X**：…' or 'X：…' (short) -> X, else ''."""
    m = re.match(r"^\*\*(.+?)\*\*\s*[:：]", text)
    if m:
        return m.group(1).strip()
    m = re.match(r"^([^：:。；]{1,40}?)\s*[:：]", text)
    if m and "`" not in m.group(1)[:1]:
        return m.group(1).strip()
    return ""


NUM_ITEM = re.compile(r"^\s{0,3}(\d+)[.．、)]\s+(.*)$")


def list_points(block: list[str], rk: int):
    """Points given as (a) a numbered list, (b) '- `snake_id`：text' bullets under
    '当轮新增评分点', (c) '1. X；2. Y；…' on one line, or (d) an inline name list
    '**N 个评分点**：a；b；c' / '当轮评分点（N 项）：a、b、c' (names only)."""
    # (b) snake-id bullets
    pts, in_add = [], False
    for ln in block:
        if re.search(r"当轮新增评分点", ln):
            in_add = True
            continue
        if in_add:
            m = re.match(r"^\s+[-*]\s*`([A-Za-z0-9_]+)`\s*[:：]\s*(.*)$", ln)
            if m:
                pts.append({"id": f"C{rk}#{len(pts) + 1}", "name": m.group(1), "criterion": m.group(2).strip()})
                continue
            if ln.strip():
                in_add = False
    if pts:
        return pts, "bullets"
    # (a) numbered list (first list in the block after a line mentioning 评分点, else first list)
    start = 0
    for k, ln in enumerate(block):
        if re.search(r"评分点|Acceptance|验收", ln) and not NUM_ITEM.match(ln):
            start = k
            break
    items, cur, fence = [], None, False
    for ln in block[start:]:
        if ln.strip().startswith("```"):
            fence = not fence
        if fence:
            continue
        m = NUM_ITEM.match(ln)
        if m:
            cur = [int(m.group(1)), m.group(2).rstrip()]
            items.append(cur)
            continue
        if cur is not None:
            if ln.strip() and (ln.startswith("   ") or ln.startswith("\t")) and not ln.lstrip().startswith("|"):
                cur[1] += "\n" + ln.strip()
                continue
            if not ln.strip():
                continue
            break  # list ended
    if items and items[0][0] == 1 and len(items) >= 3:
        return [{"id": f"C{rk}#{n}", "name": name_of(t), "criterion": t} for n, t in items], "numbered"
    for ln in block:
        if re.match(r"^\s*1\.\s+.*[；;]\s*2\.\s+", ln):
            parts = re.split(r"(?:^|[；;]\s*)(\d+)\.\s+", ln.strip())
            got = [(int(parts[i]), parts[i + 1].strip().rstrip("。；;")) for i in range(1, len(parts) - 1, 2)]
            if got:
                return [{"id": f"C{rk}#{n}", "name": t, "criterion": ""} for n, t in got], "inline_numbered"
    # (d) inline name list
    for ln in block:
        m = re.search(r"(?:(\d+)\s*个(?:当轮)?评分点|当轮评分点)\**\s*(?:[（(]\s*(?:(\d+)\s*项|[^）)]*)[)）])?\**\s*[:：]\s*\**\s*(?:包括)?(.+)$", ln)
        if not m or not m.group(3).strip():
            continue
        declared = int(m.group(1) or m.group(2) or 0)
        body = m.group(3).strip().rstrip("。")
        items = split_top(body, "；;") if re.search(r"[；;]", body) else split_top(body, "、")
        if declared and len(items) < declared:
            # expand every '… 回归（a/b/c）' item into its sub-items; keep only if the count then matches
            exp = []
            for it in items:
                pm = re.search(r"回归\s*[（(]([^（）()]*)[）)]\s*$", it)
                subs = [x.strip() for x in re.split(r"[/、]", pm.group(1)) if x.strip()] if pm else []
                exp += [f"{it[: pm.start()].strip()}回归（{x}）" for x in subs] if len(subs) > 1 else [it]
            if len(exp) == declared:
                items = exp
        if declared and len(items) < declared:
            # expand '… 全回归（a/b/c）' style item into its sub-items
            for k, it in enumerate(items):
                pm = re.search(r"[（(]([^（）()]*)[）)]\s*$", it)
                if pm:
                    subs = [x.strip() for x in re.split(r"[/、]", pm.group(1)) if x.strip()]
                    if len(items) - 1 + len(subs) == declared:
                        pre = it[: pm.start()].strip()
                        items = items[:k] + [f"{pre}（{x}）" for x in subs] + items[k + 1:]
                        break
        return [{"id": f"C{rk}#{n + 1}", "name": t, "criterion": ""} for n, t in enumerate(items)], \
            ("inline_names" if not declared or declared == len(items) else f"inline_names(count {len(items)}!={declared})")
    return [], None


def removed_ids(block: list[str]):
    out = []
    for ln in block:
        m = re.search(r"(当轮移除评分点|反向断言（不应具备）)\**\s*[:：]\s*(.+)$", ln)
        if m:
            for sid in re.findall(r"`([A-Za-z0-9_]+)`", m.group(2)):
                out.append({"kind": m.group(1), "id": sid, "text": m.group(2).strip()})
    return out


def acceptance_from_prompt(path: Path):
    """Numbered 'Acceptance criteria/checks' list at the end of a round prompt."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    start = None
    for k, ln in enumerate(lines):
        if re.match(r"^#+\s*.*(Acceptance|acceptance checks)", ln) or re.match(r"^\*\*Acceptance", ln):
            start = k
    if start is None:
        return []
    items, cur = [], None
    for ln in lines[start + 1:]:
        m = NUM_ITEM.match(ln)
        if m:
            cur = [int(m.group(1)), m.group(2).rstrip()]
            items.append(cur)
            continue
        if cur is not None and ln.strip() and ln.startswith(" "):
            cur[1] += "\n" + ln.strip()
            continue
        if cur is not None and (not ln.strip()):
            continue
        if cur is not None:
            break
    return items


def doc_round_names(lines: list[str], tables):
    """Short per-round point names that some docs list outside round sections:
    '| C1 | 8 | `#1` X；`#2` Y |' rows or '### C1（8 项）' + '1. X；2. Y'."""
    names = {}
    for t in tables:
        for cells in t["rows"]:
            if cells and re.match(r"^C\d+$", strip_md(cells[0])):
                rk = int(strip_md(cells[0])[1:])
                txt = " ".join(cells[1:])
                if "`#1`" in txt:
                    segs = re.split(r"`#(\d+)`", txt)
                    d = {int(segs[i]): segs[i + 1].strip().rstrip("；;。| ").strip() for i in range(1, len(segs) - 1, 2)}
                    names[rk] = d
    return names


def index_table_points(tables):
    """Tables whose first column is 'C1#1' (e.g. '逐点评分索引')."""
    out = {}
    for t in tables:
        h = [strip_md(x) for x in t["header"]]
        rows = [c for c in t["rows"] if c and re.match(r"^C\d+#\d+$", strip_md(c[0]).replace(" ", ""))]
        if len(rows) < 3 or len(h) < 3:
            continue
        for cells in rows:
            a, b = strip_md(cells[0]).replace(" ", "")[1:].split("#")
            out.setdefault(int(a), []).append({"id": f"C{int(a)}#{int(b)}", "name": cells[1] if len(cells) > 1 else "",
                                               "criterion": cells[2] if len(cells) > 2 else "", "visual": False})
    return out


# --------------------------------------------------------------------------
# core parser
# --------------------------------------------------------------------------

def extract_doc(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    hs = headings(lines)
    tables = parse_tables(lines)
    issues = []

    title = ""
    for idx, lvl, t in hs:
        if lvl == 1:
            title = re.sub(r"^供题文档[^：:]{0,12}[:：]\s*", "", t)
            title = re.sub(r"\s*[—–-]*\s*供题文档\s*([（(][^）)]*[）)])?\s*$", "", title).strip()
            break

    # ---------------- final section boundaries ----------------
    final_start = None
    for idx, lvl, t in hs:
        if lvl <= 3 and re.search(r"末轮全集|最终功能全集|末轮复核|末轮全集统一评分|最终功能.*统一评分|最终全集|末轮.*统一评分|^末轮全集$", t) \
                and not parse_round_heading(t):
            final_start = idx
            final_lvl = lvl
            break
    final_end = len(lines)
    if final_start is not None:
        for idx, lvl, t in hs:
            if idx > final_start and lvl <= final_lvl:
                final_end = idx
                break

    # ---------------- round sections ----------------
    round_heads = []
    for n_, (idx, lvl, t) in enumerate(hs):
        if lvl < 2 or lvl > 4:
            continue
        if final_start is not None and final_start <= idx < final_end:
            continue
        r = parse_round_heading(t)
        if r:
            round_heads.append((idx, lvl, r))
    rounds = []
    gvis = global_visual_ids(text)
    for k_, (idx, lvl, (rk, rtitle, rchange)) in enumerate(round_heads):
        end = len(lines)
        for idx2, lvl2, t2 in hs:
            if idx2 > idx and (lvl2 <= lvl):
                end = idx2
                break
        if final_start is not None and idx < final_start < end:
            end = final_start
        block = "\n".join(lines[idx:end])
        if not rchange:
            m = re.search(r"变更类型\**\s*[:：]\s*\**\s*([^\n。；;]+)", block)
            if m:
                rchange = m.group(1).strip().strip("*`")
        vis_local = visual_ids_in_block(block)
        pts = []
        for t in tables:
            if not (idx < t["start"] < end):
                continue
            cm = classify_point_table(t)
            if not cm:
                continue
            for cells in t["rows"]:
                if not cells or cm["id"] >= len(cells):
                    continue
                pid = strip_md(cells[cm["id"]]).strip("` ")
                mnum = re.match(r"^(?:C\d+\s*#\s*|\d+-)?#?(\d+)$", pid)
                if not mnum:
                    continue
                num = int(mnum.group(1))
                name = cells[cm["name"]].strip() if cm["name"] is not None and cm["name"] < len(cells) else ""
                crit = cells[cm["crit"]].strip() if cm["crit"] is not None and cm["crit"] < len(cells) else ""
                if crit == "" and name and len([c for c in cm["header"][1:] if c]) == 1:
                    # single text column ('| # | 评分点 |'): the cell is the criterion
                    crit, name = name, ""
                if cm["header"][cm["name"]].startswith("中文") if cm["name"] is not None else False:
                    # '| # | 中文评分点与判定方法 | English … |': '**name**：criterion'
                    mm = re.match(r"^\*\*(.+?)\*\*\s*[:：]\s*(.*)$", name, re.S)
                    if mm:
                        name, crit = mm.group(1).strip(), mm.group(2).strip()
                    else:
                        crit = name
                extra = {}
                if cm["name"] is not None and "做到就算对" in cm["header"][cm["name"]]:
                    # '| # | 评分点（做到就算对） | 判断方式 |': the 评分点 cell is the pass condition
                    extra = {"method": crit}
                    crit = name
                visual = num in vis_local or (rk, num) in gvis or bool(VIS_NAME_RE.search(strip_md(name))) \
                    or bool(VIS_ANY_RE.search(name + " " + crit))
                pts.append({"id": f"C{rk}#{num}", "name": name, "criterion": crit, "visual": visual, **extra})
        if not pts:
            for t in tables:
                if idx < t["start"] < end and t["header"] and ID_HDR.match(strip_md(t["header"][0])):
                    h = [strip_md(x) for x in t["header"]]
                    cc = col_index(h, CRIT_KW, exclude=(0, 1))
                    for cells in t["rows"]:
                        rid = strip_md(cells[0]) if cells else ""
                        if re.match(r"^[RN]\d+$", rid):
                            pts.append({"id": f"C{rk}#{rid}", "name": cells[1] if len(cells) > 1 else "",
                                        "criterion": cells[cc] if cc is not None and cc < len(cells) else (cells[1] if len(cells) > 1 else ""),
                                        "visual": False})
        src_kind = "table" if pts else None
        if not pts:
            pts, src_kind = list_points(lines[idx + 1:end], rk)
            for p in pts:
                num = int(p["id"].split("#")[1])
                p["visual"] = num in vis_local or (rk, num) in gvis or bool(VIS_ANY_RE.search(p["name"] + " " + p["criterion"]))
        # duplicate numbering inside same round -> keep first
        seen, dedup = set(), []
        for p in pts:
            if p["id"] in seen:
                continue
            seen.add(p["id"])
            dedup.append(p)
        vm = re.search(r"视觉类?\s*(\d+)\s*个|V\s*(\d+)\s*个|视觉类\s*(\d+)\s*/\s*\d+", block)
        if vm:
            declared_v = int(next(g for g in vm.groups() if g is not None))
            flagged_v = sum(1 for p in dedup if p.get("visual"))
            if declared_v != flagged_v:
                issues.append(f"C{rk}: doc declares {declared_v} visual points, {flagged_v} identifiable as visual")
        rounds.append({"round": rk, "title": strip_md(rtitle), "change_type": norm_change(rchange),
                       "change_type_raw": rchange, "points": dedup, "_src": src_kind,
                       "_removed": removed_ids(lines[idx + 1:end])})

    # merge duplicate round numbers (e.g. '### C1' repeated in an appendix)
    merged = {}
    for r in rounds:
        if r["round"] in merged:
            if not merged[r["round"]]["points"] and r["points"]:
                merged[r["round"]] = r
            continue
        merged[r["round"]] = r
    rounds = [merged[k] for k in sorted(merged)]
    arc = {}
    for t in tables:
        for cells in t["rows"]:
            if len(cells) >= 2 and re.fullmatch(r"C\d+", strip_md(cells[0])):
                for c in cells[1:3]:
                    mm = re.match(r"^\s*\**\s*((?:build|add|modify|remove|bind|integrate|replace)(?:\s*[+/＋]\s*(?:build|add|modify|remove|bind|integrate|replace))*)\b", strip_md(c), re.I)
                    if mm:
                        arc.setdefault(int(strip_md(cells[0])[1:]), mm.group(1))
                        break
    for r in rounds:
        if not r["change_type"] and r["round"] in arc:
            r["change_type"] = norm_change(arc[r["round"]])
    idx_pts = index_table_points(tables)
    if idx_pts and not any(r["points"] for r in rounds):
        have = {r["round"]: r for r in rounds}
        for rk, pts in idx_pts.items():
            if rk in have:
                have[rk]["points"], have[rk]["_src"] = pts, "index_table"
            else:
                rounds.append({"round": rk, "title": "", "change_type": None, "change_type_raw": None,
                               "points": pts, "_src": "index_table", "_removed": []})
        rounds.sort(key=lambda r: r["round"])

    # ---------------- final R / N ----------------
    should, shouldnot = [], []
    rng = (final_start, final_end) if final_start is not None else (0, len(lines))

    def collect(lo, hi):
        sh, sn = [], []
        for t in tables:
            if not (lo <= t["start"] < hi):
                continue
            h = [strip_md(x) for x in t["header"]]
            if not h or not ID_HDR.match(h[0]):
                continue
            src_c = col_index(h, SOURCE_KW, exclude=(0,))
            chk_c = col_index(h, CHECK_KW, exclude=(0, 1))
            name_c = 1 if len(h) > 1 else None
            for cells in t["rows"]:
                if not cells:
                    continue
                rid = strip_md(cells[0]).strip("` ")
                if re.match(r"^R\d+[a-z]?$", rid):
                    sh.append({"id": rid, "name": cells[name_c] if name_c is not None and name_c < len(cells) else "",
                               "source": cells[src_c] if src_c is not None and src_c < len(cells) else ""})
                elif re.match(r"^N\d+[a-z]?$", rid):
                    item = {"id": rid, "name": cells[name_c] if name_c is not None and name_c < len(cells) else "",
                            "source": cells[src_c] if src_c is not None and src_c < len(cells) else ""}
                    item["check"] = cells[chk_c] if chk_c is not None and chk_c < len(cells) else ""
                    sn.append(item)
        return sh, sn

    should, shouldnot = collect(*rng)
    if not should and final_start is not None:
        should, shouldnot = collect(0, len(lines))
        if should:
            issues.append("R table found outside detected final section")
    if not should:
        # bullet form: '- R01 text ← C1#2' / '- **R01** text（C1）'
        lo, hi = rng
        last = None
        for ln in lines[lo:hi]:
            m = re.match(r"^\s*(?:[-*]\s+|\d+\.\s+)(.*)$", ln) or re.match(r"^(\*\*[RN]\d+.*)$", ln)
            if not m:
                if not ln.strip() or HEADING_RE.match(ln) or not ln.startswith(" "):
                    last = None if HEADING_RE.match(ln) else last
                continue
            flat = strip_md(m.group(1))
            m2 = re.match(r"^([RN]\d+[a-z]?)(?![\d])\s*[:：.、]?\s*(.*)$", flat)
            if not m2:
                # detail bullet under a '**R01. name** ← src' header line
                if last is not None and re.match(r"^\s*[-*]\s", ln):
                    last.setdefault("detail", []).append(flat)
                continue
            m = m2
            body = m.group(2).strip()
            src = ""
            sm = re.search(r"\s*(?:←|<-|⟵)\s*(.*)$", body)
            if sm:
                src, body = sm.group(1).strip(), body[: sm.start()].strip()
                cm_ = re.match(r"^([^：:]*?)\s*[：:]\s*(.+)$", src)
                if cm_ and re.match(r"^[C\d#+,，、\s\-–—/改版全回归prompt]+$", cm_.group(1), re.I):
                    src, body = cm_.group(1).strip(), f"{body}：{cm_.group(2).strip()}"
            item = {"id": m.group(1), "name": body.rstrip("*").strip(), "source": src}
            last = item
            if item["id"].startswith("R"):
                should.append(item)
            else:
                item["check"] = ""
                shouldnot.append(item)
        if len(should) < 3:
            should, shouldnot = [], []
        for it in should + shouldnot:
            if "detail" in it:
                it["detail"] = "\n".join(it["detail"])
        if should:
            issues.append("final R/N parsed from bullet list")
    if not should:
        # heading form: '### R01｜name' followed by 操作/通过/映射 lines
        for k_, (hidx, hlvl, ht) in enumerate(hs):
            m = re.match(r"^([RN]\d+[a-z]?)\s*[｜|:：.、—–\-]\s*(.+)$", strip_md(ht))
            if not m:
                continue
            hend = hs[k_ + 1][0] if k_ + 1 < len(hs) else len(lines)
            body = "\n".join(l.rstrip() for l in lines[hidx + 1:hend]).strip()
            sm = re.search(r"^(?:映射|来源|映射来源)\s*[:：]\s*(.+)$", body, re.M)
            item = {"id": m.group(1), "name": m.group(2).strip(), "source": sm.group(1).strip().rstrip("。") if sm else "",
                    "detail": body}
            if item["id"].startswith("R"):
                should.append(item)
            else:
                om = re.search(r"^(?:操作|判定操作|检查)\s*[:：]\s*(.+)$", body, re.M)
                item["check"] = om.group(1).strip() if om else ""
                shouldnot.append(item)
        if len(should) < 3:
            should, shouldnot = [], []
        if should:
            issues.append("final R/N parsed from per-item headings")
    if not should and final_start is not None:
        # numbered list without ids: '1. **name**（C1#1 + C2#1）：detail' under 应具备 / 不应具备 headings
        mode, sh, sn = None, [], []
        for ln in lines[final_start:final_end]:
            hm = HEADING_RE.match(ln)
            if hm:
                t_ = hm.group(2)
                mode = "N" if "不应" in t_ else ("R" if "应具备" in t_ else mode)
                continue
            m = re.match(r"^\s*(\d+)\.\s+\*\*(.+?)\*\*\s*(?:[（(]([^）)]*)[）)])?\s*[:：]?\s*(.*)$", ln)
            if m and mode:
                item = {"id": f"{mode}{int(m.group(1)):02d}", "name": m.group(2).strip(),
                        "source": (m.group(3) or "").strip(), "detail": m.group(4).strip()}
                if mode == "R":
                    sh.append(item)
                else:
                    item["check"] = ""
                    sn.append(item)
        if len(sh) >= 3:
            should, shouldnot = sh, sn
            issues.append("final set is a numbered list without R/N ids; ids assigned from list numbering")
    if not should and final_start is not None:
        # id-less '末轮复核' table: '| 评分点（来自第几轮） | … |' or '| # | 评分点 | 结果 |'
        for t in tables:
            if not (final_start <= t["start"] < final_end):
                continue
            h = [strip_md(x) for x in t["header"]]
            if h and h[0].startswith("评分点"):
                for cells in t["rows"]:
                    if not cells or not cells[0].strip():
                        continue
                    sm = re.search(r"[（(]([^（）()]*c\d+[^（）()]*)[）)]\s*$", cells[0], re.I)
                    should.append({"id": f"R{len(should) + 1:02d}", "name": cells[0].strip(),
                                   "source": sm.group(1) if sm else ""})
            elif h and ID_HDR.match(h[0]) and len(h) > 1 and "评分点" in h[1]:
                for cells in t["rows"]:
                    if cells and re.match(r"^\d+$", strip_md(cells[0])):
                        should.append({"id": f"R{int(strip_md(cells[0])):02d}", "name": cells[1], "source": "末轮复核"})
            if should:
                issues.append("final set is an id-less 末轮复核 table; R ids assigned sequentially")
                break

    def dedup_ids(items):
        seen, out = set(), []
        for it in items:
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            out.append(it)
        return out

    should, shouldnot = dedup_ids(should), dedup_ids(shouldnot)

    # scoring rule
    rule = ""
    if final_start is not None:
        fblock = lines[final_start:final_end]
        for ln in fblock:
            s = ln.strip()
            if re.search(r"(最终得分|统一得分|最终统一得分|末轮全集得分|总分)\s*[=＝:：]", s) or re.search(r"得分\s*=\s*", s):
                if not s.startswith("|"):
                    rule = re.sub(r"^[-*>\s]+", "", s)
                    break
                cell = [c for c in split_row(s) if re.search(r"得分\s*[=＝]", c)]
                if cell:  # rule written into a table row ('| | 最终得分 = … | | |')
                    rule = cell[0]
                    break
        if not rule:
            for ln in fblock:
                s = ln.strip()
                if re.search(r"/\s*\d+|达成数|计分", s) and ("得分" in s or "计分" in s) and not s.startswith("|"):
                    rule = re.sub(r"^[-*>\s]+", "", s)
                    break

    # scoring notes
    notes = ""
    m = None
    for k, ln in enumerate(lines):
        if re.search(r"评分备注|取证口径", ln) and (ln.lstrip().startswith("**") or ln.lstrip().startswith("#")):
            m = k
            break
    if m is not None:
        buf, started = [lines[m].strip()], False
        for ln in lines[m + 1:]:
            if HEADING_RE.match(ln):
                break
            if not ln.strip():
                if started:
                    break
                continue
            started = True
            buf.append(ln.rstrip())
        notes = "\n".join(buf)
        if len(notes) > 4000:
            notes = notes[:4000] + " …[truncated]"

    return {
        "title": title,
        "rounds": rounds,
        "final": {"should_have": should, "should_not_have": shouldnot, "scoring_rule": rule},
        "scoring_notes": notes,
        "issues": issues,
        "_final_found": final_start is not None,
        "_names": doc_round_names(lines, tables),
        "_arc": arc,
    }


# --------------------------------------------------------------------------
# task enumeration
# --------------------------------------------------------------------------

RUN_DIR = re.compile(r"(gpt|kimi|qwen|opus|codex|claude|fable|glm|mimo|zcode|qoder|cursor|results|runs|validation|题目测试|标准答案|^\.)", re.I)


def prompt_files(task_dir: Path):
    """Per-round model prompts: prompts/c<k>_model_input.md and the many user-set
    variants (c01_…, round-01.md, round_01_ai_prompt_en.md, c1_falling_bridge.md,
    cp1.md, devil_c01.txt, round0.md …) in any '*prompt*' dir (or agent-input/),
    preferring top-level dirs over ones inside model-run folders."""
    cands = []
    for d in [task_dir] + [p for p in task_dir.rglob("*") if p.is_dir() and len(p.relative_to(task_dir).parts) <= 3]:
        rel = d.relative_to(task_dir).parts if d != task_dir else ()
        if not rel or not re.search(r"prompt|agent-input", rel[-1], re.I):
            continue
        in_run = any(RUN_DIR.search(x) for x in rel[:-1])
        found = {}
        for p in sorted(d.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".md", ".txt"):
                continue
            m = re.match(r"^(?:[a-z]+_)?(?:c|cp|round[-_ ]?|r)0*(\d+)(?![\d])", p.name, re.I)
            if m:
                found.setdefault(str(int(m.group(1))), str(p))
        if found:
            zh = bool(re.search(r"zh|中文", rel[-1], re.I))
            cands.append((in_run, zh, len(rel), str(d), found))
    if not cands:
        return {}
    cands.sort()
    return dict(sorted(cands[0][4].items(), key=lambda kv: int(kv[0])))


def find_doc(task_dir: Path):
    """供题文档.md, else the best '*供题文档*.md' (prefer 中文/合并版)."""
    p = task_dir / "供题文档.md"
    if p.exists():
        return p
    cands = sorted(task_dir.glob("*供题文档*.md"))
    if not cands:
        return p
    cands.sort(key=lambda x: (0 if "中文" in x.name else 1 if "合并" in x.name else 2, x.name))
    return cands[0]


def fallback_docs(task_dir: Path):
    out = []
    for name in ["final_cumulative_evaluation_bilingual.md", "final_cumulative_evaluation.md"]:
        p = task_dir / name
        if p.exists():
            out.append(p)
    out += sorted(task_dir.glob("c*_evaluation*.md"))
    out += sorted(task_dir.glob("cp*/evaluation.md")) + sorted(task_dir.glob("*/cp*/evaluation.md"))
    out += sorted(task_dir.glob("*_scores/c*.md"))
    return out


def list_tasks(which):
    tasks = []
    if which in (None, "T"):
        for d in sorted(SET187.iterdir()):
            m = re.match(r"^\d+_(\d+)_", d.name)
            if d.is_dir() and m:
                tasks.append((f"T{int(m.group(1)):03d}", d, d / "供题文档.md", []))
    if which in (None, "U"):
        for d in sorted(USER_A.iterdir()):
            m = re.match(r"^(\d+)_", d.name)
            if not (d.is_dir() and m):
                continue
            n = int(m.group(1))
            if not (2 <= n <= 38) or "题_" in d.name.split("_")[0] or re.match(r"^\d+题_", d.name):
                continue
            if d.name.endswith("_最新供题文档"):
                continue
            notes = []
            doc = find_doc(d)
            newer = USER_A / (d.name + "_最新供题文档")
            if newer.is_dir() and find_doc(newer).exists():
                doc, d = find_doc(newer), newer
                notes.append(f"using newest doc folder {newer.name} (supersedes {d.name[:-len('_最新供题文档')]})")
            tasks.append((f"U{n:03d}", d, doc, notes))
        for n, name in USER_B_MAP.items():
            d = USER_B / name
            tasks.append((f"U{n:03d}", d, find_doc(d), []))
    return tasks


def build_task(key, task_dir: Path, doc: Path, notes):
    rec = {"key": key, "title": "", "spec_doc": str(doc), "task_dir": str(task_dir),
           "prompt_files": prompt_files(task_dir) if task_dir.exists() else {},
           "rounds": [], "final": {"should_have": [], "should_not_have": [], "scoring_rule": ""},
           "scoring_notes": "", "extraction_quality": "full", "issues": list(notes)}
    manual = MANUAL / f"{key}.json"
    if manual.exists():
        m = json.loads(manual.read_text(encoding="utf-8"))
        rec.update(m)
        rec["extraction_quality"] = "manual"
        if "prompt_files" not in m:  # an explicit {} in the manual file means "no usable prompt files"
            rec["prompt_files"] = prompt_files(task_dir)
        return rec
    if not doc.exists():
        rec["extraction_quality"] = "missing"
        rec["issues"].append("spec doc not found")
        return rec
    ex = extract_doc(doc)
    rec["title"] = ex["title"]
    rec["rounds"] = ex["rounds"]
    rec["final"] = ex["final"]
    rec["scoring_notes"] = ex["scoring_notes"]
    rec["issues"] += ex["issues"]

    # fallbacks for missing sections
    fbs = fallback_docs(task_dir)
    if not rec["final"]["should_have"] and fbs:
        for fb in fbs:
            fx = extract_doc(fb)
            if fx["final"]["should_have"]:
                rec["final"] = fx["final"]
                rec["issues"].append(f"final set taken from fallback {fb.name}")
                break
    by_round = {r["round"]: r for r in rec["rounds"]}

    def needs(rk):
        r = by_round.get(rk)
        return r is None or not r["points"] or all(not p["criterion"] for p in r["points"])

    def put(rk, pts, src, keep_names=True):
        r = by_round.get(rk)
        if r is None:
            r = {"round": rk, "title": "", "change_type": None, "points": [], "_src": None, "_removed": []}
            by_round[rk] = r
            rec["rounds"].append(r)
        old = r["points"]
        if keep_names and old and len(old) == len(pts):
            for o, p in zip(old, pts):
                if o["name"] and (not p["name"] or src.startswith("prompt")):
                    p["name"] = o["name"]
        r["points"], r["_src"] = pts, src

    # per-round evaluation files (c<k>_evaluation*.md): first criteria table
    for fb in fbs:
        m = re.match(r"^c(\d+)_evaluation", fb.name) or re.match(r"^cp(\d+)$", fb.parent.name) or \
            (re.match(r"^c(\d+)\.md$", fb.name) if fb.parent.name.endswith("_scores") else None)
        if not (m and needs(int(m.group(1)))):
            continue
        rk = int(m.group(1))
        flines = fb.read_text(encoding="utf-8", errors="replace").splitlines()
        for t in parse_tables(flines):
            cm = classify_point_table(t)
            if not cm or cm["crit"] is None or not any("评分点" in h for h in cm["header"]):
                continue
            pts = []
            for cells in t["rows"]:
                if cells and re.match(r"^\d+$", strip_md(cells[0])):
                    pts.append({"id": f"C{rk}#{int(strip_md(cells[0]))}", "name": cells[cm["name"]],
                                "criterion": cells[cm["crit"]], "visual": False})
            if pts:
                rel = str(fb.relative_to(task_dir))
                put(rk, pts, f"eval_file:{rel}", keep_names=False)
                rec["issues"].append(f"C{rk} points taken from {rel}")
                break

    # prompt 'Acceptance criteria' numbered lists (830_156+ docs defer to them)
    for k, pf in rec["prompt_files"].items():
        rk = int(k)
        if not needs(rk):
            continue
        acc = acceptance_from_prompt(Path(pf))
        if not acc:
            continue
        names = ex["_names"].get(rk, {})
        pts = [{"id": f"C{rk}#{n}", "name": names.get(n, ""), "criterion": t, "visual": False} for n, t in acc]
        put(rk, pts, "prompt_acceptance")
    prom = sorted(r["round"] for r in rec["rounds"] if r.get("_src") == "prompt_acceptance")
    if prom:
        rec["issues"].append("criterion text taken from prompt 'Acceptance criteria' (English; doc has no per-point "
                             "criteria table) for C" + ",C".join(map(str, prom)))
    rec["rounds"].sort(key=lambda r: r["round"])
    for r in rec["rounds"]:
        if not r.get("change_type") and r["round"] in ex["_arc"]:
            r["change_type"] = norm_change(ex["_arc"][r["round"]])

    # early auto-judge docs (snake_id bullets): no explicit R/N set -> derive
    removed = [x for r in rec["rounds"] for x in r.get("_removed", [])]
    if not rec["final"]["should_have"] and rec["rounds"] and all(r.get("_src") == "bullets" for r in rec["rounds"] if r["points"]):
        gone = {x["id"] for x in removed if x["kind"] == "当轮移除评分点"}
        for r in rec["rounds"]:
            for p in r["points"]:
                if p["name"] not in gone:
                    rec["final"]["should_have"].append({"id": f"R{len(rec['final']['should_have']) + 1:02d}",
                                                        "name": f"`{p['name']}`：{p['criterion']}", "source": p["id"]})
        for x in removed:
            rec["final"]["should_not_have"].append({"id": f"N{len(rec['final']['should_not_have']) + 1:02d}",
                                                    "name": f"`{x['id']}`", "source": x["kind"] + "：" + x["text"],
                                                    "check": ""})
        rec["issues"].append("doc has no explicit final R/N set; DERIVED should_have = all added points minus "
                             "'当轮移除评分点', should_not_have = removed + 反向断言 ids")

    # quality
    srcs = sorted({r.get("_src") or "none" for r in rec["rounds"]})
    rec["issues"].append("point sources: " + ",".join(srcs)) if srcs != ["table"] else None
    rounds_with_pts = [r for r in rec["rounds"] if r["points"]]
    n_prompts = len(rec["prompt_files"])
    partial = False
    if not rounds_with_pts:
        partial = True
        rec["issues"].append("no round points extracted")
    missing = [r["round"] for r in rec["rounds"] if not r["points"]]
    if missing:
        partial = True
        rec["issues"].append("rounds without points: C" + ",C".join(map(str, missing)))
    if not rec["final"]["should_have"]:
        partial = True
        rec["issues"].append("no final should_have set")
    if n_prompts and rec["rounds"] and n_prompts != len(rec["rounds"]):
        partial = True
        rec["issues"].append(f"round count {len(rec['rounds'])} != prompt files {n_prompts}")
    if not n_prompts:
        rec["issues"].append("no per-round prompt files found")
    empty_crit = sum(1 for r in rec["rounds"] for p in r["points"] if not p["criterion"])
    if empty_crit:
        partial = True
        rec["issues"].append(f"{empty_crit} points with empty criterion (doc gives names only)")
    if any(r.get("_src") not in ("table", "index_table", "numbered") and not str(r.get("_src", "")).startswith("eval_file")
           for r in rec["rounds"]):
        partial = True
    if any(i.startswith("DERIVED") or "DERIVED" in i or "id-less" in i for i in rec["issues"]):
        partial = True
    rec["issues"] = [i for i in rec["issues"] if not i.startswith("rounds without points: ") or i in rec["issues"][-8:]]
    rec["extraction_quality"] = "partial" if partial else "full"
    return rec


def counts(rec):
    return {
        "key": rec["key"], "title": rec["title"], "quality": rec["extraction_quality"],
        "rounds": len(rec["rounds"]), "points": sum(len(r["points"]) for r in rec["rounds"]),
        "visual_points": sum(1 for r in rec["rounds"] for p in r["points"] if p.get("visual")),
        "prompt_files": len(rec.get("prompt_files") or {}),
        "R": len(rec["final"]["should_have"]), "N": len(rec["final"]["should_not_have"]),
        "points_per_round": [len(r["points"]) for r in rec["rounds"]],
        "issues": rec["issues"],
    }


def configure_paths(args):
    global SET187, USER_A, USER_B, OUT, MANUAL
    if args.set in (None, "T"):
        SET187 = require_directory(args.spec_187_root, "187-task spec root")
    if args.set in (None, "U"):
        USER_A = require_directory(args.user_a_root, "user task root A")
        USER_B = require_directory(args.user_b_root, "user task root B")
    OUT = resolve_path(args.output_root) / "rubrics"
    MANUAL = OUT / "_manual"


def validate_187(recs):
    fails = []
    for r in recs:
        if not r["key"].startswith("T"):
            continue
        errs = []
        if not any(x["points"] for x in r["rounds"]):
            errs.append("no round with points")
        np_ = len(r.get("prompt_files") or {})
        if np_ and np_ != len(r["rounds"]):
            errs.append(f"rounds {len(r['rounds'])} != prompts {np_}")
        if not r["final"]["should_have"]:
            errs.append("no should_have")
        if errs:
            fails.append((r["key"], errs))
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--set", default=None, choices=["T", "U"])
    ap.add_argument("--spot", type=int, default=5)
    ap.add_argument("--spec-187-root", default=os.environ.get("SOTA_EVAL_SPEC_187_ROOT"))
    ap.add_argument("--user-a-root", default=os.environ.get("SOTA_EVAL_USER_A_ROOT"))
    ap.add_argument("--user-b-root", default=os.environ.get("SOTA_EVAL_USER_B_ROOT"))
    ap.add_argument("--output-root", default=os.fspath(OUTPUT_ROOT))
    args = ap.parse_args()
    configure_paths(args)
    OUT.mkdir(parents=True, exist_ok=True)
    only = {k.strip() for k in args.only.split(",") if k.strip()}
    recs = []
    for key, d, doc, notes in list_tasks(args.set):
        if only and key not in only:
            continue
        rec = build_task(key, d, doc, notes)
        for rr in rec["rounds"]:
            for k in ("change_type_raw", "_src", "_removed"):
                rr.pop(k, None)
        (OUT / f"{key}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        recs.append(rec)

    summ = [counts(r) for r in recs]
    tot = {}
    for pref in ["T", "U"]:
        s = [c for c in summ if c["key"].startswith(pref)]
        tot[pref] = {
            "tasks": len(s), "rounds": sum(c["rounds"] for c in s), "points": sum(c["points"] for c in s),
            "visual_points": sum(c["visual_points"] for c in s),
            "R": sum(c["R"] for c in s), "N": sum(c["N"] for c in s),
            "quality": {q: sum(1 for c in s if c["quality"] == q) for q in ["full", "partial", "manual", "missing"]},
        }
    fails = validate_187(recs)
    if not only:
        (OUT / "_summary.json").write_text(json.dumps(
            {"totals": tot, "validation_failures_187": [{"key": k, "errors": e} for k, e in fails], "tasks": summ},
            ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(tot, ensure_ascii=False, indent=1))
    print(f"187-set validation failures: {len(fails)}")
    for k, e in fails:
        print("  ", k, "; ".join(e))
    for c in summ:
        if c["quality"] != "full" or c["issues"]:
            print(f"{c['key']:5} {c['quality']:8} r={c['rounds']} p={c['points']} pf={c['prompt_files']} "
                  f"R={c['R']} N={c['N']} {c['points_per_round']} | {'; '.join(c['issues'])[:200]}")


if __name__ == "__main__":
    main()
