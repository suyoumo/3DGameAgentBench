#!/usr/bin/env python3
"""Data-validity audit of every task × model run.

Separates "the export / the run is broken" from "the model did badly", so that
scores are only compared on valid runs.

    audit_runs.py   → OUTPUT_DATA/sota_eval/run_audit.json, invalid_runs.json, run_audit.md

Status per task × model:
  INVALID  excluded from scoring: final round absent, final identical to the previous
           round (export lost the round's work), degenerate run (whole-batch outlier:
           rounds finished in a fraction of the model's normal time with tiny code),
           or local files the final page loads are missing from the export although
           they exist elsewhere in the same run.
  LOW_EFFORT  codex-family run whose logs show almost no reasoning (<300 streamed thought
           chunks per round vs. ~2000+ for normal runs of the same model): the reasoning
           effort was evidently configured low.  Shown, but excluded from SOTA/spread/means
           because it does not represent the model.
  SUSPECT  scored, but flagged for the reader: final code collapsed vs. earlier rounds,
           failed/retried attempts, mid-run rounds missing, mixed builds, CDN three.js,
           final page throws / freezes in the smoke run, model references files that
           never existed.
  OK
"""
import json
import re
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from runtime import OUTPUT_ROOT

OUT = OUTPUT_ROOT
SKIP_PARTS = {"vendor", "assets", "node_modules", "_shared", "dist", "rounds"}
REF_RE = re.compile(r"""(?:<script[^>]+src|<link[^>]+href)\s*=\s*["']([^"'#?]+)|(?:import\s[^'"]*?from\s*|import\s*\(\s*|import\s+)["']([^"'#?]+)""", re.I)


def code_size(entry: Path, root: Path) -> int:
    size = entry.stat().st_size
    for p in root.rglob("*.js"):
        rel = p.relative_to(root).parts
        if not SKIP_PARTS.intersection(rel) and not any(x.startswith(".") for x in rel):
            size += p.stat().st_size
    return size


def local_refs(entry: Path):
    try:
        text = entry.read_text(errors="ignore")
    except OSError:
        return []
    refs = set()
    for m in REF_RE.finditer(text):
        ref = m.group(1) or m.group(2)
        if not ref or re.match(r"^(https?:|data:|blob:|//)", ref) or not re.search(r"\.(m?js|css|json|glb|gltf|png|jpe?g|wasm)$", ref):
            continue
        if m.group(2) and not ref.startswith((".", "/")):
            continue  # bare specifier, resolved through an import map
        refs.add(ref)
    return sorted(refs)


def resolve(ref, entry, root, overlay):
    target = (root / ref.lstrip("/")) if ref.startswith("/") else (entry.parent / ref)
    try:
        target = target.resolve()
    except OSError:
        return False
    if target.exists():
        return True
    for rel, src in (overlay or {}).items():
        base = (root / rel).resolve()
        if str(target).startswith(str(base)) and (Path(src) / target.relative_to(base)).exists():
            return True
    return False


def run_durations(build: Path):
    bj = build / "build.json"
    if not bj.exists():
        return None, 0, []
    try:
        b = json.loads(bj.read_text())
    except (OSError, json.JSONDecodeError):
        return None, 0, []
    ds, failed, reasons = [], 0, []
    for a in b.get("attempts", []):
        if a.get("status") == "succeeded" and a.get("finished_at") and a.get("started_at"):
            ds.append((datetime.fromisoformat(a["finished_at"][:19]) - datetime.fromisoformat(a["started_at"][:19])).total_seconds())
        elif a.get("status") not in ("succeeded", None):
            failed += 1
            reasons.append(a.get("terminal_reason") or a.get("status"))
    return (statistics.median(ds) if ds else None), failed, reasons


REASONING_MODELS = {"gpt6", "gpt5.6"}  # codex ACP logs stream agent_thought_chunk events
LOW_THOUGHT = 300


def thought_per_round(build: Path):
    counts = []
    for log in (build / "logs").glob("round-*/*.jsonl"):
        text = log.read_text(errors="ignore")
        if len(text) >= 10000 and "session_update" in text[:20000]:
            counts.append(text.count("agent_thought_chunk"))
    return statistics.median(counts) if counts else None


EFFORT_RE = re.compile(r"^reasoning effort: (\w+)", re.M)
REDUCED_EFFORT = {"none", "minimal", "low", "medium"}  # normal gpt6 runs log xhigh


def logged_effort(task_dir: Path):
    """Reasoning effort printed in codex exec headers (stderr/stdout logs), if any."""
    found = set()
    for log in task_dir.rglob("std*.log"):
        if "checkpoints" in log.parts:
            continue
        found.update(EFFORT_RE.findall(log.read_text(errors="ignore")[:20000]))
    return found


def lost_round_export(build: Path, final: str, root: Path):
    """The final round's log shows the model editing rounds/cpN/index.html, but the exported
    checkpoint has no such file: the export kept a stale root index.html instead."""
    import subprocess
    logs = sorted((build / "logs" / f"round-{int(final):02d}").glob("*.jsonl"))
    if not logs or (root / "rounds" / f"cp{final}" / "index.html").exists():
        return False
    pattern = f"(Editing|Write|Writing) rounds/cp{final}/index.html"
    return subprocess.run(["/usr/bin/grep", "-m1", "-q", "-E", pattern, *map(str, logs)]).returncode == 0


def main():
    index = json.loads((OUT / "artifact_index.json").read_text())["tasks"]
    smoke = defaultdict(dict)
    smoke_path = OUT / "smoke.jsonl"
    for line in smoke_path.read_text().splitlines() if smoke_path.exists() else []:
        r = json.loads(line)
        smoke[(r["key"], r["model"])][str(r["round"])] = r
    rows = {}
    for key, task in sorted(index.items()):
        expected = task.get("rounds_expected")
        for model, info in task["models"].items():
            rounds = info.get("rounds") or {}
            rec = {"batch": Path(info.get("task_dir", "")).parent.name, "rounds_present": len(rounds),
                   "rounds_expected": expected, "flags": [], "invalid": [], "info": []}
            if not rounds:
                rec["invalid"].append("无任何轮次产物")
                rows[(key, model)] = rec
                continue
            final = str(expected) if expected and str(expected) in rounds else max(rounds, key=int)
            if expected and str(expected) not in rounds:
                rec["invalid"].append(f"缺末轮（只到第 {max(map(int, rounds))} 轮 / 共 {expected} 轮）")
            note = info.get("notes") or ""
            if "code identical to previous round" in note:
                stale = re.search(r"code identical to previous round[^\[]*(\[[^\]]*\])", note)
                stale = json.loads(stale.group(1).replace("'", '"')) if stale else []
                if final in stale:
                    rec["invalid"].append("末轮代码与上一轮完全相同（导出丢失该轮改动，或该轮未产出）")
                elif stale:
                    rec["flags"].append(f"中途轮次与上一轮相同：第 {','.join(stale)} 轮")
            mid_missing = [r for r in (info.get("missing_rounds") or []) if str(r) != str(expected)]
            if mid_missing:
                rec["flags"].append(f"中途缺轮：{mid_missing}")
            if any(s in (info.get("build") or "") for s in ("continuation", "repair")) or "round-map" in note:
                rec["flags"].append("混合构建（续跑/修复/round-map 拼接）")
            e = rounds[final]
            entry, root = Path(e["entry"]), Path(e["serve_root"])
            prev_round = max((r for r in rounds if int(r) < int(final)), key=int, default=None)
            html_unchanged = prev_round is not None and entry.read_bytes() == Path(rounds[prev_round]["entry"]).read_bytes()
            # Only a loss if the page the harness exported did not change in the final round;
            # models that edited rounds/cpN *and* the root page were exported correctly.
            if html_unchanged and info.get("build") and lost_round_export(Path(info["build"]), final, root):
                rec["invalid"].append(f"导出丢轮：末轮日志显示模型在编辑 rounds/cp{final}/index.html，但导出的检查点里没有该文件（评到的是旧的根 index.html）")
            sizes = {}
            for r, x in rounds.items():
                try:
                    sizes[int(r)] = code_size(Path(x["entry"]), Path(x["serve_root"]))
                except OSError:
                    pass
            rec["final_round"], rec["final_kb"] = int(final), sizes.get(int(final), 0) // 1000
            prev = [v for r, v in sizes.items() if r < int(final)]
            collapsed = bool(prev and sizes.get(int(final)) and sizes[int(final)] < 0.5 * max(prev))
            if collapsed:
                rec["flags"].append(f"末轮代码暴缩：{sizes[int(final)] // 1000}KB，前面轮次最大 {max(prev) // 1000}KB")
            stale_mid = [r for r in (stale if "code identical to previous round" in note else []) if r != final]
            if collapsed and len(stale_mid) >= 2:
                rec["invalid"].append(f"运行异常：第 {','.join(stale_mid)} 轮无任何产出（代码与上一轮相同），末轮代码又暴缩到 {sizes[int(final)] // 1000}KB")
            if model in REASONING_MODELS and info.get("build"):
                rec["thought_chunks_per_round"] = thought_per_round(Path(info["build"]))
            if model in REASONING_MODELS and info.get("task_dir"):
                rec["logged_effort"] = sorted(logged_effort(Path(info["task_dir"])))
            med, failed, reasons = run_durations(Path(info.get("build") or "/nonexistent"))
            rec["median_round_s"], rec["failed_attempts"] = med, failed
            if failed >= 2:  # harness-level retries; they rarely change the artifact
                rec["info"].append(f"运行中失败/重试 {failed} 次：{', '.join(sorted(set(map(str, reasons))))[:120]}")
            if e.get("three") == "cdn":
                rec["flags"].append("three.js 走 CDN（离线环境会打不开）")
            missing = [ref for ref in local_refs(entry) if not resolve(ref, entry, root, e.get("asset_overlay"))]
            if missing:
                def suffix(ref):
                    return "/" + "/".join(x for x in Path(ref).parts if x not in (".", "..", "/"))
                elsewhere = [m for m in missing if any(str(p).endswith(suffix(m)) for p in Path(info["task_dir"]).rglob(Path(m).name))]
                if elsewhere:
                    rec["invalid"].append(f"末轮页面引用的本地文件在导出中缺失（同一运行的其他位置存在）：{elsewhere[:3]}")
                if len(elsewhere) < len(missing):
                    rec["flags"].append(f"末轮页面引用了从未存在的本地文件：{[m for m in missing if m not in elsewhere][:3]}")
            sm = smoke.get((key, model), {}).get(final)
            if sm:
                real = [x for x in sm.get("page_errors", []) if "pointer lock" not in x]  # headless click artefact
                if real:
                    rec["flags"].append(f"冒烟：末轮抛异常 {real[0][:80]}")
                if sm.get("blank"):
                    rec["flags"].append("冒烟：末轮白屏")
                elif not sm.get("fatal") and sm.get("start_diff", 1) < 0.5 and sm.get("motion_diff", 1) < 0.5 and not sm.get("state_changed"):
                    rec["info"].append("冒烟：通用开始键后画面与状态都不动（可能需要特定按键，仅作线索）")
            rows[(key, model)] = rec
    # Degenerate runs: a batch whose rounds finish far faster than the model's norm with tiny code.
    by_model = defaultdict(list)
    for (key, model), rec in rows.items():
        if rec.get("median_round_s"):
            by_model[model].append(rec["median_round_s"])
    norms = {m: statistics.median(v) for m, v in by_model.items()}
    size_norm = {m: statistics.median([r["final_kb"] for (k, mm), r in rows.items() if mm == m and r.get("final_kb")] or [0])
                 for m in {m for _, m in rows}}
    batch_meds = defaultdict(list)
    for (key, model), rec in rows.items():
        if rec.get("median_round_s"):
            batch_meds[(model, rec["batch"])].append(rec["median_round_s"])
    batch_meds = {b: statistics.median(v) for b, v in batch_meds.items()}
    model_batch_norm = {m: statistics.median([v for (mm, _), v in batch_meds.items() if mm == m]) for m in norms}
    low_batches = {b: v for b, v in batch_meds.items() if v < 0.6 * model_batch_norm[b[0]]}
    for (key, model), rec in rows.items():
        med, kb = rec.get("median_round_s"), rec.get("final_kb", 0)
        if med and model in norms and med < 0.15 * norms[model] and kb < 0.3 * size_norm[model]:
            rec["invalid"].append(f"退化运行：每轮中位 {med:.0f}s（该模型常态 {norms[model]:.0f}s），末轮代码 {kb}KB（常态 {size_norm[model]:.0f}KB），产物为骨架级")
            continue
        if (model, rec["batch"]) in low_batches:
            rec["flags"].append(f"低投入批次：该批每轮中位 {low_batches[(model, rec['batch'])]:.0f}s，该模型各批次中位 {model_batch_norm[model]:.0f}s")
        if (med and med < 0.3 * norms.get(model, 0)) or (kb and kb < 0.35 * size_norm[model]):
            rec["flags"].append(f"低投入运行：每轮中位 {med or 0:.0f}s、末轮代码 {kb}KB（该模型常态 {norms.get(model, 0):.0f}s / {size_norm[model]:.0f}KB）")
    for rec in rows.values():
        tpr = rec.get("thought_chunks_per_round")
        effort = set(rec.get("logged_effort") or [])
        rec["low_effort"] = (tpr is not None and tpr < LOW_THOUGHT) or bool(effort and effort <= REDUCED_EFFORT)
        if tpr is not None and tpr < LOW_THOUGHT:
            rec["flags"].insert(0, f"推理强度疑似被设低：每轮流式思考片段中位 {tpr:.0f}（同模型正常运行 2000+）")
        elif rec["low_effort"]:
            rec["flags"].insert(0, f"推理档位 {'/'.join(sorted(effort))}（日志头明确记录；gpt6 正常批次为 xhigh）")
        rec["status"] = ("INVALID" if rec["invalid"] else "LOW_EFFORT" if rec["low_effort"]
                         else "SUSPECT" if rec["flags"] else "OK")
    audit = {f"{k}|{m}": r for (k, m), r in rows.items()}
    (OUT / "run_audit.json").write_text(json.dumps({"norms_s": norms, "norms_kb": size_norm,
        "batch_median_s": {f"{m}|{b}": v for (m, b), v in batch_meds.items()},
        "low_batches": [f"{m}|{b}" for (m, b) in low_batches], "runs": audit}, ensure_ascii=False, indent=1))
    invalid = defaultdict(dict)
    for (k, m), r in rows.items():
        if r["status"] in ("INVALID", "LOW_EFFORT"):
            invalid[k][m] = "；".join(r["invalid"] or r["flags"][:1])
    (OUT / "invalid_runs.json").write_text(json.dumps(invalid, ensure_ascii=False, indent=1))
    models = ["gpt6", "opus5", "kimik3", "gpt5.6", "deepseek-v4-pro", "qwen3.8max非0902", "deepseek-v4-flash-vision"]
    lines = ["# 各模型结果数据有效性审计", "", f"常态每轮用时（中位，秒）：{ {m: round(v) for m, v in norms.items()} }", "",
             "| 模型 | 有产物的题 | OK | SUSPECT(可评但需留意) | LOW_EFFORT(推理被设低,不计分) | INVALID(不计分) |", "|---|---:|---:|---:|---:|---:|"]
    for m in models:
        rs = [r for (k, mm), r in rows.items() if mm == m]
        lines.append(f"| {m} | {len(rs)} | {sum(r['status'] == 'OK' for r in rs)} | {sum(r['status'] == 'SUSPECT' for r in rs)} | {sum(r['status'] == 'LOW_EFFORT' for r in rs)} | {sum(r['status'] == 'INVALID' for r in rs)} |")
    lines += ["", "## 批次画像（每轮中位用时 / 末轮代码中位）", "", "| 模型 | 批次 | 题数 | 每轮中位(s) | 末轮代码中位(KB) | 判定 |", "|---|---|---:|---:|---:|---|"]
    for (m, b), v in sorted(batch_meds.items()):
        kbs = [r.get("final_kb", 0) for (k, mm), r in rows.items() if mm == m and r["batch"] == b]
        n_inv = sum(r["status"] == "INVALID" for (k, mm), r in rows.items() if mm == m and r["batch"] == b)
        verdict = "退化（骨架级，不计分）" if n_inv >= 0.8 * len(kbs) else "低投入批次（计分但标注）" if (m, b) in low_batches else ""
        lines.append(f"| {m} | {b} | {len(kbs)} | {v:.0f} | {statistics.median(kbs):.0f} | {verdict} |")
    for m in models:
        bad = sorted((k, r) for (k, mm), r in rows.items() if mm == m and r["status"] != "OK")
        if not bad:
            continue
        lines += ["", f"## {m}", "", "| 题 | 批次 | 状态 | 原因 |", "|---|---|---|---|"]
        for k, r in bad:
            lines.append(f"| {k} | {r['batch']} | {r['status']} | {'；'.join(r['invalid'] + r['flags'])[:300].replace('|', '/')} |")
    (OUT / "run_audit.md").write_text("\n".join(lines) + "\n")
    for m in models:
        rs = [r for (k, mm), r in rows.items() if mm == m]
        print(m, len(rs), {s: sum(r["status"] == s for r in rs) for s in ("OK", "SUSPECT", "LOW_EFFORT", "INVALID")})


if __name__ == "__main__":
    main()
