#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""intake_check.py — 任务入场可行性门禁（HardBench37 优化 P3-2）

设计来源：HardBench37-评估系统质量审核证据与优化方案-20261116.md 第三部分 P3 第2条。
管线位置：intake门禁(P3-2) 在 builder合同(P3-1)/P0-B预筛/P0-A launcher 之前——最前端。

输入：
  --spec   specifications/TXXX.json   （rubric级，503父项视图，文本推断）
           step-specifications/TXXX.json （atom级，1618原子视图，精确证据类）
  --game   游戏源码目录（只读；默认扫描 index.html）
  --catalog 通道清单知识库（默认本目录 data/channel-catalog.json）

输出：逐 atom / 逐 rubric 可行性报告
  verdict ∈ ACQUIRABLE(可采) | NEEDS_REMEDIATION(需协议补救) | NOT_ACQUIRABLE(不可采)
  每条 finding 带证据行（index.html:行号:引文）与通道目录条目引用。

检查维度（对照通道目录 + 源码扫描）：
  ① event 类   → 游戏是否有可读原生事件导出（持久日志 / 每步清空 / 仅回调槽 / 无）
  ② image 类   → 渲染面存在性（Canvas/WebGL/THREE）
  ③ 逐帧类     → 可插装帧循环点（requestAnimationFrame / renderer.render）
  ④ 静态 source 类 → 直接可行
  ⑤ 音频类     → WebAudio 存在性（游戏侧）+ 冻结runtime采集面（历史上 audio-kind 判票 6/6 UNKNOWN）
  ⑥ state 类   → __arena_state 导出面是否覆盖合同要求的数据（如 WebGL 存活计数）

退出码：0=全部可采；1=存在需协议补救；2=存在不可采；3=加载/用法错误。
零 API、零凭据、零网络；对游戏源码目录只读。
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CATALOG = HERE / "data" / "channel-catalog.json"

ACQUIRABLE = "ACQUIRABLE"
NEEDS_REMEDIATION = "NEEDS_REMEDIATION"
NOT_ACQUIRABLE = "NOT_ACQUIRABLE"
VERDICT_ORDER = {ACQUIRABLE: 0, NEEDS_REMEDIATION: 1, NOT_ACQUIRABLE: 2}

SCHEMA = "intake-feasibility-report/v1"


# --------------------------------------------------------------------------
# 游戏源码扫描（只读）
# --------------------------------------------------------------------------

class GameScan:
    """对游戏入口 HTML 做只读通道扫描。所有结论都携带证据行。"""

    def __init__(self, game_dir: str, entry: str = "index.html"):
        self.game_dir = Path(game_dir)
        self.entry_path = self.game_dir / entry
        if not self.entry_path.is_file():
            raise FileNotFoundError(f"game entry not found: {self.entry_path}")
        raw = self.entry_path.read_text(encoding="utf-8", errors="replace")
        self.lines = raw.splitlines()
        self.sha256 = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()
        self.findings_notes = []

    # -- 基础工具 ---------------------------------------------------------
    def _match_lines(self, pattern: str):
        """返回 [(line_no, quote)]；quote 为去空白后的截断引文。"""
        rx = re.compile(pattern)
        out = []
        for i, line in enumerate(self.lines, start=1):
            if rx.search(line):
                quote = line.strip()
                if len(quote) > 200:
                    quote = quote[:197] + "..."
                out.append((i, quote))
        return out

    def _has(self, pattern: str) -> bool:
        return bool(self._match_lines(pattern))

    # ① 状态导出面 ---------------------------------------------------------
    def scan_state_export(self):
        """定位原生状态导出点并解析顶层导出键集合。

        支持的导出形态（本37题全部覆盖）：
        A1. window.__arena_state = Object.freeze({...}) / = {...}（T010/T151）
        A2. window.__gameSpecificHandle = { ... }（U032 __neonSprint / T009 __game 型）
        A3. window.render_game_to_text = function…JSON.stringify({...})（T009 文本快照型）
        B.  defineProperty getter 返回变量 V；V = deepFreeze({...})（T035）
        C.  defineProperty getter 返回 snap；snap = VB.snapshot(S)，
            快照函数 function snapshot(...) { return deepFreeze({...}) }（T021）
        """
        markers = self._match_lines(
            r"__arena_state|window\.render_game_to_text\s*=|window\.__[A-Za-z_$][\w$]*\s*=")
        exported_keys = []
        key_evidence = []
        for no, quote in markers:
            # A1: __arena_state 直接对象赋值
            if re.search(r"__arena_state\s*=\s*(?:Object\.freeze\(\s*)?(?:\w+\(\s*)?\{", quote):
                keys = self._parse_object_keys_from(no)
                if keys:
                    exported_keys += keys
                    key_evidence.append((no, quote.strip()[:160]))
                continue
            # A2: window.__handle = { ... }（游戏专属原生句柄）
            if re.search(r"window\.__[A-Za-z_$][\w$]*\s*=\s*\{", quote):
                keys = self._parse_object_keys_from(no)
                if keys:
                    exported_keys += keys
                    key_evidence.append((no, quote.strip()[:160]))
                continue
            # A3: render_game_to_text → JSON.stringify({...})
            if re.search(r"render_game_to_text", quote):
                for no2 in range(no, min(no + 150, len(self.lines) + 1)):
                    if re.search(r"JSON\.stringify\(\s*\{|return\s+JSON\.stringify", self.lines[no2 - 1]):
                        keys = self._parse_object_keys_from(no2, anchor=r"JSON\.stringify\(")
                        if keys:
                            exported_keys += keys
                            key_evidence.append((no2, self.lines[no2 - 1].strip()[:160]))
                        break
                continue
                continue
            # B/C: getter 返回变量
            m = re.search(r"get:\s*function\s*\(\s*\)\s*\{\s*return\s+([A-Za-z_$][\w$]*)", quote)
            if not m:
                continue
            varname = m.group(1)
            rx_assign = re.compile(rf"(?:^|[^.\w$]){re.escape(varname)}\s*=\s*")
            for no2 in range(no + 1, min(no + 400, len(self.lines) + 1)):
                line2 = self.lines[no2 - 1]
                if not rx_assign.search(line2):
                    continue
                if re.search(r"=\s*(?:Object\.freeze\(\s*)?(?:\w+\(\s*)?\{", line2):
                    keys = self._parse_object_keys_from(no2)
                    if keys:
                        exported_keys += keys
                        key_evidence.append((no2, line2.strip()[:160]))
                    break
                # C: var = X.snapshot(...) → 解析 snapshot 函数的 return 对象
                msnap = re.search(r"=\s*([A-Za-z_$][\w$]*)\.snapshot\(", line2)
                if msnap:
                    fn = msnap.group(1)
                    fn_def = self._match_lines(rf"function\s+snapshot\s*\(")
                    for no3, _q3 in fn_def:
                        ret_lines = self._match_lines_from(no3, r"return\s+(?:\w+\(\s*)?\{", span=120)
                        if ret_lines:
                            keys = self._parse_object_keys_from(ret_lines[0][0])
                            if keys:
                                exported_keys += keys
                                key_evidence.append((ret_lines[0][0], ret_lines[0][1][:160]))
                            break
                    break
        return {
            "present": bool(markers),
            "evidence": [{"file": "index.html", "line": no, "quote": q} for no, q in markers[:6]],
            "exported_keys": sorted(set(exported_keys)),
            "export_object_evidence": [{"file": "index.html", "line": no, "quote": q}
                                       for no, q in key_evidence[:4]],
        }

    def _match_lines_from(self, start_line: int, pattern: str, span: int = 120):
        rx = re.compile(pattern)
        out = []
        for i in range(start_line, min(start_line + span, len(self.lines) + 1)):
            if rx.search(self.lines[i - 1]):
                quote = self.lines[i - 1].strip()
                if len(quote) > 200:
                    quote = quote[:197] + "..."
                out.append((i, quote))
        return out

    def _parse_object_keys_from(self, line_no: int, max_span: int = 220, anchor: str = None):
        """从 line_no 行起解析第一个平衡花括号对象的顶层键。

        anchor: 可选正则——先定位锚点（如 JSON.stringify），再取其后第一个 '{'，
        避免同行前置函数体花括号（function () {）被误当对象起点。
        """
        text = "\n".join(self.lines[line_no - 1: line_no - 1 + max_span])
        if anchor:
            m = re.search(anchor, text)
            if not m:
                return []
            start = text.find("{", m.end() - 1)
        else:
            start = text.find("{")
        if start < 0:
            return []
        depth = 0
        end = -1
        in_str = None
        i = start
        while i < len(text):
            ch = text[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            elif ch in "\"'`":
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
            i += 1
        if end < 0:
            return []
        body = text[start + 1: end]
        # 顶层键：深度0处的  key: value  或 shorthand
        keys = []
        depth = 0
        in_str = None
        seg_start = 0
        pos = 0
        while pos < len(body):
            ch = body[pos]
            if in_str:
                if ch == "\\":
                    pos += 2
                    continue
                if ch == in_str:
                    in_str = None
            elif ch in "\"'`":
                in_str = ch
            elif ch in "{([":
                depth += 1
            elif ch in "})]":
                depth -= 1
            elif ch == "," and depth == 0:
                seg = body[seg_start:pos]
                m = re.match(r"\s*(?:\.\.\.\s*)?([A-Za-z_$][\w$]*)\s*(?::|$)", seg)
                if m:
                    keys.append(m.group(1))
                seg_start = pos + 1
            pos += 1
        seg = body[seg_start:]
        m = re.match(r"\s*(?:\.\.\.\s*)?([A-Za-z_$][\w$]*)\s*(?::|$)", seg)
        if m:
            keys.append(m.group(1))
        return keys

    def export_has_resource_counters(exported_keys) -> bool:
        rx = re.compile(r"buffer|texture|shader|program_|_program|gpu|vram|webglresource|alive|counter", re.I)
        return any(rx.search(k) for k in exported_keys)

    # ② 事件通道分类 -------------------------------------------------------
    def scan_event_channel(self, state_scan):
        """分类：persistent(持久日志) / transient(每步清空) / callback_only(仅回调槽) / none。

        优先级（保守，零漏报原则）：若存在"events数组 push 后即清空"的细粒度事件流，
        即使同时存在粗粒度持久导出（如 rally_history），仍按 transient 分类——
        原子级 touch 类 event 证据仍需补救（T021 trio 先例）。
        """
        events_push = self._match_lines(r"\.events\.push\(")
        persistent_push = self._match_lines(r"\b(log|history)\.push\(")
        export_keys = set(state_scan["exported_keys"])
        persistent_export = [
            (no, q) for no, q in self._match_lines(
                r"(log|events|history|native_history)\s*:\s*[A-Za-z_$][\w$]*\.(log|events|history)")
        ]
        cleared = self._match_lines(
            r"\.events\.length\s*=\s*0|\.events\.splice\(\s*0|while\s*\([^)]*\.events\.length\s*\)")
        callbacks = self._match_lines(
            r"function makeEvents|EVENTS\.on[A-Z]\w*\s*[:=]|on(Avalanche|Gate|Segment|Stumble|Crash|Finish|Caught|BallHit)\s*[:=]")

        exported_event_key = bool(export_keys & {"log", "events", "history", "native_history"})
        coarse_persistent_export = ({"file": "index.html", "line": persistent_export[0][0],
                                     "quote": persistent_export[0][1]} if persistent_export else None)

        if events_push and cleared:
            pattern = "transient_events_cleared_each_step"
        elif persistent_export or ((persistent_push or events_push) and exported_event_key):
            pattern = "persistent_native_event_log"
        elif callbacks and not (persistent_push or events_push):
            pattern = "callback_slots_only"
        elif persistent_push or events_push:
            # 有 push 但既未导出也未识别清空 → 未识别的持久模式，按补救处理
            pattern = "persistent_not_exported"
        else:
            pattern = "none"

        return {
            "pattern": pattern,
            "readable_native_channel": pattern == "persistent_native_event_log",
            "coarse_persistent_export_also_present": coarse_persistent_export,
            "evidence": {
                "persistent_push": [{"file": "index.html", "line": n, "quote": q} for n, q in (persistent_push or events_push)[:4]],
                "export_binding": [{"file": "index.html", "line": n, "quote": q} for n, q in persistent_export[:4]],
                "cleared_each_step": [{"file": "index.html", "line": n, "quote": q} for n, q in cleared[:4]],
                "callback_slots": [{"file": "index.html", "line": n, "quote": q} for n, q in callbacks[:4]],
            },
        }

    # ③ 渲染面 / ④ 帧循环 / ⑤ WebAudio -----------------------------------
    def scan_render_surface(self):
        ev = []
        for pat in ["<canvas", r"createElement\(['\"]canvas", r"getContext\(['\"]webgl",
                    r"getContext\(['\"]2d", "WebGLRenderer", r"new THREE\."]:
            ev += [{"file": "index.html", "line": n, "quote": q} for n, q in self._match_lines(pat)[:2]]
        return {"present": bool(ev), "evidence": ev[:6],
                "three_js": self._has(r"THREE\.|three\.min\.js")}

    def scan_frame_loop(self):
        raf = self._match_lines(r"requestAnimationFrame\(")
        render_calls = self._match_lines(r"\.render\(")
        fixed = self._match_lines(r"\bacc\b\s*[+\-]?=|1\s*/\s*120|fixed.{0,12}timestep|FIXED_STEP")
        return {
            "present": bool(raf or render_calls),
            "request_animation_frame": bool(raf),
            "evidence": ([{"file": "index.html", "line": n, "quote": q} for n, q in (raf or render_calls)[:3]]),
            "fixed_timestep_hints": bool(fixed),
        }

    def scan_webaudio(self):
        ev = []
        for pat in ["AudioContext", "webkitAudioContext", "createOscillator", "OscillatorNode", "createBufferSource"]:
            ev += [{"file": "index.html", "line": n, "quote": q} for n, q in self._match_lines(pat)[:2]]
        return {"present": bool(ev), "evidence": ev[:5]}

    # 汇总 ------------------------------------------------------------------
    def full_scan(self):
        state = self.scan_state_export()
        return {
            "game_dir": str(self.game_dir),
            "entry_sha256": self.sha256,
            "state_export": state,
            "event_channel": self.scan_event_channel(state),
            "render_surface": self.scan_render_surface(),
            "frame_loop": self.scan_frame_loop(),
            "webaudio": self.scan_webaudio(),
        }


# --------------------------------------------------------------------------
# 通道目录查询
# --------------------------------------------------------------------------

class ChannelCatalog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self.remediations = {r["id"]: r for r in self.data.get("remediations", [])}
        self.facts = {f["id"]: f for f in self.data.get("game_channel_facts", [])}
        sig = self.data.get("scan_signatures", {})
        self.counter_text_rx = [re.compile(p, re.I) for p in
                                sig.get("counter_requirement_text", {}).get("zh", []) + sig.get("counter_requirement_text", {}).get("en", [])]
        self.perframe_text_rx = [re.compile(p) for p in sig.get("perframe_requirement_text", [])]

    def remediation(self, rid: str):
        return self.remediations.get(rid)

    @staticmethod
    def verdict_for(remediation) -> str:
        if remediation is None:
            return NOT_ACQUIRABLE
        return remediation.get("intake_verdict", NEEDS_REMEDIATION)

    @staticmethod
    def fact_for_pattern(pattern: str):
        mapping = {
            "persistent_native_event_log": "read-native-event-log-first",
            "transient_events_cleared_each_step": "read-only-bounded-event-clone",
            "callback_slots_only": "read-only-event-mirror-insertion",
            "persistent_not_exported": "read-only-bounded-event-clone",
            "none": None,
        }
        return mapping.get(pattern)


# --------------------------------------------------------------------------
# atom / rubric 单元评估
# --------------------------------------------------------------------------

def atom_contract_text(atom: dict) -> str:
    c = atom.get("contract") or {}
    parts = [str(c.get("expected") or ""), str(c.get("input_or_trigger") or "")]
    parts += [str(x) for x in (c.get("conditions") or [])]
    parts += [str(x) for x in (c.get("cases") or [])]
    parts += [str(e.get("requirement") or "") for e in (c.get("evidence") or [])]
    obs = c.get("observation") or {}
    parts += [str(obs.get("start") or ""), str(obs.get("end") or ""), str(obs.get("sampling") or "")]
    for ref in atom.get("source_refs") or []:
        parts.append(str(ref.get("quote") or ""))
    return "\n".join(parts)


def rubric_text(rubric: dict) -> str:
    return str(rubric.get("text") or "") + "\n" + str(rubric.get("判定标准") or "")


def _dedupe_evidence(evidence):
    seen = set()
    out = []
    for ev in evidence or []:
        key = (ev.get("file"), ev.get("line"))
        if key in seen:
            continue
        seen.add(key)
        out.append(ev)
    return out


def evaluate_obligations(obligations, text_for_counter_and_perframe, scan: dict, catalog: ChannelCatalog):
    """对一组证据 kind 义务给出 (verdict, findings)。obligations: set[str]。"""
    findings = []
    verdict = ACQUIRABLE
    text = text_for_counter_and_perframe

    def block(v, finding):
        nonlocal verdict
        findings.append(finding)
        if VERDICT_ORDER[v] > VERDICT_ORDER[verdict]:
            verdict = v

    needs_perframe = any(rx.search(text) for rx in catalog.perframe_text_rx)
    needs_counters = any(rx.search(text) for rx in catalog.counter_text_rx)

    for kind in sorted(obligations):
        if kind in ("source", "code"):
            findings.append({"check": f"kind={kind}", "result": "ok",
                             "detail": "静态源码证据直接可行（冻结runtime static_source 路由）"})
        elif kind == "state":
            st = scan["state_export"]
            if not st["present"]:
                block(NOT_ACQUIRABLE, {"check": "kind=state", "result": "no_state_export",
                                       "detail": "游戏源码未见 __arena_state/snapshot 类状态导出点",
                                       "evidence": []})
            elif needs_counters and not GameScan.export_has_resource_counters(st["exported_keys"]):
                rem = catalog.remediation("webgl-counting-wrapper-collector")
                v = ChannelCatalog.verdict_for(rem)
                block(v, {
                    "check": "kind=state(资源计数缺口)", "result": "counter_not_exported",
                    "detail": ("合同要求浏览器级存活资源计数（缓冲/纹理/着色器程序），"
                               "游戏状态导出面（顶层键 %d 个）不含该数据——数据只能由宿主侧计数包装产生"
                               % len(st["exported_keys"])),
                    "evidence": _dedupe_evidence(st["evidence"])[:3],
                    "catalog_ref": "webgl-counting-wrapper-collector",
                    "remediation_status": rem["status"] if rem else None,
                })
            else:
                findings.append({"check": "kind=state", "result": "ok",
                                 "detail": "__arena_state 导出面存在（顶层键 %d 个）" % len(st["exported_keys"]),
                                 "evidence": st["evidence"][:2]})
        elif kind == "event":
            ec = scan["event_channel"]
            pattern = ec["pattern"]
            ev_by = {k: v for k, v in ec["evidence"].items()}
            if pattern == "persistent_native_event_log":
                findings.append({"check": "kind=event", "result": "ok",
                                 "detail": "存在可读持久原生事件导出（observe投影直接读，禁止另行插装）",
                                 "evidence": (ev_by.get("export_binding") or ev_by.get("persistent_push"))[:3],
                                 "catalog_ref": "read-native-event-log-first"})
            elif pattern in ("transient_events_cleared_each_step", "persistent_not_exported",
                             "callback_slots_only"):
                rid = ChannelCatalog.fact_for_pattern(pattern)
                rem = catalog.remediation(rid)
                v = ChannelCatalog.verdict_for(rem)
                coarse = scan["event_channel"].get("coarse_persistent_export_also_present")
                detail = {
                    "transient_events_cleared_each_step":
                        "无持久可读事件通道：S.events 每步清空（单步窗口可见）——需只读有界克隆适配器（灰区：送审前裁决）",
                    "persistent_not_exported":
                        "事件数组有 push 但未绑定到导出面——需只读克隆/投影补救",
                    "callback_slots_only":
                        "无持久原生事件导出通道：全部事件仅经回调槽发射（无 events/历史数组，__arena_state 不含事件记录）——需只读事件镜像插入并同步修正计划 forbidden 条款",
                }[pattern]
                if pattern == "transient_events_cleared_each_step" and coarse:
                    detail += "（另存在粗粒度持久导出 %s:%s——仅覆盖粗粒度事件，不覆盖原子级事件流）" % (
                        coarse["file"], coarse["line"])
                block(v, {"check": "kind=event", "result": pattern, "detail": detail,
                          "evidence": _dedupe_evidence((ev_by.get("callback_slots") or ev_by.get("cleared_each_step")
                                                        or ev_by.get("persistent_push")))[:3],
                          "catalog_ref": rid,
                          "remediation_status": rem["status"] if rem else None})
            else:  # none
                block(NEEDS_REMEDIATION, {
                    "check": "kind=event", "result": "no_recognized_event_channel",
                    "detail": "未识别到任何原生事件通道模式（无持久日志/清空模式/回调槽签名）——人工复核源码",
                    "evidence": []})
        elif kind == "image":
            rs = scan["render_surface"]
            if rs["present"]:
                findings.append({"check": "kind=image", "result": "ok",
                                 "detail": "渲染面存在（Canvas/WebGL%s）" % ("+THREE" if rs["three_js"] else ""),
                                 "evidence": _dedupe_evidence(rs["evidence"])[:2]})
            else:
                block(NOT_ACQUIRABLE, {"check": "kind=image", "result": "no_render_surface",
                                       "detail": "游戏源码未见任何 Canvas/WebGL 渲染面", "evidence": []})
        elif kind in ("hud", "console"):
            findings.append({"check": f"kind={kind}", "result": "ok",
                             "detail": "HUD/console 通道在冻结runtime能力面内（DOM/console 内生）"})
        elif kind == "audio":
            wa = scan["webaudio"]
            rem = catalog.remediation("audio-analyser-taps")
            v = ChannelCatalog.verdict_for(rem)
            block(v, {
                "check": "kind=audio", "result": "runtime_unsupported_kind",
                "detail": ("音频证据类不在冻结runtime采集面内（RUNTIME_KINDS 无 audio）；归档视频非可听证据；"
                           "史上 audio-kind 判票 6/6 全 UNKNOWN（T102/T111）。游戏侧WebAudio合成%s——"
                           "合成存在不改变证据不可采" % ("存在" if wa["present"] else "未见（连模态都不存在）")),
                "evidence": _dedupe_evidence(wa["evidence"])[:2],
                "catalog_ref": "audio-analyser-taps",
                "remediation_status": rem["status"] if rem else None})
        elif kind == "geometry":
            rem = catalog.remediation("static-geometry-recompute")
            v = ChannelCatalog.verdict_for(rem)
            block(v, {"check": "kind=geometry", "result": "runtime_unsupported_kind",
                      "detail": "geometry 证据类不在冻结runtime采集面内——需静态源码复算或经合取其余kind承载"
                                "（P0-B C3 先例；geometry-only 原子史上零票）",
                      "catalog_ref": "static-geometry-recompute",
                      "remediation_status": rem["status"] if rem else None})
        elif kind == "video":
            rem = catalog.remediation("conjunction-facet-substitution-video")
            v = ChannelCatalog.verdict_for(rem)
            block(v, {"check": "kind=video", "result": "runtime_unsupported_kind",
                      "detail": "video 证据类不在冻结runtime采集面内——唯一先例经合取其余kind承载"
                                "（T099/H14 PASS×2）；video-only 无先例",
                      "catalog_ref": "conjunction-facet-substitution-video",
                      "remediation_status": rem["status"] if rem else None})
        else:
            block(NOT_ACQUIRABLE, {"check": f"kind={kind}", "result": "unknown_kind",
                                   "detail": "证据类不在冻结协议已知清单内"})

    if needs_perframe:
        fl = scan["frame_loop"]
        if fl["present"]:
            findings.append({"check": "per-frame(逐帧要求)", "result": "ok_with_note",
                             "detail": "存在可插装帧循环点（rAF/render）；采证须走原生帧通道"
                                       "（frame_state_paths+sample_interval_ms=0，duo-v85 拒例：>0采样器漏帧）",
                             "evidence": _dedupe_evidence(fl["evidence"])[:2]})
        else:
            block(NOT_ACQUIRABLE, {"check": "per-frame(逐帧要求)", "result": "no_frame_loop",
                                   "detail": "合同要求逐帧证据但游戏无可插装帧循环点", "evidence": []})
    return verdict, findings


def evaluate_atom(atom: dict, scan: dict, catalog: ChannelCatalog):
    contract = atom.get("contract") or {}
    evidence = contract.get("evidence") or []
    if not evidence:
        return NEEDS_REMEDIATION, [{"check": "contract", "result": "no_evidence_entries",
                                    "detail": "原子合同无 evidence 条目（数据缺陷，入场即拒）"}]
    common = set()
    for e in evidence:
        k = e.get("kind")
        if not isinstance(k, str):
            return NEEDS_REMEDIATION, [{"check": "contract", "result": "bad_evidence_kind",
                                        "detail": "evidence 条目缺 kind 字段"}]
        common.add(k)
    branches = contract.get("evidence_any_of") or []
    text = atom_contract_text(atom)
    if branches:
        # 时序原子的联合授权形状检查（P6 修复，v8a 审核发现的语义分歧）：
        # 冻结基座 action_timing 以「全路线并集」授权 state+event，而判分侧
        # evidence_route 只能选一条完整路线——state/event 分属不同可选路线时
        # 任何单一路线都不完整，时序绑定必然半非法。此处入场即拦（作者需把
        # state+event 并入 evidence 共同清单或同一条路线），基座保持冻结。
        if atom.get("template", {}).get("temporal_mode") == "response_delay":
            grants = [
                {"state", "event"} <= (
                    common | {e.get("kind") for e in route if isinstance(e, dict)})
                for route in branches
            ]
            if not any(grants):
                return NEEDS_REMEDIATION, [
                    {"check": "evidence_any_of", "result": "timing_route_split",
                     "detail": ("时序(response_delay)原子的 state 与 event 证据分属不同"
                                "可选路线（或不同时存在于任一完整路线内），无任何单一"
                                "冻结路线同时授权两类证据；判分时 evidence_route 只能选"
                                "一条，时序绑定必然半非法。请把 state+event 并入 evidence "
                                "共同清单或同一条 evidence_any_of 路线。")}]
        branch_results = []
        for idx, route in enumerate(branches):
            kinds = common | {e.get("kind") for e in route if isinstance(e, dict)}
            v, f = evaluate_obligations(kinds, text, scan, catalog)
            branch_results.append((v, f, idx))
        best = min(branch_results, key=lambda t: VERDICT_ORDER[t[0]])
        verdict, findings, idx = best
        findings = findings + [{"check": "evidence_any_of", "result": "branch_selected",
                                "detail": f"可选分支 {len(branches)} 条，最优分支 #{idx}（verdict={verdict}）；"
                                          f"其余分支verdict={[b[0] for b in branch_results]}"}]
        return verdict, findings
    return evaluate_obligations(common, text, scan, catalog)


def evaluate_rubric_text(rubric: dict, scan: dict, catalog: ChannelCatalog):
    """rubric 级（specifications/*.json）文本推断：仅判确定性类别，其余默认可采待atom级复核。"""
    text = rubric_text(rubric)
    obligations = set()
    if any(rx.search(text) for rx in catalog.counter_text_rx):
        obligations.add("state")
        # 命中计数器措辞：把合同计数关键词注入检查文本，强制走计数缺口检查路径
        text = text + "\n存活缓冲 createBuffer deleteBuffer 着色器程序"
    audio_rx = re.compile(r"音频|音效|听觉|声音|WebAudio|audio|蹄声|喘息|欢呼|音量", re.I)
    if audio_rx.search(text):
        obligations.add("audio")
    event_rx = re.compile(r"事件导出|事件流|导出.{0,8}事件|事件记录|event log|native_history", re.I)
    if event_rx.search(text):
        obligations.add("event")
    if any(rx.search(text) for rx in catalog.perframe_text_rx):
        pass  # 逐帧在 evaluate_obligations 内经同一 text 检查
    if not obligations:
        obligations = {"state", "image"}
    v, findings = evaluate_obligations(obligations, text, scan, catalog)
    for f in findings:
        f["confidence"] = "text_inference"
    return v, findings


# --------------------------------------------------------------------------
# spec 加载与报告
# --------------------------------------------------------------------------

def load_spec(path: Path, mode: str = None):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if mode:
        return mode, data
    if "input" in data and "rubrics" in data.get("input", {}) and "detailed_rubrics" not in data:
        return "rubric", data
    if "detailed_rubrics" in data:
        return "step", data
    if "input" in data and "rubrics" in data.get("input", {}):
        return "rubric", data
    raise ValueError(f"unrecognized spec format: {path}")


def check_task(spec_path: Path, game_dir: Path, catalog: ChannelCatalog, entry: str = "index.html",
               mode: str = None):
    """mode: None=自动（含 detailed_rubrics 即 atom 级）；'rubric'=强制父项视图（input.rubrics）。

    specifications/*.json 同时含 input.rubrics 与 detailed_rubrics——按目录区分：
    step-specifications/ → atom 级；specifications/ → 503 父项视图。
    """
    if mode is None:
        mode = "rubric" if spec_path.parent.name == "specifications" else "step"
    kind, data = load_spec(spec_path, mode)
    scan = GameScan(str(game_dir), entry).full_scan()
    task_id = spec_path.stem
    units = []
    if kind == "step":
        for rubric in data["detailed_rubrics"].get("rubrics", []):
            cid = rubric.get("criterion_id")
            atoms = rubric.get("atoms") or []
            if not atoms:
                units.append({"unit_id": f"{task_id}.{cid}", "parent": f"{task_id}/{cid}",
                              "level": "parent_no_atoms", "verdict": NEEDS_REMEDIATION,
                              "findings": [{"check": "decomposition", "result": "no_atoms",
                                            "detail": "该父项在分解中无原子（覆盖缺口）"}]})
                continue
            for atom in atoms:
                v, findings = evaluate_atom(atom, scan, catalog)
                units.append({"unit_id": atom.get("id"), "parent": f"{task_id}/{cid}",
                              "level": "atom", "kinds": [e.get("kind") for e in atom.get("contract", {}).get("evidence", [])],
                              "verdict": v, "findings": findings})
    else:
        rubrics = data["input"].get("rubrics", [])
        # 若同名 step-spec 存在，优先用 atom 级分解做 rollup
        step_path = spec_path.parent.parent / "step-specifications" / spec_path.name
        atom_by_criterion = {}
        if step_path.is_file():
            try:
                _, sdata = load_spec(step_path)
                for rubric in sdata["detailed_rubrics"].get("rubrics", []):
                    atom_by_criterion[rubric.get("criterion_id")] = rubric.get("atoms") or []
            except Exception:
                atom_by_criterion = {}
        for rubric in rubrics:
            rid = rubric.get("id")
            parent = f"{task_id}/{rid}"
            atoms = atom_by_criterion.get(rid)
            if atoms:
                child_verdicts = []
                all_findings = []
                for atom in atoms:
                    v, findings = evaluate_atom(atom, scan, catalog)
                    child_verdicts.append(v)
                    all_findings += findings
                worst = max(child_verdicts, key=lambda v: VERDICT_ORDER[v])
                units.append({"unit_id": parent, "parent": parent, "level": "rubric(atom_rollup)",
                              "atoms": len(atoms),
                              "atom_verdicts": {v: child_verdicts.count(v) for v in set(child_verdicts)},
                              "verdict": worst, "findings": [f for f in all_findings
                                                             if f.get("result") != "ok"][:24]})
            else:
                v, findings = evaluate_rubric_text(rubric, scan, catalog)
                units.append({"unit_id": parent, "parent": parent, "level": "rubric(text_inference)",
                              "verdict": v, "findings": [f for f in findings if f.get("result") != "ok"][:24]})
    counts = {ACQUIRABLE: 0, NEEDS_REMEDIATION: 0, NOT_ACQUIRABLE: 0}
    for u in units:
        counts[u["verdict"]] += 1
    task_verdict = max((u["verdict"] for u in units), key=lambda v: VERDICT_ORDER[v], default=ACQUIRABLE)
    return {
        "schema": SCHEMA,
        "task_id": task_id,
        "spec": str(spec_path),
        "spec_kind": kind,
        "game": scan,
        "units": units,
        "summary": {"units": len(units), **counts, "task_verdict": task_verdict},
    }


# --------------------------------------------------------------------------
# 回溯：37 题全量（--all）
# --------------------------------------------------------------------------

def discover_game_sources(root: Path):
    """每题取一个 pinned source 目录（output-*/TXXX/*/source/index.html；同题 hash 已核一致）。"""
    by_task = {}
    for p in sorted(glob.glob(str(root / "output-*" / "[TU]*" / "*" / "source" / "index.html"))):
        parts = Path(p).parts
        task = parts[-4]
        if task not in by_task:
            by_task[task] = Path(p).parent
    return by_task


def run_backfill(root: Path, catalog: ChannelCatalog, out_dir: Path):
    root = Path(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    sources = discover_game_sources(root)
    specs = sorted(glob.glob(str(root / "specifications" / "*.json")))
    tasks = []
    missing = []
    for sp in specs:
        task_id = Path(sp).stem
        game_dir = sources.get(task_id)
        if not game_dir:
            missing.append(task_id)
            continue
        rep = check_task(Path(sp), game_dir, catalog, mode="rubric")
        rep["game_source_dir"] = str(game_dir)
        tasks.append(rep)
    all_report = {"schema": "intake-backfill/v1", "generated": "2026-11-16",
                  "root": str(root), "tasks": tasks, "missing_game_source": missing}
    (out_dir / "backfill-all.json").write_text(
        json.dumps(all_report, ensure_ascii=False, indent=1), encoding="utf-8")

    # 统计：503 父项（specifications input.rubrics 视图）+ atom 分布（经 atom_rollup/text_inference）
    parent_counts = {ACQUIRABLE: 0, NEEDS_REMEDIATION: 0, NOT_ACQUIRABLE: 0}
    atom_counts = {ACQUIRABLE: 0, NEEDS_REMEDIATION: 0, NOT_ACQUIRABLE: 0}
    blockers = {}
    for rep in tasks:
        for u in rep["units"]:
            parent_counts[u["verdict"]] += 1
            if u["level"] == "rubric(atom_rollup)":
                for v, n in u["atom_verdicts"].items():
                    atom_counts[v] += n
            elif u["level"] == "rubric(text_inference)":
                # 无分解的 rubric 记 1 个推断原子
                atom_counts[u["verdict"]] += 1
            for f in u["findings"]:
                if f.get("result") not in (None, "ok", "ok_with_note", "branch_selected"):
                    key = f.get("result") or "unknown"
                    blockers.setdefault(key, []).append(u["parent"])
    # atom 级精确视图（step-specifications）
    step_specs = sorted(glob.glob(str(root / "step-specifications" / "*.json")))
    step_atom_counts = {ACQUIRABLE: 0, NEEDS_REMEDIATION: 0, NOT_ACQUIRABLE: 0}
    step_units = 0
    truth_check = {}
    atom_verdict_map = {}
    kind_verdict = {}
    event_patterns = {}
    for rep in tasks:
        event_patterns[rep["task_id"]] = rep["game"]["event_channel"]["pattern"]
    for sp in step_specs:
        task_id = Path(sp).stem
        game_dir = sources.get(task_id)
        if not game_dir:
            continue
        rep = check_task(Path(sp), game_dir, catalog, mode="step")
        for u in rep["units"]:
            if u["level"] == "atom":
                step_units += 1
                step_atom_counts[u["verdict"]] += 1
                atom_verdict_map[u["unit_id"]] = u["verdict"]
                for k in u.get("kinds") or []:
                    kind_verdict.setdefault(k, {ACQUIRABLE: 0, NEEDS_REMEDIATION: 0, NOT_ACQUIRABLE: 0})
                    kind_verdict[k][u["verdict"]] += 1
        for u in rep["units"]:
            if u["parent"] in ("T035/H05", "T010/H02", "T100/C10#7"):
                truth_check.setdefault(u["parent"], []).append(
                    {"unit_id": u["unit_id"], "verdict": u["verdict"],
                     "blocked": [f.get("result") for f in u["findings"]
                                 if f.get("result") not in (None, "ok", "ok_with_note", "branch_selected")]})

    # 与历史判票的相关性：intake verdict vs 实际 slot 投票（零API只读）
    hist_votes = {}
    for p in glob.glob(str(root / "output-*" / "[TU]*" / "*" / "slots" / "*.json")):
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8"))
        except Exception:
            continue
        a, v = d.get("atom_id"), d.get("verdict")
        if a and v:
            hist_votes.setdefault(a, []).append(v)
    correlation = {ACQUIRABLE: {"PASS": 0, "FAIL": 0, "UNKNOWN": 0},
                   NEEDS_REMEDIATION: {"PASS": 0, "FAIL": 0, "UNKNOWN": 0},
                   NOT_ACQUIRABLE: {"PASS": 0, "FAIL": 0, "UNKNOWN": 0},
                   "no_votes": {ACQUIRABLE: 0, NEEDS_REMEDIATION: 0, NOT_ACQUIRABLE: 0}}
    for atom_id, verdict in atom_verdict_map.items():
        votes = hist_votes.get(atom_id)
        if not votes:
            correlation["no_votes"][verdict] += 1
            continue
        for v in votes:
            correlation[verdict][v] += 1
    summary = {
        "schema": "intake-backfill-summary/v1",
        "tasks": len(tasks),
        "view_503_parents": {
            "parents": sum(parent_counts.values()),
            "verdicts": parent_counts,
            "note": "specifications/*.json input.rubrics（最终checkpoint父项）；有atom分解者用最差原子rollup，否则文本推断",
        },
        "view_step_atoms": {
            "atoms": step_units,
            "verdicts": step_atom_counts,
            "note": "step-specifications/*.json detailed_rubrics 原子级精确视图",
        },
        "blockers_by_result": {k: {"parents": sorted(set(v)), "count": len(v)} for k, v in sorted(blockers.items())},
        "event_channel_patterns": event_patterns,
        "kind_verdict_breakdown": kind_verdict,
        "historical_vote_correlation": correlation,
        "known_truths_check": {
            "T035/H05_expect_NOT_ACQUIRABLE": truth_check.get("T035/H05"),
            "T010/H02_expect_event_channel_block": truth_check.get("T010/H02"),
            "T100_audio_expect_NOT_ACQUIRABLE": truth_check.get("T100/C10#7"),
        },
        "missing_game_source": missing,
    }
    (out_dir / "backfill-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return all_report, summary


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def print_report(rep):
    s = rep["summary"]
    print(f"== intake feasibility: {rep['task_id']} ({rep['spec_kind']} spec)")
    print(f"   game: {rep['game']['game_dir']}  sha256={rep['game']['entry_sha256'][:16]}…")
    print(f"   event channel pattern: {rep['game']['event_channel']['pattern']}")
    print(f"   units: {s['units']}  ACQUIRABLE={s[ACQUIRABLE]}  NEEDS_REMEDIATION={s[NEEDS_REMEDIATION]}"
          f"  NOT_ACQUIRABLE={s[NOT_ACQUIRABLE]}")
    for u in rep["units"]:
        mark = {ACQUIRABLE: "+", NEEDS_REMEDIATION: "~", NOT_ACQUIRABLE: "X"}[u["verdict"]]
        if u["verdict"] == ACQUIRABLE and u["level"] == "atom":
            continue
        print(f"   [{mark}] {u['unit_id']}  ({u['verdict']})")
        for f in u["findings"]:
            if f.get("result") in (None, "ok", "branch_selected"):
                continue
            print(f"        - {f.get('check')}: {f.get('result')} — {f.get('detail','')[:150]}")
            for ev in (f.get("evidence") or [])[:2]:
                print(f"          {ev.get('file')}:{ev.get('line')}: {ev.get('quote','')[:110]}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="P3-2 任务入场可行性门禁（零API零凭据，游戏源码只读）")
    ap.add_argument("--spec", help="specifications/TXXX.json 或 step-specifications/TXXX.json")
    ap.add_argument("--game", help="游戏源码目录（含 index.html）")
    ap.add_argument("--entry", default="index.html")
    ap.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    ap.add_argument("--json", help="单题报告输出路径")
    ap.add_argument("--all", action="store_true", help="回溯模式：37题全量（--root 下自动发现spec+source）")
    ap.add_argument("--root", default=None, help="回溯根目录（默认脚本上级目录）")
    ap.add_argument("--out-dir", default=None, help="回溯报告目录（默认 reports/）")
    args = ap.parse_args(argv)

    catalog = ChannelCatalog(Path(args.catalog))
    out_dir = Path(args.out_dir) if args.out_dir else HERE / "reports"

    if args.all:
        root = Path(args.root) if args.root else HERE.parent
        all_report, summary = run_backfill(root, catalog, out_dir)
        print(f"== backfill over {summary['tasks']} tasks (root={root})")
        v = summary["view_503_parents"]
        a = summary["view_step_atoms"]
        print(f"   503-parent view: {v['parents']} parents -> {v['verdicts']}")
        print(f"   atom view:       {a['atoms']} atoms  -> {a['verdicts']}")
        print("   known truths:")
        for k, val in summary["known_truths_check"].items():
            print(f"     {k}: {json.dumps(val, ensure_ascii=False)[:300]}")
        worst = NOT_ACQUIRABLE if summary["view_503_parents"]["verdicts"][NOT_ACQUIRABLE] else (
            NEEDS_REMEDIATION if summary["view_503_parents"]["verdicts"][NEEDS_REMEDIATION] else ACQUIRABLE)
        return {ACQUIRABLE: 0, NEEDS_REMEDIATION: 1, NOT_ACQUIRABLE: 2}[worst]

    if not args.spec or not args.game:
        ap.error("--spec 和 --game 必填（或用 --all）")
    try:
        rep = check_task(Path(args.spec), Path(args.game), catalog, args.entry)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 3
    print_report(rep)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    s = rep["summary"]
    return {ACQUIRABLE: 0, NEEDS_REMEDIATION: 1, NOT_ACQUIRABLE: 2}[
        max((u["verdict"] for u in rep["units"]), key=lambda v: VERDICT_ORDER[v], default=ACQUIRABLE)]


if __name__ == "__main__":
    sys.exit(main())
