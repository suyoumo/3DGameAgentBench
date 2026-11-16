#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_configs.py — HardBench37 P2-C 跨workspace judge配置核验工具（只读、零API、零凭据）。

输入：N 个 workspace 根目录（--workspace 可重复，或 --root 自动发现），可选期望配置矩阵
（--expect，schema: config-verifier-expectations/v1）与已知合理差异表（--known）。

对每个 workspace 递归发现 `invocations/<uuid>/{process.json,api-response.json,request.json}`
与 `**/frozen-parent.json`、workspace 级 `frozen-batch.json`，执行六项核验：

  C1 model_echo       请求模型名(process.model) vs 回显模型名(process.actual_model，
                      缺省回退 api-response.json 的 model 字段)
  C2 endpoint         endpoint_sha256 在 (workspace, model) 组内一致性；与期望比对
                      （endpoint_sha256 == sha256(base_url.encode())，期望可给明文 base_url）
  C3 sent_parameters  参数实发集：request_parameters.fields 的 status==sent 集合（旧代
                      回退 request.json 顶层字段）；与不变量规则及期望 generation_parameters 比对
  C4 evaluator        frozen-parent.json 的 batch 评测器指纹（manifest/driver/judgment_runner/
                      judgment_migration/evaluator_code 五元组）组内一致、与 frozen-batch.json
                      一致、与期望 pins 比对
  C5 r1_r2            judgment 槽位（name 去掉 -rN 段）跨轮 r1/r2 的
                      (model, endpoint, transport, 实发参数) 同质性
  C6 spec_sha256      batch.specifications[T] vs 规格 JSON 文件字节 sha256 重算；与期望 pins 比对

输出（全部增量写盘到 --out 目录）：
  scan-progress.log        每个 workspace 完成即追加一行
  invocations-index.jsonl  每条 invocation 一行（边扫边写）
  report.json              全量机器可读报告（findings + 统计）
  report.md                人读偏差报告（info/warn 分级）

用法示例：
  python3 verify_configs.py --root <ROOT> --out reports-full
  python3 verify_configs.py --workspace wsA wsB --expect expect.json --known known.json \
      --out reports-pinned
"""

from __future__ import annotations

import argparse
import concurrent.futures
import fnmatch
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

SCHEMA = "config-verifier-report/v1"
TOOL_VERSION = "1.0.0"

SAMPLING_PARAM_KEYS = {
    "temperature", "top_p", "top_k", "seed", "stop", "stop_sequences",
    "frequency_penalty", "presence_penalty", "repetition_penalty",
    "logit_bias", "n", "logprobs", "top_logprobs",
}
# request.json 中不属于“生成参数”的信封字段
REQUEST_ENVELOPE_KEYS = {"model", "messages", "system", "tools", "tool_choice", "metadata"}

EVALUATOR_FIELDS = (
    "manifest_sha256", "driver_sha256", "judgment_runner_sha256",
    "judgment_migration_sha256", "evaluator_code_sha256",
)

ROUND_RE = re.compile(r"^(?P<slot>.*)-r(?P<round>\d+)(?P<tail>-a\d+.*)?$")

WS_TYPE_RULES = (
    ("diagnostic", ("diagnostic-*",)),
    ("smoke", ("*smoke*",)),
    ("preparation", ("preparation-*", "pending-*", "prepare-*")),
    ("formal", ("output-*", "reuse-*", "prebuilt-*")),
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_json(path: str):
    with open(path, "rb") as fh:
        return json.loads(fh.read().decode("utf-8"))


def lineage_of_model(model: str) -> str:
    m = (model or "").lower()
    if m.startswith("glm"):
        return "glm"
    if m.startswith("minimax"):
        return "minimax"
    if m.startswith("step"):
        return "step"
    if m.startswith(("opus", "claude")):
        return "opus"
    if m.startswith("deepseek"):
        return "deepseek"
    return "other"


def workspace_type(name: str) -> str:
    for typ, patterns in WS_TYPE_RULES:
        if any(fnmatch.fnmatch(name, p) for p in patterns):
            return typ
    return "other"


class Findings:
    def __init__(self):
        self.items = []

    def add(self, check, code, severity, workspace, subject, detail, extra=None):
        item = {
            "check": check,
            "code": code,
            "severity": severity,
            "workspace": workspace,
            "subject": subject,
            "detail": detail,
        }
        if extra:
            item.update(extra)
        self.items.append(item)
        return item


# ---------------------------------------------------------------- discovery


def contains_invocations(root: str) -> bool:
    """快速判断目录树下是否存在名为 invocations 的目录（提前退出）。"""
    for dirpath, dirnames, _ in os.walk(root):
        if "invocations" in dirnames:
            return True
        # 剪枝：跳过明显的无关目录
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git")]
    return False


def discover_workspaces(big_root: str, exclude: set) -> list:
    out = []
    try:
        entries = sorted(os.listdir(big_root))
    except OSError as exc:
        print(f"[discover] cannot list {big_root}: {exc}", file=sys.stderr)
        return out
    for name in entries:
        full = os.path.join(big_root, name)
        if not os.path.isdir(full):
            continue
        if name in exclude or name.startswith("."):
            continue
        if contains_invocations(full):
            out.append(full)
    return out


def iter_invocation_dirs(ws_root: str):
    """yield (invocation_dir, relative_task_hint)。invocation 目录 = 名为 invocations
    的目录的直接子目录（含 process.json 或 request.json 的那些）。"""
    for dirpath, dirnames, filenames in os.walk(ws_root):
        dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".git"))
        if os.path.basename(dirpath) != "invocations":
            continue
        parent_hint = os.path.basename(os.path.dirname(dirpath))
        for child in dirnames:
            inv = os.path.join(dirpath, child)
            if os.path.exists(os.path.join(inv, "process.json")) or \
               os.path.exists(os.path.join(inv, "request.json")):
                yield inv, parent_hint


def iter_frozen_parents(ws_root: str):
    for dirpath, dirnames, filenames in os.walk(ws_root):
        dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".git"))
        if "frozen-parent.json" in filenames:
            yield os.path.join(dirpath, "frozen-parent.json")


# ---------------------------------------------------------------- parsing


def extract_sent_parameters(process: dict, request_body):
    """返回 (sent_dict, source, degraded)。优先 request_parameters.fields，其次
    request_parameters.sent / request.json 顶层字段。"""
    rp = process.get("request_parameters") or {}
    fields = rp.get("fields")
    if isinstance(fields, dict) and fields:
        sent = {}
        for key, spec in fields.items():
            if isinstance(spec, dict) and spec.get("status") == "sent":
                out_key = spec.get("request_field") or key
                sent[out_key] = spec.get("value")
        return sent, "process.request_parameters.fields", False
    if isinstance(rp.get("sent"), dict) and rp["sent"]:
        return dict(rp["sent"]), "process.request_parameters.sent", False
    if isinstance(request_body, dict):
        sent = {k: v for k, v in request_body.items() if k not in REQUEST_ENVELOPE_KEYS}
        return sent, "request.json", False
    if rp:
        return {}, "request_parameters(empty)", True
    return {}, None, True


def extract_echo_model(process: dict, api_response):
    if isinstance(process.get("actual_model"), str) and process["actual_model"]:
        return process["actual_model"], "process.actual_model"
    if isinstance(api_response, dict) and isinstance(api_response.get("model"), str):
        return api_response["model"], "api-response.json:model"
    return None, None


def parse_invocation(inv_dir: str, ws_name: str, parent_hint: str):
    proc_path = os.path.join(inv_dir, "process.json")
    req_path = os.path.join(inv_dir, "request.json")
    api_path = os.path.join(inv_dir, "api-response.json")
    process, request_body, api_response = None, None, None
    parse_error = None
    try:
        if os.path.exists(proc_path):
            process = load_json(proc_path)
    except Exception as exc:  # noqa: BLE001
        parse_error = f"process.json: {exc}"
    try:
        if os.path.exists(req_path):
            request_body = load_json(req_path)
    except Exception as exc:  # noqa: BLE001
        if parse_error:
            parse_error += f"; request.json: {exc}"
        else:
            parse_error = f"request.json: {exc}"
    try:
        if os.path.exists(api_path):
            api_response = load_json(api_path)
    except Exception as exc:  # noqa: BLE001
        # api-response 可能被截断（失败调用），回显交给 actual_model
        api_response = None

    if process is None and request_body is None:
        return {
            "invocation_dir": inv_dir, "workspace": ws_name, "parent": parent_hint,
            "error": parse_error or "no process.json/request.json",
        }

    process = process or {}
    name = process.get("name") or ""
    model = process.get("model") or (request_body or {}).get("model")
    echo, echo_source = extract_echo_model(process, api_response)
    sent, sent_source, degraded = extract_sent_parameters(process, request_body)
    m = ROUND_RE.match(name)
    if m:
        slot, round_id = m.group("slot") + (m.group("tail") or ""), m.group("round")
    else:
        slot, round_id = name, None
    return {
        "invocation_dir": inv_dir,
        "workspace": ws_name,
        "parent": parent_hint,
        "invocation_id": process.get("invocation_id") or os.path.basename(inv_dir),
        "name": name,
        "role": name.split("-")[0] if name else "unknown",
        "slot": slot,
        "round": round_id,
        "status": process.get("status"),
        "model": model,
        "lineage": lineage_of_model(model or ""),
        "echo_model": echo,
        "echo_source": echo_source,
        "endpoint_sha256": process.get("endpoint_sha256"),
        "transport": process.get("transport"),
        "prompt_sha256": process.get("prompt_sha256"),
        "started_at": process.get("started_at"),
        "max_output_tokens": process.get("max_output_tokens"),
        "sent": sent,
        "sent_canonical": canonical_json(sent),
        "sent_source": sent_source,
        "degraded": degraded,
        "has_api_response": api_response is not None,
        "error": parse_error,
    }


def scan_workspace(ws_root: str, findings: Findings, index_fh, workers: int):
    ws_name = os.path.basename(ws_root.rstrip("/"))
    t0 = time.time()
    inv_dirs = list(iter_invocation_dirs(ws_root))
    records = []
    parse_errors = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(parse_invocation, inv, ws_name, hint)
                   for inv, hint in inv_dirs]
        for fut in concurrent.futures.as_completed(futures):
            rec = fut.result()
            if rec.get("error") and rec.get("model") is None:
                parse_errors += 1
                findings.add("input", "PARSE_ERROR", "warn", ws_name,
                             rec["invocation_dir"], rec["error"])
            records.append(rec)
    records.sort(key=lambda r: r["invocation_dir"])
    for rec in records:
        index_fh.write(json.dumps(
            {k: rec.get(k) for k in (
                "workspace", "parent", "invocation_id", "name", "role", "slot",
                "round", "status", "model", "lineage", "echo_model", "endpoint_sha256",
                "transport", "prompt_sha256", "sent_source", "degraded", "error")},
            ensure_ascii=False) + "\n")
    index_fh.flush()

    frozen = []
    for fp_path in iter_frozen_parents(ws_root):
        try:
            d = load_json(fp_path)
            frozen.append({"path": fp_path, "data": d})
        except Exception as exc:  # noqa: BLE001
            findings.add("input", "FROZEN_PARENT_PARSE_ERROR", "warn", ws_name,
                         fp_path, str(exc))
    ws_batch_path = os.path.join(ws_root, "frozen-batch.json")
    ws_batch = None
    if os.path.exists(ws_batch_path):
        try:
            ws_batch = load_json(ws_batch_path)
        except Exception as exc:  # noqa: BLE001
            findings.add("input", "FROZEN_BATCH_PARSE_ERROR", "warn", ws_name,
                         ws_batch_path, str(exc))
    elapsed = time.time() - t0
    print(f"[scan] {ws_name}: invocations={len(records)} frozen_parents={len(frozen)} "
          f"parse_errors={parse_errors} elapsed={elapsed:.1f}s", flush=True)
    return {
        "workspace": ws_name,
        "workspace_root": ws_root,
        "workspace_type": workspace_type(ws_name),
        "records": records,
        "frozen_parents": frozen,
        "workspace_frozen_batch": ws_batch,
        "scan_seconds": round(elapsed, 2),
    }


# ---------------------------------------------------------------- checks


def check_model_echo(ws, findings):
    # C1 请求 vs 回显模型名
    checked = mismatched = echo_missing = 0
    for rec in ws.get("records_checked", ws["records"]):
        model, echo = rec.get("model"), rec.get("echo_model")
        if not model:
            continue
        checked += 1
        if echo is None:
            echo_missing += 1
            if rec.get("status") == "completed":
                # 回显缺失对 judgment/review/build 是可观测性缺陷(warn)；
                # acquire/offline 等非模型回显角色降为 info
                jrb = rec.get("role") in ("judgment", "review", "build")
                findings.add("model_echo", "ECHO_MISSING_COMPLETED",
                             "warn" if jrb else "info",
                             ws["workspace"], rec["invocation_dir"],
                             f"status=completed 但无回显模型名 (actual_model/api-response 均缺)",
                             extra={"requested": model, "role": rec.get("role")})
            else:
                findings.add("model_echo", "ECHO_MISSING_NONCOMPLETED", "info",
                             ws["workspace"], rec["invocation_dir"],
                             f"status={rec.get('status')} 无回显模型名（失败调用常见）",
                             extra={"requested": model, "role": rec.get("role")})
        elif echo != model:
            mismatched += 1
            findings.add("model_echo", "MODEL_MISMATCH", "warn", ws["workspace"],
                         rec["invocation_dir"],
                         f"请求 {model!r} vs 回显 {echo!r} ({rec.get('echo_source')})",
                         extra={"requested": model, "actual": echo,
                                "role": rec.get("role"), "status": rec.get("status")})
    return {"checked": checked, "mismatched": mismatched, "echo_missing": echo_missing}


def resolve_expect(expect, ws_name, lineage, ws_type=None):
    if not expect:
        return None
    ws_block = (expect.get("workspaces") or {}).get(ws_name)
    lineage_block = (expect.get("lineage_defaults") or {}).get(lineage)
    if ws_block is None and lineage_block is None:
        return None
    merged = {}
    for blk in (lineage_block, ws_block):
        if isinstance(blk, dict):
            for k, v in blk.items():
                merged[k] = v
    if merged.get("skip_pins"):
        return None
    return merged


def allowed_endpoints(exp):
    """期望端点集合（sha256 集合），由 endpoint_base_urls 明文与 endpoint_sha256 并集。"""
    if not exp:
        return None
    allowed = set()
    for url in exp.get("endpoint_base_urls") or []:
        allowed.add(sha256_text(url))
    for h in exp.get("endpoint_sha256") or []:
        allowed.add(h)
    return allowed or None


def check_endpoints(ws, findings, exp, exp_resolver=None):
    # C2 endpoint_sha256 一致性 + 期望比对
    groups = {}
    for rec in ws.get("records_checked", ws["records"]):
        model, ep = rec.get("model"), rec.get("endpoint_sha256")
        if not model or not ep:
            continue
        groups.setdefault((model, ep), {"count": 0, "transports": set(), "roles": set()})
        groups[(model, ep)]["count"] += 1
        groups[(model, ep)]["transports"].add(rec.get("transport"))
        groups[(model, ep)]["roles"].add(rec.get("role"))
    by_model = {}
    for (model, ep), info in groups.items():
        by_model.setdefault(model, {})[ep] = info
    split_warns = 0
    for model, eps in sorted(by_model.items()):
        if len(eps) > 1:
            same_transport = len({t for i in eps.values() for t in i["transports"]}) == 1
            severity = "info" if not same_transport else "warn"
            code = "ENDPOINT_SPLIT" if same_transport else "ENDPOINT_SPLIT_TRANSPORT"
            if same_transport:
                split_warns += 1
            findings.add("endpoint", code, severity, ws["workspace"],
                         f"model={model}",
                         "同模型多端点: " + "; ".join(
                             f"{ep[:12]}… x{info['count']} transport={sorted(t for t in info['transports'] if t)}"
                             for ep, info in sorted(eps.items())),
                         extra={"model": model, "endpoints": sorted(eps)})
    allowed_cache = {}

    def allowed_for(model):
        lin = lineage_of_model(model or "")
        if lin not in allowed_cache:
            exp_lineage = exp_resolver(lin) if exp_resolver else exp
            allowed_cache[lin] = allowed_endpoints(exp_lineage), set(
                (exp_lineage or {}).get("pin_roles") or ("judgment", "review"))
        return allowed_cache[lin]

    unexpected = 0
    for (model, ep), info in groups.items():
        allowed, pin_roles = allowed_for(model)
        if allowed is None:
            continue
        if not (pin_roles & info["roles"]):
            continue
        if ep not in allowed:
            unexpected += 1
            findings.add("endpoint", "ENDPOINT_UNEXPECTED", "warn", ws["workspace"],
                         f"model={model} endpoint={ep[:16]}…",
                         "端点不在期望集合内（endpoint_sha256==sha256(base_url)）",
                         extra={"model": model, "endpoint_sha256": ep})
    return {"models": len(by_model), "distinct_endpoints": len(groups),
            "split_groups": sum(1 for m, e in by_model.items() if len(e) > 1),
            "split_warns": split_warns, "unexpected_vs_expect": unexpected}


def check_sent_parameters(ws, findings, exp, exp_resolver=None):
    # C3 参数实发集（期望按每条 invocation 的血统解析，混合血统 workspace 不串判）
    sampling_sent = 0
    degraded = 0
    for rec in ws.get("records_checked", ws["records"]):
        if rec.get("role") != "judgment":
            continue
        exp = exp_resolver(rec["lineage"]) if exp_resolver else exp
        pin_roles = set((exp or {}).get("pin_roles") or ("judgment",))
        expected_params = (exp or {}).get("generation_parameters")
        sent, src = rec.get("sent") or {}, rec.get("sent_source")
        if rec.get("degraded"):
            degraded += 1
            findings.add("sent_parameters", "SENT_PARAMS_SOURCE_MISSING", "info",
                         ws["workspace"], rec["invocation_dir"],
                         f"无 request_parameters 且 request.json 不可用（source={src}）",
                         extra={"name": rec.get("name")})
        covered = set(expected_params) if expected_params is not None else set()
        bad = sorted(k for k, v in sent.items()
                     if k in SAMPLING_PARAM_KEYS and v not in (None,)
                     and k not in covered)
        if bad:
            sampling_sent += 1
            findings.add("sent_parameters", "SAMPLING_PARAM_SENT", "warn",
                         ws["workspace"], rec["invocation_dir"],
                         f"judgment 携带采样参数 {bad} (值: "
                         + canonical_json({k: sent[k] for k in bad}) + ")",
                         extra={"params": {k: sent[k] for k in bad},
                                "name": rec.get("name"), "model": rec.get("model")})
        if expected_params is not None:
            optional = set((exp or {}).get("optional_parameters") or ())
            for key, want in expected_params.items():
                if want is None:
                    if key in sent and sent[key] is not None:
                        findings.add("sent_parameters", "PARAM_MUST_BE_ABSENT", "warn",
                                     ws["workspace"], rec["invocation_dir"],
                                     f"期望不发 {key}，实发 {sent[key]!r}",
                                     extra={"key": key, "actual": sent[key],
                                            "name": rec.get("name")})
                    continue
                if key not in sent and key in optional:
                    continue  # 可缺省字段（跨代际结构性差异），缺省不告警
                if key not in sent:
                    findings.add("sent_parameters", "PARAM_MISSING", "warn",
                                 ws["workspace"], rec["invocation_dir"],
                                 f"期望 {key}={want!r}，实发集中缺失",
                                 extra={"key": key, "want": want, "name": rec.get("name")})
                elif not param_matches(want, sent[key]):
                    findings.add("sent_parameters", "PARAM_VALUE_MISMATCH", "warn",
                                 ws["workspace"], rec["invocation_dir"],
                                 f"期望 {key}={json.dumps(want, ensure_ascii=False)}，"
                                 f"实发 {json.dumps(sent[key], ensure_ascii=False)}",
                                 extra={"key": key, "want": want, "actual": sent[key],
                                        "name": rec.get("name")})
            extras = [k for k in sent if k not in expected_params]
            if extras:
                sev = "warn" if any(k in SAMPLING_PARAM_KEYS for k in extras) else "info"
                findings.add("sent_parameters",
                             "PARAM_EXTRA_SAMPLING" if sev == "warn" else "PARAM_EXTRA",
                             sev, ws["workspace"], rec["invocation_dir"],
                             f"实发集超出期望的额外字段 {sorted(extras)}",
                             extra={"extras": sorted(extras), "name": rec.get("name")})
    return {"judgment_calls": sum(1 for r in ws.get("records_checked", ws["records"]) if r.get("role") == "judgment"),
            "sampling_sent_calls": sampling_sent, "degraded_source_calls": degraded}


def evaluator_tuple(batch_block):
    if not isinstance(batch_block, dict):
        return None
    tup = {f: batch_block.get(f) for f in EVALUATOR_FIELDS}
    return tup if any(v for v in tup.values()) else None


def check_evaluator(ws, findings, exp):
    # C4 evaluator 指纹
    tuples = {}
    for fp in ws["frozen_parents"]:
        tup = evaluator_tuple((fp["data"] or {}).get("batch"))
        if tup:
            key = canonical_json(tup)
            tuples.setdefault(key, {"tuple": tup, "paths": []})["paths"].append(fp["path"])
    ws_batch = ws.get("workspace_frozen_batch")
    ws_batch_tuple = evaluator_tuple(ws_batch)
    if ws_batch_tuple:
        key = canonical_json(ws_batch_tuple)
        tuples.setdefault(key, {"tuple": ws_batch_tuple, "paths": []})["paths"].append(
            os.path.join(ws["workspace_root"], "frozen-batch.json"))
    has_judgment = any(r.get("role") == "judgment"
                        for r in ws.get("records_checked", ws["records"]))
    if not tuples:
        if has_judgment:
            findings.add("evaluator", "NO_FROZEN_PARENT", "info", ws["workspace"],
                         ws["workspace_root"],
                         "workspace 含 judgment 调用但未发现 frozen-parent.json/frozen-batch.json")
        return {"distinct_tuples": 0}
    if len(tuples) > 1:
        # 区分两类分裂：评测器代码三元组(evaluator_code/runner/migration)不同 = warn；
        # 仅 manifest/driver（批次身份）不同而代码三元组一致 = 多源批次混合，info。
        code_triples = {canonical_json({k: t["tuple"].get(k) for k in (
            "evaluator_code_sha256", "judgment_runner_sha256",
            "judgment_migration_sha256")}) for t in tuples.values()}
        if len(code_triples) > 1:
            findings.add("evaluator", "EVALUATOR_SPLIT", "warn", ws["workspace"],
                         ws["workspace_root"],
                         f"workspace 内 {len(tuples)} 个 batch 指纹且评测器代码三元组不同: "
                         + " | ".join(
                             f"evaluator_code={(info['tuple'].get('evaluator_code_sha256') or '')[:12]}… "
                             f"runner={(info['tuple'].get('judgment_runner_sha256') or '')[:12]}… "
                             f"manifest={(info['tuple'].get('manifest_sha256') or '')[:12]}… "
                             f"x{len(info['paths'])}" for info in tuples.values()),
                         extra={"tuples": [info["tuple"] for info in tuples.values()]})
        else:
            findings.add("evaluator", "EVALUATOR_BATCH_MIX", "info", ws["workspace"],
                         ws["workspace_root"],
                         f"workspace 混合 {len(tuples)} 个来源批次（manifest/driver 不同），"
                         "评测器代码三元组一致",
                         extra={"tuples": [info["tuple"] for info in tuples.values()]})
    if ws_batch_tuple is not None and len(tuples) > 1:
        # frozen-batch.json 必须是其中之一（由上面并列结构保证）；若 parent 间不一致已 warn
        pass
    pins = (exp or {}).get("evaluator") if exp else None
    pinned_fields_checked = 0
    if isinstance(pins, dict):
        main = next(iter(tuples.values()))["tuple"]
        for field, want in pins.items():
            if field not in EVALUATOR_FIELDS:
                continue
            got = main.get(field)
            pinned_fields_checked += 1
            if got != want:
                findings.add("evaluator", "EVALUATOR_PIN_MISMATCH", "warn",
                             ws["workspace"], ws["workspace_root"],
                             f"{field}: 期望 {str(want)[:16]}… 实测 {str(got)[:16]}…",
                             extra={"field": field, "want": want, "actual": got})
    # frozen-batch.json 与 parent 不一致检测：tuple 并入同一集合，>1 时上方已 warn
    return {"distinct_tuples": len(tuples),
            "evaluator_code_sha256": (next(iter(tuples.values()))["tuple"]
                                      .get("evaluator_code_sha256")
                                      if tuples else None),
            "pinned_fields_checked": pinned_fields_checked}


def check_r1_r2(ws, findings):
    # C5 r1/r2 同质性
    slots = {}
    for rec in ws.get("records_checked", ws["records"]):
        if rec.get("role") != "judgment" or not rec.get("round"):
            continue
        key = (rec.get("parent"), rec.get("slot"))
        slots.setdefault(key, []).append(rec)
    split = 0
    single = 0
    ok = 0
    for (parent, slot), recs in sorted(slots.items(), key=lambda kv: (kv[0] or "", kv[1] or "")):
        rounds = sorted({r.get("round") for r in recs})
        configs = {}
        for r in recs:
            cfg = (r.get("model"), r.get("endpoint_sha256"), r.get("transport"),
                   r.get("sent_canonical"))
            configs.setdefault(cfg, []).append(r.get("name"))
        if len(configs) > 1:
            split += 1
            findings.add("r1_r2", "R1R2_CONFIG_SPLIT", "warn", ws["workspace"],
                         f"parent={parent} slot={slot}",
                         f"轮次 {rounds} 配置不一致: "
                         + " || ".join(
                             f"model={c[0]} endpoint={str(c[1])[:12]}… transport={c[2]} "
                             f"sent={c[3][:80]}" for c in configs),
                         extra={"parent": parent, "slot": slot, "rounds": rounds,
                                "configs": [c[:3] for c in configs]})
        elif len(rounds) == 1:
            single += 1
            findings.add("r1_r2", "SINGLE_ROUND_SLOT", "info", ws["workspace"],
                         f"parent={parent} slot={slot}",
                         f"仅见单轮 {rounds[0]}（{len(recs)} 次调用）",
                         extra={"parent": parent, "slot": slot, "round": rounds[0],
                                "calls": len(recs)})
        else:
            ok += 1
    return {"slots": len(slots), "homogeneous_multi_round": ok,
            "split_slots": split, "single_round_slots": single}


def check_spec_sha256(ws, findings, exp, spec_dirs=()):
    # C6 spec_sha256 重算 + pins
    spec_paths = {}
    for fp in ws["frozen_parents"]:
        task = (fp["data"] or {}).get("task") or {}
        tid = task.get("id")
        if tid and task.get("specification"):
            spec_paths.setdefault(tid, task["specification"])
    checked = mismatched = unresolved = 0

    def resolve_spec_candidates(tid):
        """返回候选路径列表：优先 frozen-parent 记录的原始路径，其次 spec_dirs。"""
        cands = []
        path = spec_paths.get(tid)
        if path and os.path.exists(path):
            cands.append(path)
        for d in spec_dirs:
            cand = os.path.join(d, f"{tid}.json")
            if os.path.exists(cand) and cand not in cands:
                cands.append(cand)
        return cands

    for fp in ws["frozen_parents"]:
        data = fp["data"] or {}
        task_id = (data.get("task") or {}).get("id")
        specs = (data.get("batch") or {}).get("specifications") or {}
        for tid, want in sorted(specs.items()):
            cands = resolve_spec_candidates(tid)
            if not cands:
                unresolved += 1
                findings.add("spec_sha256", "SPEC_FILE_UNRESOLVED", "info",
                             ws["workspace"], fp["path"],
                             f"T={tid} 规格文件不可达 (候选目录={list(spec_dirs)})",
                             extra={"task": tid})
                continue
            hashes = {}
            read_error = None
            for cand in cands:
                try:
                    hashes[cand] = sha256_bytes(open(cand, "rb").read())
                except OSError as exc:
                    read_error = str(exc)
            if not hashes:
                unresolved += 1
                findings.add("spec_sha256", "SPEC_FILE_UNRESOLVED", "info",
                             ws["workspace"], fp["path"],
                             f"T={tid} 读取失败: {read_error}", extra={"task": tid})
                continue
            checked += 1
            if want not in hashes.values():
                mismatched += 1
                findings.add("spec_sha256", "SPEC_FILE_MISMATCH", "warn",
                             ws["workspace"], fp["path"],
                             f"T={tid} batch.specifications={str(want)[:16]}… 与所有候选"
                             f"文件重算不一致: "
                             + "; ".join(f"{os.path.basename(os.path.dirname(c))}/"
                                         f"{os.path.basename(c)}={h[:12]}…"
                                         for c, h in hashes.items()),
                             extra={"task": tid, "want": want,
                                    "actual": sorted(set(hashes.values()))})
        top = data.get("specification_sha256")
        if task_id and top:
            pins = (exp or {}).get("spec_sha256_pins") if exp else None
            want = (pins or {}).get(task_id) if isinstance(pins, dict) else None
            if want and top != want:
                findings.add("spec_sha256", "SPEC_PIN_MISMATCH", "warn",
                             ws["workspace"], fp["path"],
                             f"T={task_id} frozen 顶层 specification_sha256 "
                             f"{top[:16]}… != pin {str(want)[:16]}…",
                             extra={"task": task_id, "want": want, "actual": top})
    return {"entries_checked": checked, "mismatched": mismatched,
            "unresolved": unresolved}


# ---------------------------------------------------------------- known diffs


def load_known(path):
    if not path:
        return []
    data = load_json(path)
    if isinstance(data, list):
        return data
    return data.get("known_differences") or []


def param_matches(want, actual):
    """期望值匹配：dict 递归比较；list=允许值集合；标量=相等。"""
    if isinstance(want, dict):
        if not isinstance(actual, dict):
            return False
        return all(k in actual and param_matches(v, actual[k])
                   for k, v in want.items())
    if isinstance(want, list):
        return actual in want
    return actual == want


def known_match(entry, finding, model, role):
    for key, fkey in (("code", "code"), ("check", "check")):
        if entry.get(key) and not fnmatch.fnmatch(finding[fkey], entry[key]):
            return False
    if entry.get("severity") and entry["severity"] != finding["severity"]:
        return False
    ws_pat = entry.get("workspace")
    if ws_pat and not fnmatch.fnmatch(finding["workspace"], ws_pat):
        return False
    if entry.get("model") and model != entry["model"]:
        return False
    if entry.get("role") and role != entry["role"]:
        return False
    return True


def annotate_known(findings, records, known):
    if not known:
        return 0
    role_by_ws_subject = {}
    model_by_ws_subject = {}
    for rec in records:
        key = (rec.get("workspace"), rec.get("invocation_dir"))
        role_by_ws_subject[key] = rec.get("role")
        model_by_ws_subject[key] = rec.get("model")
    marked = 0
    for f in findings.items:
        model = model_by_ws_subject.get((f["workspace"], f["subject"]))
        role = role_by_ws_subject.get((f["workspace"], f["subject"]))
        for entry in known:
            if known_match(entry, f, model, role):
                f["known_reasonable"] = True
                f["known_reason"] = entry.get("reason", "")
                if entry.get("severity_override"):
                    f["severity_reported"] = entry["severity_override"]
                else:
                    f["severity_reported"] = f["severity"]
                marked += 1
                break
        else:
            f["severity_reported"] = f["severity"]
    return marked


# ---------------------------------------------------------------- reporting


def summarize(ws_results, findings, args, expect_path, known_path):
    records = [r for ws in ws_results
                for r in ws.get("records_checked", ws["records"])]
    records_all = sum(len(ws["records"]) for ws in ws_results)
    by_lineage, by_role, by_status, by_model = {}, {}, {}, {}
    endpoints = set()
    for rec in records:
        by_lineage[rec.get("lineage") or "unknown"] = \
            by_lineage.get(rec.get("lineage") or "unknown", 0) + 1
        by_role[rec.get("role") or "unknown"] = \
            by_role.get(rec.get("role") or "unknown", 0) + 1
        by_status[rec.get("status") or "unknown"] = \
            by_status.get(rec.get("status") or "unknown", 0) + 1
        if rec.get("model"):
            by_model[rec["model"]] = by_model.get(rec["model"], 0) + 1
        if rec.get("endpoint_sha256"):
            endpoints.add((rec["model"], rec["endpoint_sha256"]))
    warn_new = [f for f in findings.items
                if f.get("severity_reported", f["severity"]) == "warn"
                and not f.get("known_reasonable")]
    warn_known = [f for f in findings.items
                  if f.get("severity_reported", f["severity"]) == "warn"
                  and f.get("known_reasonable")]
    infos = [f for f in findings.items
             if f.get("severity_reported", f["severity"]) == "info"]
    echo_checked = sum(1 for r in records if r.get("model"))
    echo_match = sum(1 for r in records
                     if r.get("model") and r.get("echo_model") == r.get("model"))
    return {
        "workspaces": len(ws_results),
        "workspace_types": {t: sum(1 for w in ws_results if w["workspace_type"] == t)
                            for t in sorted({w["workspace_type"] for w in ws_results})},
        "invocations_scanned": records_all,
        "invocations": len(records),
        "by_lineage": by_lineage, "by_role": by_role, "by_status": by_status,
        "by_model": by_model,
        "distinct_model_endpoint_pairs": len(endpoints),
        "model_echo": {"checked": echo_checked, "matched": echo_match,
                       "mismatched": echo_checked - echo_match
                       - sum(1 for r in records
                             if r.get("model") and r.get("echo_model") is None)},
        "frozen_parents_total": sum(len(w["frozen_parents"]) for w in ws_results),
        "findings_total": len(findings.items),
        "warn_new": len(warn_new), "warn_known": len(warn_known),
        "info": len(infos),
        "by_check": {},
    }


def write_markdown(path, stats, findings, ws_results, args, expect_path, known_path):
    lines = []
    ap = lines.append
    ap("# 跨workspace judge配置核验报告")
    ap("")
    ap(f"- 生成时间(UTC): `{stats['generated_at']}`")
    ap(f"- 工具: verify_configs.py v{TOOL_VERSION} (schema {SCHEMA})")
    ap(f"- 模式: {'期望矩阵钉扎 + 一致性' if expect_path else '纯一致性(无期望矩阵)'}"
       f"{'，含已知差异标注' if known_path else ''}")
    ap(f"- workspaces: **{stats['workspaces']}**"
       f"（{', '.join(f'{k}:{v}' for k, v in stats['workspace_types'].items())}）")
    ap(f"- invocations: **{stats['invocations']}**"
       f" | 血统: {canonical_json(stats['by_lineage'])}")
    ap(f"- 模型×端点组合: {stats['distinct_model_endpoint_pairs']} | "
       f"模型数: {len(stats['by_model'])}")
    ap(f"- 模型回显核验: {stats['model_echo']['matched']}/"
       f"{stats['model_echo']['checked']} 一致, "
       f"不一致 {stats['model_echo']['mismatched']}")
    ap(f"- findings: **warn(新) {stats['warn_new']}** | warn(已知合理) "
       f"{stats['warn_known']} | info {stats['info']}")

    order = ["model_echo", "endpoint", "sent_parameters", "evaluator", "r1_r2",
             "spec_sha256", "input"]
    titles = {
        "model_echo": "C1 模型回显（请求 vs 回显模型名）",
        "endpoint": "C2 端点一致性（endpoint_sha256）",
        "sent_parameters": "C3 参数实发集",
        "evaluator": "C4 评测器指纹（frozen-parent batch 五元组）",
        "r1_r2": "C5 r1/r2 轮次同质性",
        "spec_sha256": "C6 规格文件 sha256 重算",
        "input": "输入完整性（解析错误等）",
    }
    for check in order:
        rows = [f for f in findings.items if f["check"] == check]
        if not rows:
            ap("")
            ap(f"## {titles[check]}")
            ap("")
            ap("- 无 findings。")
            continue
        rows.sort(key=lambda f: (f.get("severity_reported", f["severity"]) != "warn",
                                 f["code"], f["workspace"], f["subject"]))
        warn_rows = [f for f in rows
                     if f.get("severity_reported", f["severity"]) == "warn"]
        info_rows = [f for f in rows
                     if f.get("severity_reported", f["severity"]) == "info"]
        ap("")
        ap(f"## {titles[check]}")
        ap("")
        codes = {}
        for f in rows:
            key = (f["code"], "已知合理" if f.get("known_reasonable") else
                   ("info" if f.get("severity_reported", f["severity"]) == "info" else "新warn"))
            codes[key] = codes.get(key, 0) + 1
        ap("| code | 分类 | 数量 |")
        ap("|---|---|---|")
        for (code, cat), n in sorted(codes.items()):
            ap(f"| `{code}` | {cat} | {n} |")
        shown = 0
        for f in warn_rows:
            if shown >= args.max_detail:
                ap(f"- … 其余 warn {len(warn_rows) - shown} 条见 report.json")
                break
            ap(f"- **warn** `{f['code']}` [{f['workspace']}] {f['subject']} — {f['detail']}"
               + (f"（已知合理: {f['known_reason']}）" if f.get("known_reasonable") else ""))
            shown += 1
        if info_rows:
            shown_i = 0
            for f in info_rows:
                if shown_i >= max(3, args.max_detail // 2):
                    ap(f"- … 其余 info {len(info_rows) - shown_i} 条见 report.json")
                    break
                ap(f"- info `{f['code']}` [{f['workspace']}] {f['subject']} — {f['detail'][:120]}")
                shown_i += 1

    ap("")
    ap("## workspace 明细")
    ap("")
    ap("| workspace | 类型 | invocations | 血统(模型) | 端点数 | frozen-parents | warn | info |")
    ap("|---|---|---|---|---|---|---|---|")
    for ws in sorted(ws_results, key=lambda w: w["workspace"]):
        ws_findings = [f for f in findings.items if f["workspace"] == ws["workspace"]]
        warn_n = sum(1 for f in ws_findings
                     if f.get("severity_reported", f["severity"]) == "warn"
                     and not f.get("known_reasonable"))
        info_n = sum(1 for f in ws_findings
                     if f.get("severity_reported", f["severity"]) == "info")
        lineages = sorted({r.get("lineage") for r in ws["records"] if r.get("lineage")})
        eps = {r.get("endpoint_sha256") for r in ws["records"] if r.get("endpoint_sha256")}
        ap(f"| {ws['workspace']} | {ws['workspace_type']} | {len(ws['records'])} | "
           f"{'+'.join(lineages) or '-'} | {len(eps)} | {len(ws['frozen_parents'])} | "
           f"{warn_n} | {info_n} |")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------- main


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--workspace", action="append", default=[],
                   help="workspace 根目录（可重复）")
    p.add_argument("--root", help="大根目录：自动发现其下含 invocations 的子目录")
    p.add_argument("--expect", help="期望配置矩阵 JSON（config-verifier-expectations/v1）")
    p.add_argument("--known", help="已知合理差异表 JSON")
    p.add_argument("--out", required=True, help="输出目录（报告+索引，增量写盘）")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--max-detail", type=int, default=8, help="markdown 每类最多展示条数")
    p.add_argument("--exclude", action="append", default=[],
                   help="跳过的 workspace 名（fnmatch，可重复）")
    p.add_argument("--spec-dir", action="append", default=[],
                   help="规格 JSON 目录（按 <T>.json 查找，可重复；默认自动用 "
                        "--root 或 workspace 上级目录下的 specifications/ 与 "
                        "step-specifications/）")
    p.add_argument("--model-filter", action="append", default=[],
                   help="fnmatch 模式（可重复）：仅对匹配模型的 invocation 执行 "
                        "C1/C2/C3/C5 调用级核验（C4/C6 为 workspace 级不受影响）；"
                        "全部 invocation 仍写入索引")
    args = p.parse_args(argv)

    if not args.workspace and not args.root:
        p.error("需要 --workspace 或 --root")

    started = time.time()
    os.makedirs(args.out, exist_ok=True)
    out_abs = os.path.abspath(args.out)

    expect = load_json(args.expect) if args.expect else None
    known = load_known(args.known) if args.known else None

    ws_roots = []
    for w in args.workspace:
        if not os.path.isdir(w):
            print(f"[skip] --workspace 不存在: {w}", file=sys.stderr)
            continue
        ws_roots.append(w)
    if args.root:
        exclude = set(args.exclude) | {os.path.basename(out_abs)}
        ws_roots.extend(discover_workspaces(args.root, exclude))
    ws_roots = sorted({os.path.abspath(r) for r in ws_roots})
    if not ws_roots:
        print("没有可扫描的 workspace", file=sys.stderr)
        return 2

    spec_dirs = [os.path.abspath(d) for d in args.spec_dir]
    search_roots = [os.path.abspath(args.root)] if args.root else \
        sorted({os.path.dirname(r) for r in ws_roots})
    for sr in search_roots:
        for sub in ("specifications", "step-specifications"):
            cand = os.path.join(sr, sub)
            if os.path.isdir(cand) and cand not in spec_dirs:
                spec_dirs.append(cand)

    print(f"[plan] {len(ws_roots)} workspaces; expect="
          f"{os.path.basename(args.expect) if args.expect else 'none'}; "
          f"known={os.path.basename(args.known) if args.known else 'none'}", flush=True)

    findings = Findings()
    ws_results = []
    index_path = os.path.join(out_abs, "invocations-index.jsonl")
    progress_path = os.path.join(out_abs, "scan-progress.log")
    with open(index_path, "w", encoding="utf-8") as index_fh, \
            open(progress_path, "a", encoding="utf-8") as progress_fh:
        progress_fh.write(f"{utc_now_iso()} start workspaces={len(ws_roots)}\n")
        progress_fh.flush()
        for ws_root in ws_roots:
            ws = scan_workspace(ws_root, findings, index_fh, args.workers)
            if args.model_filter:
                ws["records_checked"] = [
                    r for r in ws["records"]
                    if r.get("model") and any(
                        fnmatch.fnmatch(r["model"], pat)
                        for pat in args.model_filter)]
            else:
                ws["records_checked"] = ws["records"]
            ws["records_filtered_out"] = len(ws["records"]) - len(ws["records_checked"])

            ws_name = ws["workspace"]
            exp_cache = {}

            def exp_resolver(lineage, _ws=ws_name, _cache=exp_cache):
                if lineage not in _cache:
                    _cache[lineage] = resolve_expect(expect, _ws, lineage)
                return _cache[lineage]

            exp = exp_resolver(dominant_lineage(ws))
            ws["expect_applied"] = bool(exp) or any(
                exp_resolver(l) for l in
                {r["lineage"] for r in ws["records_checked"] if r.get("lineage")})
            c1 = check_model_echo(ws, findings)
            c2 = check_endpoints(ws, findings, exp, exp_resolver)
            c3 = check_sent_parameters(ws, findings, exp, exp_resolver)
            c4 = check_evaluator(ws, findings, exp)
            c5 = check_r1_r2(ws, findings)
            c6 = check_spec_sha256(ws, findings, exp, spec_dirs)
            ws["check_stats"] = {"model_echo": c1, "endpoint": c2,
                                 "sent_parameters": c3, "evaluator": c4,
                                 "r1_r2": c5, "spec_sha256": c6}
            ws_results.append(ws)
            progress_fh.write(
                f"{utc_now_iso()} done {ws['workspace']} invocations={len(ws['records'])} "
                f"findings_so_far={len(findings.items)} "
                f"elapsed={time.time()-started:.1f}s\n")
            progress_fh.flush()
            # 增量落盘中间报告（中断可保留已完成部分）
            with open(os.path.join(out_abs, "report.partial.json"), "w",
                      encoding="utf-8") as pf:
                json.dump({"status": "in-progress",
                           "completed_workspaces": [w["workspace"] for w in ws_results],
                           "findings_so_far": len(findings.items)}, pf, ensure_ascii=False)

    marked = annotate_known(findings,
                            [r for w in ws_results for r in w["records"]], known)

    stats = summarize(ws_results, findings, args, args.expect, args.known)
    stats.update({
        "schema": SCHEMA, "tool_version": TOOL_VERSION,
        "generated_at": utc_now_iso(),
        "duration_seconds": round(time.time() - started, 1),
        "expect_matrix": os.path.abspath(args.expect) if args.expect else None,
        "known_differences": os.path.abspath(args.known) if args.known else None,
        "known_marked_findings": marked,
        "spec_dirs": spec_dirs,
        "mode": "pinned" if expect else "consistency-only",
    })
    by_check = {}
    for f in findings.items:
        key = f["check"]
        by_check.setdefault(key, {"warn": 0, "warn_known": 0, "info": 0})
        sev = f.get("severity_reported", f["severity"])
        if sev == "warn":
            by_check[key]["warn_known" if f.get("known_reasonable") else "warn"] += 1
        else:
            by_check[key]["info"] += 1
    stats["by_check"] = by_check

    report = {
        "stats": stats,
        "workspaces": [
            {"workspace": w["workspace"], "workspace_root": w["workspace_root"],
             "workspace_type": w["workspace_type"],
             "invocations": len(w["records"]),
             "frozen_parents": len(w["frozen_parents"]),
             "models": sorted({r["model"] for r in w["records"] if r.get("model")}),
             "endpoints": sorted({r["endpoint_sha256"] for r in w["records"]
                                  if r.get("endpoint_sha256")}),
             "expect_applied": w["expect_applied"],
             "scan_seconds": w["scan_seconds"],
             "check_stats": w["check_stats"]}
            for w in ws_results],
        "findings": findings.items,
    }
    with open(os.path.join(out_abs, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    write_markdown(os.path.join(out_abs, "report.md"), stats, findings, ws_results,
                   args, args.expect, args.known)
    if os.path.exists(os.path.join(out_abs, "report.partial.json")):
        os.remove(os.path.join(out_abs, "report.partial.json"))

    print(f"[done] invocations={stats['invocations']} warn_new={stats['warn_new']} "
          f"warn_known={stats['warn_known']} info={stats['info']} "
          f"duration={stats['duration_seconds']}s -> {out_abs}", flush=True)
    return 0 if stats["warn_new"] == 0 else 1


def dominant_lineage(ws):
    counts = {}
    for r in ws.get("records_checked", ws["records"]):
        if r.get("lineage"):
            counts[r["lineage"]] = counts.get(r["lineage"], 0) + 1
    return max(counts, key=counts.get) if counts else "unknown"


if __name__ == "__main__":
    sys.exit(main())
