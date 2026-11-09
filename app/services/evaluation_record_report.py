"""Static, advisory access to retained calls and independently reviewed findings."""
from __future__ import annotations

from collections import Counter
import hashlib
from html import escape
import json
from pathlib import Path
import re


LABELS = {
    "CONFIRMED_FALSE_PASS": "已确认误 PASS",
    "CONFIRMED_FALSE_FAIL": "已确认误 FAIL",
    "MISSED_RENDERED_COUNTEREXAMPLE_UNKNOWN": "UNKNOWN 漏掉已拍到的反例",
    "NON_DECISIVE_EXPLANATION_ERROR": "标签有依据，解释存在事实错误",
    "EVIDENCE_SUFFICIENCY_POLICY_AMBIGUITY": "采样充分性分歧",
}
FILE_STATUS = {
    "verified": "文件 SHA256 一致",
    "present": "文件存在；未单独核验哈希",
    "missing": "证据未找到",
    "outside_root": "路径越过证据根目录，链接已禁用",
    "invalid_hash": "哈希或哈希对象无效",
    "hash_mismatch": "文件 SHA256 不匹配",
    "unreadable": "文件不可读取",
}


def inspect_evidence(root, relative, *, sha256=None, hash_object=None):
    """Resolve only local files inside root, including after symlink resolution."""
    result = {"path": relative, "uri": None, "status": "outside_root"}
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        return result
    try:
        path = (Path(root).resolve() / relative).resolve()
        if not path.is_relative_to(Path(root).resolve()):
            return result
        if not path.is_file():
            return dict(result, status="missing")
        result.update(uri=path.as_uri(), status="present")
        if sha256 is not None or hash_object is not None:
            if (hash_object != "file_bytes" or not isinstance(sha256, str)
                    or re.fullmatch(r"[a-f0-9]{64}", sha256) is None):
                return dict(result, status="invalid_hash")
            with path.open("rb") as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
            result.update(actual_sha256=actual,
                          status="verified" if actual == sha256 else "hash_mismatch")
    except (OSError, RuntimeError, ValueError):
        result.update(uri=None, status="unreadable")
    return result


def review_index(manifest, evidence_root):
    """Check existing review links; never infer truth, alter a verdict or hide a row."""
    if (not isinstance(manifest, dict) or manifest.get("schema") != "visual-review-index/v1"
            or not isinstance(manifest.get("experiments"), list)):
        raise ValueError("reviews requires visual-review-index/v1 and experiments")
    experiments = []
    for experiment in manifest["experiments"]:
        if (not isinstance(experiment, dict) or not isinstance(experiment.get("entries"), list)
                or not isinstance(experiment.get("id"), str)):
            raise ValueError("each review experiment requires id and entries")
        entries = []
        for row in experiment["entries"]:
            if not isinstance(row, dict) or not isinstance(row.get("evidence"), list):
                raise ValueError("each review entry requires an evidence list")
            checks = []
            for evidence in row["evidence"]:
                if not isinstance(evidence, dict):
                    raise ValueError("review evidence must be an object")
                checks.append(dict(evidence, **{
                    "check": inspect_evidence(evidence_root, evidence.get("path"),
                                             sha256=evidence.get("sha256"),
                                             hash_object=evidence.get("hash_object")),
                }))
            entries.append(dict(row, evidence_checks=checks))
        experiments.append(dict(experiment, entries=entries,
                                classification_counts=dict(Counter(
                                    row.get("classification", "UNCLASSIFIED") for row in entries))))
    return {
        "schema": "evaluation-review-links/v1", "advisory_only": True,
        "evidence_root": str(Path(evidence_root).resolve()),
        "scope": manifest.get("scope"), "experiments": experiments,
        "file_status_counts": dict(Counter(
            evidence["check"]["status"] for experiment in experiments
            for row in experiment["entries"] for evidence in row["evidence_checks"])),
    }


def _text(value):
    if value is None:
        return "未知 / 未记录"
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, indent=2)
    return escape(str(value), quote=True)


def _link(check, label):
    text = _text(label)
    if check["uri"]:
        text = f'<a href="{escape(check["uri"], quote=True)}">{text}</a>'
    return f'{text} <small>（{FILE_STATUS[check["status"]]}）</small>'


def _host(value):
    return "结构接受；不代表语义正确" if value is True else "宿主拒收" if value is False else "未记录"


def _review_html(reviews):
    if reviews is None:
        return "<p>未提供独立复核索引；调用记录本身不能认证准确性。</p>"
    sections = [f'<p>{_text(reviews.get("scope"))}</p>']
    for experiment in reviews["experiments"]:
        rows = []
        for row in experiment["entries"]:
            evidence = []
            for item in row["evidence_checks"]:
                evidence.append("<li>" + _link(item["check"], item.get("role", item.get("path"))) +
                                f'<br><code>{_text(item.get("path"))}</code>'
                                f'<br><small>哈希对象：{_text(item.get("hash_object"))}；'
                                f'SHA256：{_text(item.get("sha256"))}</small></li>')
            identity = {key: row[key] for key in
                        ("id", "capture_id", "arm", "atom_id", "repeat", "attempt", "invocation_id")
                        if key in row}
            classification = LABELS.get(row.get("classification"), row.get("classification"))
            rows.append(
                f'<details class="finding"><summary>{_text(row.get("id"))} · '
                f'{_text(classification)} · 原判 {_text(row.get("original_verdict"))}</summary>'
                f'<pre>{_text(identity)}</pre><p>{_text(row.get("finding"))}</p>'
                f'<p><strong>计分影响：</strong>{_text(row.get("score_effect"))}</p>'
                f'<p><strong>处理：</strong>{_text(row.get("action"))}</p>'
                f'<ul>{"".join(evidence)}</ul></details>')
        counts = "；".join(f"{LABELS.get(k, k)} {v}" for k, v in experiment["classification_counts"].items())
        sections.append(f'<section><h3>{_text(experiment.get("title", experiment["id"]))}</h3>'
                        f'<p>{_text(experiment.get("scope"))}</p><p>{_text(counts)}</p>'
                        f'{"".join(rows)}</section>')
    return "".join(sections)


def render_evaluation_record(report, directory, *, reviews=None):
    """Escape all content and expose no active scripts or out-of-root file links."""
    calls = []
    for index, call in enumerate(report.get("calls", []), 1):
        links = "".join("<li>" + _link(inspect_evidence(directory, path), name) + "</li>"
                        for name, path in call.get("evidence", {}).items())
        calls.append(
            f'<tr><td>{index}<br><code>{_text(call.get("invocation_id") or call.get("call_key"))}</code>'
            f'<br>{_text(call.get("role"))}</td>'
            f'<td>{_text(call.get("requested_model"))}<br>实际：{_text(call.get("actual_model"))}'
            f'<br><small>实际模型来源：{_text(call.get("actual_model_source"))}</small></td>'
            f'<td>调用状态：{_text(call.get("status"))}<br>{_host(call.get("host_valid"))}'
            f'<br>记录核验：{_text(call.get("integrity"))}'
            + ('<br><small>仅本机记录哈希已核验；不等于 provider 身份回执</small>'
               if call.get("integrity") == "record_verified" else '') +
            f'</td><td><pre>{_text(call.get("usage"))}</pre>'
            f'<small>用量来源：{_text(call.get("usage_source"))}</small>'
            f'<br>用量问题：<pre>{_text(call.get("usage_issues", []))}</pre></td>'
            f'<td>{_text(call.get("duration_seconds"))} 秒<br>{_text(call.get("timing_source"))}'
            f'<br><small>耗时范围：{_text(call.get("duration_scope"))}</small></td>'
            '<td><details><summary>参数与文件</summary>'
            f'<p>配置记录 generation</p><pre>{_text(call.get("generation"))}</pre>'
            '<p>请求／配置参数 request_parameters（按 source 区分；未观察到的值为未知）</p>'
            f'<pre>{_text(call.get("request_parameters"))}</pre><ul>{links}</ul></details></td></tr>')
    model_rows = "".join(
        f'<tr><td>{_text(row.get("requested_model"))}</td><td>{_text(row.get("actual_model"))}</td>'
        f'<td>{_text(row.get("calls"))}</td><td><pre>{_text(row.get("tokens"))}</pre></td></tr>'
        for row in report.get("by_model", []))
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>评估记录与复核入口</title>
<style>
body{{font:16px/1.6 system-ui,sans-serif;color:#17243b;background:#f5f7fb;margin:0}}
main{{max-width:1440px;margin:auto;padding:28px}} h1,h2,h3{{line-height:1.3}}
section,.panel{{background:white;padding:18px;margin:18px 0;border:1px solid #dce3ee;border-radius:8px}}
a{{color:#1558b0}} table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{text-align:left;vertical-align:top;border-bottom:1px solid #dce3ee;padding:10px}}
pre,code{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}}
pre{{max-width:42em}} .scroll{{overflow-x:auto}} small{{color:#56657a}}
summary{{cursor:pointer}} .finding{{padding:12px;border-top:1px solid #dce3ee}}
.notice{{background:#fff4d8;padding:14px;border-left:4px solid #be7b12}}
</style></head><body><main>
<h1>评估记录与复核入口</h1>
<p>生成时间：{_text(report.get("generated_at"))}；来源：{_text(str(Path(directory).resolve()))}</p>
<p class="notice">此页仅帮助查阅，不修改评分或准出。请求完成、宿主结构接受和语义正确是三件事。
未知用量不是零；repair 不是新的独立样本。调用消耗只属于所选目录；复核清单按实验分别保留，
不并入该调用统计，也不能据此估计总体误判率。</p>
<nav><a href="#resources">调用消耗</a> · <a href="#reviews">已知问题与复核</a> ·
<a href="#calls">逐调用文件</a> · <a href="#issues">记录问题</a></nav>
<section id="resources"><h2>调用消耗</h2><pre>{_text(report.get("all_recorded"))}</pre>
<div class="scroll"><table><thead><tr><th>请求模型</th><th>实际模型</th><th>调用</th><th>Tokens</th>
</tr></thead><tbody>{model_rows}</tbody></table></div>
<p>调用耗时之和包含并发重叠；调用时间跨度不等于完整评估墙钟耗时。未知实际模型不由请求模型补齐。</p></section>
<section id="reviews"><h2>已知问题与复核</h2>{_review_html(reviews)}</section>
<section id="calls"><h2>逐调用文件（{len(calls)}次）</h2><p>本机文件链接只指向所选证据根目录内的文件。
可用浏览器查找调用 ID、模型或状态；展开查看参数与原件。</p><div class="scroll"><table>
<thead><tr><th>调用 / 角色</th><th>模型</th><th>状态</th><th>Tokens</th><th>耗时</th><th>参数 / 文件</th>
</tr></thead><tbody>{"".join(calls)}</tbody></table></div></section>
<section id="issues"><h2>记录问题</h2><pre>{_text(report.get("record_issues", []))}</pre>
<p>复核证据状态（按引用计数，不是样本数）：</p>
<pre>{_text(reviews.get("file_status_counts") if reviews else None)}</pre>
<p>缺失或哈希不符的证据仍保留在清单，不静默删除条目。</p></section>
</main></body></html>"""
