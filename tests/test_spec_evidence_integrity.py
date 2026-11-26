"""题包转写自检：交付的父条款丢了原始证据里的字面值，要在花钱前报出来。"""
from app.services.spec_evidence_integrity import transcription_findings


def task(*, parent_text, evidence, parent_id="H08", round_=5):
    return {"rounds": [{"round": round_, "hidden_parents": [
        {"parent_id": parent_id, "parent_text": parent_text,
         "hidden_source": {"evidence": evidence}}]}]}


def test_lost_literal_is_reported():
    """T149 H08 的真实形状：标题要 Wind Speed，正文却只要 Wind，原始证据两个都有。"""
    findings = transcription_findings(task(
        parent_text='评分点：桥2 HUD 风速标签逐字为 Wind Speed\n判定标准：题面明确要求 HUD 显示 "Wind: 5 u/s²"。',
        evidence='评分点：桥2 HUD 风速标签逐字为 Wind Speed\n判定标准：题面明确要求 HUD 显示 "Wind Speed: 5 u/s²"。'))
    assert [(f["kind"], f["criterion_id"], f["literal"]) for f in findings] == [
        ("lost_literal", "H08", "Wind Speed: 5 u/s²")]


def test_verbatim_clause_without_a_literal_is_reported():
    """H10 的形状：要求逐字，却没写要比对什么，原子只能自己编一个。"""
    findings = transcription_findings(task(
        parent_text="评分点：末轮 HUD 两行逐字。", evidence="评分点：末轮 HUD 两行逐字，显示剩余时间与用时。"))
    assert [f["kind"] for f in findings] == ["verbatim_without_literal"]


def test_matching_transcription_is_silent():
    text = '评分点：标签\n判定标准：显示 "Grade: S"。'
    assert transcription_findings(task(parent_text=text, evidence=text)) == []


def test_metadata_after_the_requirement_is_not_compared():
    """证据里的 would_fail / a01 这类是元数据，不是条款正文，不能算丢词。"""
    findings = transcription_findings(task(
        parent_text='评分点：标签\n判定标准：显示 "Grade: S"。',
        evidence='评分点：标签\n判定标准：显示 "Grade: S"。；would_fail: ["a01"], 131, 2026-09'))
    assert findings == []


def test_parents_without_retained_evidence_are_skipped():
    assert transcription_findings({"rounds": [{"round": 1, "parents": [
        {"parent_id": "C1", "parent_text": "评分点：x"}]}]}) == []
