"""题包转写自检：交付的父条款与保留的原始挖掘证据是否还对得上。

题包把挖掘证据转写成 `parent_text` 时可能丢词或改字面值。T149 的 H08 就是这样：
标题写"逐字为 Wind Speed"，转写后的正文却要求显示 "Wind: 5 u/s²"，而同一份文件里
保留的原始证据 `hidden_source.evidence` 写的是 "Wind Speed: 5 u/s²"。分解模型只能照
转写后的正文拆原子，于是造出一条永远无法满足的条款。评估器改不了这种问题，但可以在
花钱跑之前把它指出来。

只做纯结构比对，不调用模型。
"""
from __future__ import annotations

import re

QUOTED = re.compile(r'[“"「『]([^”"」』]{1,60})[”"」』]')
REQUIREMENT = re.compile(r'判定标准[：:]|评分点[：:]')
METADATA = re.compile(r'would_fail|uncovered_defects|same_cohort|hidden_source|；【')


def _requirement(text) -> str:
    """条款正文：从"评分点/判定标准"起，到元数据前止。"""
    body = " ".join(str(text or "").split())
    match = REQUIREMENT.search(body)
    if match:
        body = body[match.start():]
    cut = METADATA.search(body)
    return body[:cut.start()] if cut else body


def _parents(task: dict):
    """每轮的父条款和隐藏父条款，它们都保留着原始挖掘证据。"""
    for round_ in task.get("rounds") or []:
        for parent in (round_.get("hidden_parents") or []) + (round_.get("parents") or []):
            evidence = (parent.get("hidden_source") or {}).get("evidence")
            if evidence:
                yield round_.get("round"), parent, evidence


def transcription_findings(task: dict) -> list[dict]:
    """父条款与原始证据不一致的地方，按严重度排好。

    verbatim_without_literal: 标题要求"逐字"，正文却没给出要比对的字面值。
    lost_literal: 原始证据要求逐字显示某个字符串，转写后的正文里它不见了。
    """
    findings = []
    for round_, parent, evidence in _parents(task):
        transcribed = _requirement(parent.get("parent_text"))
        original = _requirement(evidence)
        literals = set(QUOTED.findall(original))
        kept = set(QUOTED.findall(transcribed))
        for literal in sorted(literals - kept):
            findings.append({
                "criterion_id": parent.get("parent_id"), "round": round_,
                "kind": "lost_literal", "literal": literal,
                "detail": (f"原始证据要求逐字显示 {literal!r}，交付的父条款里没有它；"
                           "按父条款拆出的原子会检查另一段文字。")})
        if "逐字" in transcribed and not kept:
            findings.append({
                "criterion_id": parent.get("parent_id"), "round": round_,
                "kind": "verbatim_without_literal",
                "detail": "父条款要求逐字，却没给出要比对的字面值；原子只能自行编一个。"})
    return findings
