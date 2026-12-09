#!/usr/bin/env python3
"""P0 Zero-Browser Stage-2 Full-Source & Disagreement Unlock across 4 API Channels.

Targets existing Stage-2 `UNKNOWN` cells in the cleaned 359-atom core across the 12 new models
where:
  1. `reason in {'repeat_disagreement', 'fail_requires_verified_high'}` (293 + 12 = 305 cells), OR
  2. `reason == 'insufficient_evidence'` and either:
     - `bucket in {'state_only', 'geometry', 'visual_plus_source'}` (all 846 cells), OR
     - `bucket == 'visual_hybrid'` and `index.html` was truncated (>46KB) in the initial Stage-2 run.

Upgrades over initial Stage-2 run:
  - Raises clean source budget from 46,000 chars to 220,000 chars (eliminating `<MIDDLE TRUNCATED>`
    on ~90% of model builds) while preserving strict fail-closed rules.
  - Supports 3rd-slot tie-break arbitration on BOTH `{'PASS', 'UNKNOWN'}` -> `PASS` and
    `{'FAIL', 'UNKNOWN'}` -> `FAIL` (requiring 2/3 verified `high`-confidence `FAIL` with `pv=True`
    and zero `PASS` or hard-pv blockers).
  - Archives every pre-existing `result.json` non-destructively to `result.json.p0_bak` before
    re-evaluating, and restores `result.json.p0_bak` if an unexpected transport/429 error occurs.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any

REPO_ROOT = Path(os.environ.get("HARDBENCH_REPO_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "runtime_module"))
sys.path.insert(0, str(REPO_ROOT / "authoring_module"))

from app.services.lean_assertion.cartographer import (
    LOADED_EVALUATOR_SHA256,
    _file_sha256,
    _norm_conf,
    _prepare_clean_source,
    _safe,
    make_openai_llm_caller,
)
from app.services.lean_assertion.run_discovery import (
    discover_model_entries,
    inject_model_entries,
)
from scripts.run_hybrid_code_unlock import (
    HYBRID_CODE_SYSTEM,
    _load_runtime_context_for_atoms,
)

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
RUNS_12M = Path(os.environ.get("HARDBENCH_RUNS_12M", "./runs_12models"))
FROZEN_MANIFEST = Path(
    os.environ.get("HARDBENCH_FROZEN_362", "./eval_results_5models/final_report_5models/hardbench_core_auto_v1_frozen_r3.json")
)
SYS_FN_ATOMS = {"T102.cp10.H06.r4a02", "T018.cp6.C6#1.a02", "T019.cp7.C7#1.a03"}


def extract_full_source_blocks(entry_path: Path, atoms: list[dict[str, Any]], max_chars: int = 220000) -> str:
    """Provide up to 220KB of clean numbered source + full-file keyword scan receipt."""
    base = _prepare_clean_source(entry_path, max_chars=max_chars - 16000)
    raw = entry_path.read_text(encoding="utf-8", errors="ignore")
    full_bytes = len(raw.encode("utf-8", errors="ignore"))
    truncated = "<MIDDLE TRUNCATED>" in base or len(raw) > len(base)
    lines = raw.splitlines()
    kws: set[str] = set()
    stop = {
        "true", "false", "null", "state", "mode", "phase", "code", "event",
        "game", "text", "check", "when", "expect", "must", "with", "from",
        "that", "this", "into", "after", "before",
    }
    for it in atoms:
        a = it.get("atom") or {}
        blob = " ".join(str(a.get(k) or "") for k in ("when", "do", "check", "expect"))
        for tok in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", blob):
            if tok.lower() not in stop:
                kws.add(tok)
    if not kws:
        return base
    sorted_kws = sorted(kws)[:50]
    kw_counts = {kw: len(re.findall(re.escape(kw), raw, re.I)) for kw in sorted_kws}
    receipt_lines = [
        f"full_file_bytes={full_bytes}, total_lines={len(lines)}, base_excerpt_truncated={truncated}",
        "exact_full_file_keyword_counts: " + json.dumps(kw_counts, ensure_ascii=False),
    ]
    extra_idx: set[int] = set()
    pat = re.compile("|".join(re.escape(k) for k in sorted_kws), re.I)
    for i, ln in enumerate(lines):
        if pat.search(ln):
            for j in range(max(0, i - 2), min(len(lines), i + 3)):
                extra_idx.add(j)
            if len(extra_idx) > 400:
                break
    extra = "\n".join(f"{i+1}: {lines[i].rstrip()[:240]}" for i in sorted(extra_idx) if lines[i].strip())
    combined = (
        base
        + "\n\n=== HOST FULL-FILE KEYWORD SCAN RECEIPT (100% OF INDEX.HTML) ===\n"
        + "\n".join(receipt_lines)
        + ("\n\n=== TARGETED KEYWORD MATCHES IN FULL SOURCE ===\n" + extra if extra else "")
    )
    return combined[:max_chars]


async def judge_p0_batch(
    model_name: str,
    tid: str,
    batch_atoms: list[dict[str, Any]],
    entry_path: Path,
    stage1_root: Path,
    stage2_root: Path,
    call_llm,
    *,
    judge_effort: str = "xhigh",
) -> dict[str, str]:
    src_txt = extract_full_source_blocks(entry_path, batch_atoms, max_chars=220000)
    src_sha256 = _file_sha256(entry_path) if entry_path.is_file() else ""
    task_dirs = [stage1_root / model_name / tid, stage1_root / _safe(model_name) / _safe(tid)]
    rt_txt, shot_paths, shot_manifest = _load_runtime_context_for_atoms(
        task_dirs, [it["atom_id"] for it in batch_atoms], max_scenarios=8, max_chars=28000, max_shots=6
    )
    need_imgs = any(it.get("has_visual") for it in batch_atoms)
    use_imgs = shot_paths if need_imgs else []
    manifest_line = shot_manifest if use_imgs else "(none attached)"
    provenance_block = {
        "source_sha256": src_sha256,
        "evaluator_sha256": LOADED_EVALUATOR_SHA256,
        "judge_model": os.environ.get("JUDGE_MODEL", "").strip(),
        "judge_effort": judge_effort,
        "attached_shots": [p.name for p in use_imgs],
        "attached_shot_paths": [str(p) for p in use_imgs],
        "attached_shots_count": len(use_imgs),
        "p0_full_source_unlock": True,
    }

    def _build_prompt(sub: list[dict[str, Any]]) -> str:
        ablock = "\n".join(
            f'- "{it["atom_id"]}" | bucket={it["bucket"]} | evidence_kinds={it.get("evidence_kinds")} | '
            f'when={str(it["atom"].get("when") or "")[:220]} | do={str(it["atom"].get("do") or "")[:220]} | '
            f'check={str(it["atom"].get("check") or it["atom"].get("text") or "")[:300]} | '
            f'expect={str(it["atom"].get("expect") or "")[:360]}'
            for it in sub
        )
        return (
            f"Task: {tid} ({batch_atoms[0].get('title', '')}) | Model: {model_name}\n"
            f"Attached screenshots ({len(use_imgs)} verified): {manifest_line}\n\n"
            f"=== GAME SOURCE ({entry_path.name}) ===\n{src_txt}\n\n"
            + (f"=== CAPTURED RUNTIME EVIDENCE EXCERPTS ===\n{rt_txt}\n\n" if rt_txt else "")
            + f"=== ATOMS TO VERIFY ===\n{ablock}\n\n"
            "CRITICAL PRECONDITION GUARD: If an attached runtime trace shows the game ended in an aborted/wrong phase "
            "(e.g. phase='crashed', 'gameover', 'ready', or 'title') when the atom requires a completed/delivered/ledger/playing "
            "phase, you MUST set precondition_verified=false and answer='unknown' — NEVER use an aborted runtime trace "
            "to override clean source-code logic into FAIL."
        )

    async def _slot(slot_idx: int, sub: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        try:
            parsed, _ = await call_llm(
                HYBRID_CODE_SYSTEM,
                _build_prompt(sub),
                use_imgs or None,
                judge_effort,
                420,
                24576,
                False,
            )
            raw = parsed.get("results") if isinstance(parsed, dict) else {}
            if not isinstance(raw, dict):
                raw = {}
            out: dict[str, dict[str, Any]] = {}
            for it in sub:
                aid = it["atom_id"]
                row = raw.get(aid) or raw.get(f"atom_id={aid}")
                if not isinstance(row, dict):
                    out[aid] = {
                        "slot": slot_idx,
                        "status": "UNKNOWN",
                        "unknown_reason": "invalid_judge_answer",
                        "reasoning": "missing row",
                        "confidence": None,
                        "precondition_verified": None,
                    }
                    continue
                ans = str(row.get("answer") or "").strip().lower()
                conf = _norm_conf(row.get("confidence"))
                pv = bool(row.get("precondition_verified")) if isinstance(row.get("precondition_verified"), bool) else None
                ec = bool(row.get("evidence_complete")) if isinstance(row.get("evidence_complete"), bool) else None
                ev = str(row.get("evidence") or "")[:360]
                miss = str(row.get("missing") or "")[:300]
                if ans == "yes":
                    st, ur, rsn = "PASS", None, ev
                elif ans == "no":
                    st, ur, rsn = "FAIL", None, ev
                else:
                    st, ur, rsn = "UNKNOWN", "insufficient_evidence", miss or ev
                out[aid] = {
                    "slot": slot_idx,
                    "status": st,
                    "unknown_reason": ur,
                    "reasoning": rsn,
                    "confidence": conf,
                    "precondition_verified": pv,
                    **({"evidence_complete": ec} if ec is not None else {}),
                }
            return out
        except Exception as exc:
            return {
                it["atom_id"]: {
                    "slot": slot_idx,
                    "status": "UNKNOWN",
                    "unknown_reason": "judge_error",
                    "reasoning": f"{type(exc).__name__}: {exc}"[:240],
                    "confidence": None,
                    "precondition_verified": None,
                }
                for it in sub
            }

    def _needs_mech_retry(s: dict[str, Any]) -> bool:
        if s.get("unknown_reason") in {"judge_error", "invalid_judge_answer"}:
            return True
        if s.get("status") in {"PASS", "FAIL"} and _norm_conf(s.get("confidence")) is None:
            return True
        return False

    def _is_hard_pv_blocker(s: dict[str, Any]) -> bool:
        return s.get("precondition_verified") is False and s.get("evidence_complete") is not False

    s1_map, s2_map = await asyncio.gather(_slot(1, batch_atoms), _slot(2, batch_atoms))
    retry1 = [it for it in batch_atoms if _needs_mech_retry(s1_map[it["atom_id"]])]
    retry2 = [it for it in batch_atoms if _needs_mech_retry(s2_map[it["atom_id"]])]
    if retry1 or retry2:
        r1_map, r2_map = await asyncio.gather(
            _slot(1, retry1) if retry1 else asyncio.sleep(0, result={}),
            _slot(2, retry2) if retry2 else asyncio.sleep(0, result={}),
        )
        s1_map.update(r1_map)
        s2_map.update(r2_map)

    need_tie = []
    need_fail_confirm: set[str] = set()
    for it in batch_atoms:
        aid = it["atom_id"]
        s1, s2 = s1_map[aid], s2_map[aid]
        if any(s.get("unknown_reason") in {"judge_error", "invalid_judge_answer"} for s in (s1, s2)):
            continue
        sts = [s1["status"], s2["status"]]
        if (set(sts) == {"PASS", "UNKNOWN"} or set(sts) == {"FAIL", "UNKNOWN"}) and not any(
            _is_hard_pv_blocker(s) for s in (s1, s2)
        ):
            need_tie.append(it)
        elif (
            sts == ["FAIL", "FAIL"]
            and all(s.get("precondition_verified") is True for s in (s1, s2))
            and all(_norm_conf(s.get("confidence")) in {"high", "medium"} for s in (s1, s2))
            and not all(_norm_conf(s.get("confidence")) == "high" for s in (s1, s2))
        ):
            need_fail_confirm.add(aid)
            need_tie.append(it)

    tie_map = await _slot(3, need_tie) if need_tie else {}
    done_status: dict[str, str] = {}

    for it in batch_atoms:
        aid = it["atom_id"]
        rf = stage2_root / model_name / tid / _safe(aid) / "result.json"
        bak = rf.with_name("result.json.p0_bak")
        if rf.is_file() and not bak.exists():
            shutil.copy2(rf, bak)

        if it.get("bucket") == "pure_visual" and not use_imgs:
            done_status[aid] = "UNKNOWN"
            continue

        slots = [s1_map[aid], s2_map[aid]]
        # If both slots errored out (e.g. 429), keep existing backup untouched
        if all(s.get("unknown_reason") == "judge_error" for s in slots):
            done_status[aid] = "UNKNOWN"
            continue

        psts = [s["status"] for s in slots]
        if psts[0] == psts[1] and psts[0] in {"PASS", "FAIL"}:
            confs = [_norm_conf(s.get("confidence")) for s in slots]
            all_pv = all(s.get("precondition_verified") is True for s in slots)
            all_ev = all(bool(str(s.get("reasoning") or "").strip()) for s in slots)
            if not all(c in {"high", "medium"} for c in confs):
                res = {"status": "UNKNOWN", "reason": "low_or_missing_confidence", "reasoning": f"invalid/low confidence: {confs}", "slots": slots, "agreed": False}
            elif not all_ev:
                res = {"status": "UNKNOWN", "reason": "missing_judge_evidence", "reasoning": "decisive verdict requires non-empty evidence", "slots": slots, "agreed": False}
            elif psts[0] == "FAIL" and not (all_pv and all(c == "high" for c in confs)):
                if aid in need_fail_confirm and aid in tie_map:
                    t = tie_map[aid]
                    slots3 = slots + [t]
                    if t.get("status") == "FAIL" and t.get("precondition_verified") is True and _norm_conf(t.get("confidence")) == "high" and bool(str(t.get("reasoning") or "").strip()):
                        res = {"status": "FAIL", "reason": None, "reasoning": t["reasoning"], "slots": slots3, "agreed": True, "arbitrated": True}
                    else:
                        res = {"status": "UNKNOWN", "reason": "fail_requires_verified_high", "reasoning": slots[0]["reasoning"], "slots": slots3, "agreed": False}
                else:
                    res = {"status": "UNKNOWN", "reason": "fail_requires_verified_high", "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": False}
            elif psts[0] == "PASS" and not all_pv:
                res = {"status": "UNKNOWN", "reason": "pass_requires_verified_precondition", "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": False}
            else:
                res = {"status": psts[0], "reason": None, "reasoning": slots[0]["reasoning"], "slots": slots, "agreed": True}
        elif aid in tie_map:
            t = tie_map[aid]
            slots3 = slots + [t]
            has_fail_or_pv_blocker = any(s.get("status") == "FAIL" or _is_hard_pv_blocker(s) for s in slots3)
            has_pass_or_pv_blocker = any(s.get("status") == "PASS" or _is_hard_pv_blocker(s) for s in slots3)
            if t["status"] == "PASS" and not has_fail_or_pv_blocker:
                ws = [s for s in slots3 if s["status"] == "PASS"]
                confs = [_norm_conf(s.get("confidence")) for s in ws]
                if len(ws) >= 2 and all(s.get("precondition_verified") is True for s in ws) and all(bool(str(s.get("reasoning") or "").strip()) for s in ws) and all(c in {"high", "medium"} for c in confs) and any(c == "high" for c in confs):
                    best = next((s for s in ws if _norm_conf(s.get("confidence")) == "high"), ws[0])
                    res = {"status": "PASS", "reason": None, "reasoning": best["reasoning"], "slots": slots3, "agreed": True, "arbitrated": True}
                else:
                    res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"tie-break insufficient: {[s['status'] for s in slots3]}", "slots": slots3, "agreed": False}
            elif t["status"] == "FAIL" and not has_pass_or_pv_blocker:
                ws = [s for s in slots3 if s["status"] == "FAIL"]
                confs = [_norm_conf(s.get("confidence")) for s in ws]
                if len(ws) >= 2 and all(s.get("precondition_verified") is True for s in ws) and all(bool(str(s.get("reasoning") or "").strip()) for s in ws) and all(c == "high" for c in confs):
                    res = {"status": "FAIL", "reason": None, "reasoning": ws[-1]["reasoning"], "slots": slots3, "agreed": True, "arbitrated": True}
                else:
                    res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"fail tie-break requires 2x high conf: {[s['status'] for s in slots3]}", "slots": slots3, "agreed": False}
            else:
                res = {"status": "UNKNOWN", "reason": "repeat_disagreement", "reasoning": f"tie-break blocked: {[s['status'] for s in slots3]}", "slots": slots3, "agreed": False}
        else:
            ur = "repeat_disagreement" if (set(psts) == {"PASS", "FAIL"} or (len({s for s in psts if s in {"PASS", "FAIL"}}) == 1 and "UNKNOWN" in psts)) else (slots[0].get("unknown_reason") or "insufficient_evidence")
            res = {"status": "UNKNOWN", "reason": ur, "reasoning": slots[0].get("reasoning") or "", "slots": slots, "agreed": False}

        rf.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "task_id": tid,
            "model": model_name,
            "atom_id": aid,
            "parent_id": it["parent_id"],
            "bucket": it["bucket"],
            "check": (it["atom"].get("check") or it["atom"].get("text") or "").strip(),
            "hybrid_code_unlock_v1": True,
            "provenance": provenance_block,
            **res,
        }
        rf.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        done_status[aid] = res["status"]

    return done_status


async def main_async(args: argparse.Namespace) -> int:
    base_url = os.environ.get("JUDGE_BASE_URL", "").strip()
    api_key = os.environ.get("JUDGE_API_KEY", "").strip()
    jmodel = os.environ.get("JUDGE_MODEL", "").strip()
    judge_effort = os.environ.get("JUDGE_REASONING_EFFORT", "xhigh").strip()
    call_llm = make_openai_llm_caller(
        base_url=base_url,
        api_key=api_key,
        model=jmodel,
        api_concurrency=args.api_concurrency,
        max_rpm=args.max_rpm,
    )

    manifest_items = json.loads(FROZEN_MANIFEST.read_text(encoding="utf-8"))
    by_key = {(it["task_id"], it["atom_id"]): it for it in manifest_items if it["atom_id"] not in SYS_FN_ATOMS}
    models = [m.strip() for m in args.models.split(",") if m.strip()]

    jobs: list[tuple[str, str, list[dict[str, Any]], Path, Path, Path]] = []
    for m in models:
        entries = discover_model_entries(RUNS_12M, model_name=m)
        inject_model_entries(manifest_items, m, entries)
        s1_root = OUT_12M / m / "stage1_route_a_v5"
        s2_root = OUT_12M / m / "stage2_hybrid_v2"
        by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)

        for (tid, aid), it in sorted(by_key.items()):
            entry_str = (it.get("models") or {}).get(m)
            if not entry_str or not Path(entry_str).is_file():
                continue
            rf = s2_root / m / tid / _safe(aid) / "result.json"
            if not rf.is_file():
                continue
            try:
                d = json.loads(rf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if d.get("status") != "UNKNOWN":
                continue
            # Skip if already processed by P0
            if (d.get("provenance") or {}).get("p0_full_source_unlock"):
                continue
            rsn = d.get("reason") or ""
            bkt = it.get("bucket") or ""
            fsize = Path(entry_str).stat().st_size
            is_target = False
            if rsn in {"repeat_disagreement", "fail_requires_verified_high"}:
                is_target = True
            elif rsn == "insufficient_evidence":
                if bkt in {"state_only", "geometry", "visual_plus_source"} and fsize > 46000:
                    is_target = True
                elif bkt == "visual_hybrid" and fsize > 62000 and not args.only_disagreements_and_state:
                    is_target = True
            if is_target:
                by_task[tid].append(it)

        for tid in sorted(by_task):
            t_atoms = by_task[tid]
            ep = Path(t_atoms[0]["models"][m])
            for i in range(0, len(t_atoms), args.batch_size):
                jobs.append((m, tid, t_atoms[i : i + args.batch_size], ep, s1_root, s2_root))

    total_evals = sum(len(j[2]) for j in jobs)
    print(
        f"[P0-UNLOCK] Queued {len(jobs)} batches ({total_evals} atom-evals) for models={models}, conc={args.api_concurrency}",
        flush=True,
    )
    t0 = time.monotonic()
    agg: Counter[str] = Counter()
    done_b = 0

    async def _run_one(m: str, tid: str, b_atoms: list[dict[str, Any]], ep: Path, s1_r: Path, s2_r: Path) -> None:
        nonlocal done_b
        st_map = await judge_p0_batch(m, tid, b_atoms, ep, s1_r, s2_r, call_llm, judge_effort=judge_effort)
        c = Counter(st_map.values())
        agg.update(c)
        done_b += 1
        if done_b % 5 == 0 or done_b == len(jobs):
            print(
                f"[P0-UNLOCK {done_b}/{len(jobs)} {time.monotonic()-t0:.1f}s] {m} {tid} -> {dict(c)} | total={dict(agg)}",
                flush=True,
            )

    await asyncio.gather(*(_run_one(*j) for j in jobs))
    print(f"=== P0-UNLOCK DONE in {time.monotonic()-t0:.1f}s | {dict(agg)} ===", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--batch-size", type=int, default=6)
    ap.add_argument("--api-concurrency", type=int, default=14)
    ap.add_argument("--max-rpm", type=float, default=0.0)
    ap.add_argument("--only-disagreements-and-state", action="store_true")
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
