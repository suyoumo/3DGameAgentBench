#!/usr/bin/env python3
"""Unified Full-Source + Runtime-Evidence Hybrid v2 Runner for:
  1. `--mode p0_b5`: Unlock the 366 cells on the 5 baseline models in the 359 core
     that only had Stage-3 Legacy verdicts (masked to UNKNOWN in `v5 + hybrid_v2` parity).
  2. `--mode p2_17m`: Evaluate the 433 untapped `H*` hidden defect atoms across all 17 models
     (5 baselines + 12 new models) using full 220KB `index.html` source + parent/task-matched
     Stage-1 `Route A v5` runtime evidence packs and screenshots.

Uses atomic per-(model, task_id) directory locks under `--claim-dir` so multiple channel
workers share a single dynamic work queue without idle tail stragglers.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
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
    _safe,
    format_scenario_timeline_for_judge,
    make_openai_llm_caller,
    select_strided_shots,
)
from app.services.lean_assertion.run_discovery import (
    discover_model_entries,
    inject_model_entries,
)
from scripts.run_hybrid_code_unlock import HYBRID_CODE_SYSTEM

OUT_12M = Path(os.environ.get("HARDBENCH_OUT_12M", "./eval_results_12models"))
BASE_5M = Path(os.environ.get("HARDBENCH_BASE_5M", "./eval_results_5models"))
RUNS_12M = Path(os.environ.get("HARDBENCH_RUNS_12M", "./runs_12models"))
FROZEN_362 = BASE_5M / "final_report_5models/hardbench_core_auto_v1_frozen_r3.json"
P2_433 = BASE_5M / "final_report_5models/hardbench_p2_h_atoms_433.json"

sys.path.insert(0, str(OUT_12M))
from run_p0_4ch import extract_full_source_blocks  # noqa: E402

BASELINES = ["opus5.5", "gpt6astra", "gpt5.6", "opus5", "kimik3"]
NEW_12 = [
    "deepseekv41flash1017",
    "deepseekv4pro",
    "glm53",
    "glm53flash",
    "gpt62astra-codex",
    "gpt62sol",
    "hy4",
    "kimik3.1pro",
    "minimaxm31flash",
    "qwen3.8-max-0902",
    "qwen4max",
    "step5",
]
ALL_17 = BASELINES + NEW_12

V5_AND_H2_SOURCES = {
    "route_a_v5",
    "route_a_v5_opt_r3",
    "route_a_v5_opt_r2",
    "route_a_v5_opt_r1",
    "route_a_v5_closing",
    "route_a_v5_p1_backfill",
    "route_a_v5_align",
    "route_a_v5_r3b",
    "route_a_v5_r3",
    "route_a_v5_r2",
    "route_a_v5_unlock",
    "hybrid_v2",
    "unlock_hybrid_v2_final",
    "unlock_hybrid_v2",
}

B5_V5_DIRS = [
    BASE_5M / "route_a_v5_opt_r3",
    BASE_5M / "route_a_v5_opt_r2",
    BASE_5M / "route_a_v5_opt_r1",
    BASE_5M / "route_a_v5_closing",
    BASE_5M / "route_a_v5_p1_backfill",
    BASE_5M / "route_a_v5_align",
    BASE_5M / "route_a_v5_r3b",
    BASE_5M / "route_a_v5_r3",
    BASE_5M / "route_a_v5_r2",
    BASE_5M / "route_a_v5_unlock",
    BASE_5M / "route_a_v3",
]

SYS_FN_ATOMS = {"T102.cp10.H06.r4a02", "T018.cp6.C6#1.a02", "T019.cp7.C7#1.a03"}


def load_runtime_context_smart(
    route_a_task_dirs: list[Path],
    batch_atoms: list[dict[str, Any]],
    *,
    max_scenarios: int = 8,
    max_chars: int = 28000,
    max_shots: int = 6,
) -> tuple[str, list[Path], str]:
    """Load runtime evidence packs prioritizing exact atom_id match -> same parent_id match -> task scenarios."""
    want_aids = {it["atom_id"] for it in batch_atoms}
    want_parents = {it.get("parent_id") for it in batch_atoms if it.get("parent_id")}

    tier1_packs: list[tuple[str, Path, dict[str, Any]]] = []  # exact atom_id match
    tier2_packs: list[tuple[str, Path, dict[str, Any]]] = []  # parent_id match in atom_ids or scenario_id
    tier3_packs: list[tuple[str, Path, dict[str, Any]]] = []  # general task scenario

    seen_keys: set[str] = set()
    for task_dir in route_a_task_dirs:
        sc_dir = task_dir / "scenarios"
        if not sc_dir.is_dir():
            continue
        tag = task_dir.parent.parent.name
        for p in sorted(sc_dir.glob("*/evidence_pack.json")):
            try:
                pk = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            sid = str(pk.get("scenario_id") or p.parent.name)
            key = f"{tag}:{sid}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            pk_aids = set(pk.get("atom_ids") or [])
            if want_aids & pk_aids:
                tier1_packs.append((tag, p, pk))
            elif any(
                pid and (pid in sid or any(f".{pid}." in a or a.startswith(f"{pid}.") for a in pk_aids))
                for pid in want_parents
            ):
                tier2_packs.append((tag, p, pk))
            else:
                tier3_packs.append((tag, p, pk))

    ordered = (tier1_packs + tier2_packs + tier3_packs)[:max_scenarios]
    chunks: list[str] = []
    shot_records: list[dict[str, Any]] = []
    for tag, p, pk in ordered:
        tl = format_scenario_timeline_for_judge(pk, max_chars=5500, max_probe_chars=1600, max_state_chars=1200)
        chunks.append(f"--- [{tag}] Scenario {pk.get('scenario_id')} ---\n{tl}")
        shots_dir = p.parent / "shots"
        if shots_dir.is_dir():
            picked = select_strided_shots(pk.get("shots") or [], limit=3, allowed_dir=shots_dir)
            shot_records.extend(picked)

    dedup_shots: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for s in shot_records:
        sp = str(s.get("path") or "")
        if sp and sp not in seen_paths:
            seen_paths.add(sp)
            dedup_shots.append(s)
            if len(dedup_shots) >= max_shots:
                break
    shot_paths = [Path(s["path"]) for s in dedup_shots]
    shot_manifest = ", ".join(f"{s.get('file')}(f={s.get('frame')}, {s.get('label')})" for s in dedup_shots)
    return "\n\n".join(chunks)[:max_chars], shot_paths, shot_manifest


async def judge_batch_full(
    model_name: str,
    tid: str,
    batch_atoms: list[dict[str, Any]],
    entry_path: Path,
    route_a_roots: list[Path],
    out_root: Path,
    call_llm,
    *,
    judge_effort: str = "xhigh",
    tag_label: str = "p2_full_source",
) -> dict[str, str]:
    todo = [
        it for it in batch_atoms
        if not (out_root / model_name / tid / _safe(it["atom_id"]) / "result.json").is_file()
    ]
    if not todo:
        return {}

    src_txt = extract_full_source_blocks(entry_path, todo, max_chars=220000)
    src_sha256 = _file_sha256(entry_path) if entry_path.is_file() else ""
    task_dirs: list[Path] = []
    for r in route_a_roots:
        for cand in (r / model_name / tid, r / _safe(model_name) / _safe(tid)):
            if cand not in task_dirs:
                task_dirs.append(cand)

    rt_txt, shot_paths, shot_manifest = load_runtime_context_smart(task_dirs, todo)
    need_imgs = any(it.get("has_visual") for it in todo)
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
        "unlock_tag": tag_label,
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
            f"Task: {tid} ({todo[0].get('title', '')}) | Model: {model_name}\n"
            f"Attached screenshots ({len(use_imgs)} verified): {manifest_line}\n\n"
            f"=== GAME SOURCE ({entry_path.name}) ===\n{src_txt}\n\n"
            + (f"=== CAPTURED RUNTIME EVIDENCE EXCERPTS ===\n{rt_txt}\n\n" if rt_txt else "")
            + f"=== ATOMS TO VERIFY ===\n{ablock}\n\n"
            "CRITICAL PRECONDITION GUARD: Before issuing FAIL from any runtime trace, you MUST verify BOTH: "
            "(a) `arena_state.phase` in the baseline probe actually reached the atom's `when` precondition "
            "(not `crashed`/`gameover`/`ready`/wrong `playing` phase, and the preceding `steer` did NOT fail with "
            "`stopped: true, stepped: 0`), AND (b) cite the defective source line(s) in `index.html`. "
            "If the source code implements the requirement cleanly and only the automated steerer failed to reach "
            "the precondition, you MUST set precondition_verified=false and answer='unknown'."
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

    s1_map, s2_map = await asyncio.gather(_slot(1, todo), _slot(2, todo))
    retry1 = [it for it in todo if _needs_mech_retry(s1_map[it["atom_id"]])]
    retry2 = [it for it in todo if _needs_mech_retry(s2_map[it["atom_id"]])]
    if retry1 or retry2:
        r1_map, r2_map = await asyncio.gather(
            _slot(1, retry1) if retry1 else asyncio.sleep(0, result={}),
            _slot(2, retry2) if retry2 else asyncio.sleep(0, result={}),
        )
        s1_map.update(r1_map)
        s2_map.update(r2_map)

    need_tie = []
    need_fail_confirm: set[str] = set()
    for it in todo:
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

    for it in todo:
        aid = it["atom_id"]
        rf = out_root / model_name / tid / _safe(aid) / "result.json"
        if it.get("bucket") == "pure_visual" and not use_imgs:
            res = {
                "status": "UNKNOWN",
                "reason": "missing_visual_evidence",
                "reasoning": "host fail-closed gate: pure_visual atom requires verified screenshots",
                "slots": [s1_map[aid], s2_map[aid]],
                "agreed": False,
            }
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
            continue

        slots = [s1_map[aid], s2_map[aid]]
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
                    high_fails = sum(
                        1 for s in slots3
                        if s.get("status") == "FAIL" and s.get("precondition_verified") is True and _norm_conf(s.get("confidence")) == "high"
                    )
                    if high_fails >= 2 and t.get("status") == "FAIL" and t.get("precondition_verified") is True and _norm_conf(t.get("confidence")) == "high" and bool(str(t.get("reasoning") or "").strip()):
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

        # Do not persist transient 429/judge_error slots so another worker/retry can cleanly re-run
        if all(s.get("unknown_reason") == "judge_error" for s in slots):
            done_status[aid] = "ERROR_RETRY"
            continue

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

    out_root = Path(args.out_dir)
    claim_root = Path(args.claim_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    claim_root.mkdir(parents=True, exist_ok=True)

    if args.mode == "p0_b5":
        items = [it for it in json.loads(FROZEN_362.read_text(encoding="utf-8")) if it["atom_id"] not in SYS_FN_ATOMS]
        # Inject Baseline-5 HTML paths from index_5models_non_code_atoms.json (FROZEN_362 strips `models`)
        full_idx = json.loads((BASE_5M / "index_5models_non_code_atoms.json").read_text(encoding="utf-8"))
        idx_models = {(r["task_id"], r["atom_id"]): (r.get("models") or {}) for r in full_idx}
        for it in items:
            m_map = idx_models.get((it["task_id"], it["atom_id"]))
            if m_map:
                it["models"] = dict(m_map)
        models = [m.strip() for m in (args.models or ",".join(BASELINES)).split(",") if m.strip()]
    elif args.mode == "feishu13":
        items = json.loads((BASE_5M / "final_report_5models/hardbench_p1_feishu13_atoms.json").read_text(encoding="utf-8"))
        models = [m.strip() for m in (args.models or ",".join(ALL_17)).split(",") if m.strip()]
        for m in models:
            if m in NEW_12:
                entries = discover_model_entries(RUNS_12M, model_name=m)
                inject_model_entries(items, m, entries)
    elif args.mode == "r2_deserts":
        items = json.loads((BASE_5M / "final_report_5models/hardbench_r2_deserts_atoms.json").read_text(encoding="utf-8"))
        models = [m.strip() for m in (args.models or ",".join(ALL_17)).split(",") if m.strip()]
        for m in models:
            if m in NEW_12:
                entries = discover_model_entries(RUNS_12M, model_name=m)
                inject_model_entries(items, m, entries)
    else:
        items = json.loads(P2_433.read_text(encoding="utf-8"))
        models = [m.strip() for m in (args.models or ",".join(ALL_17)).split(",") if m.strip()]
        for m in models:
            if m in NEW_12:
                entries = discover_model_entries(RUNS_12M, model_name=m)
                inject_model_entries(items, m, entries)

    all_batches: list[tuple[str, str, int, list[dict[str, Any]], Path, list[Path]]] = []
    for m in models:
        by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for it in items:
            tid = it["task_id"]
            aid = it["atom_id"]
            if args.mode == "p0_b5":
                # Target Baseline-5 cells that are masked to UNKNOWN under v5+h2 parity
                st = (it.get("verdicts") or {}).get(m, "UNKNOWN")
                srcs = (it.get("sources") or {}).get(m) or []
                if st in {"PASS", "FAIL"} and any(s in V5_AND_H2_SOURCES for s in srcs):
                    continue
            else:
                # For P2 on Baseline-5, skip cells that already have v5/h2 PASS/FAIL
                if m in BASELINES:
                    st = (it.get("verdicts") or {}).get(m, "UNKNOWN")
                    srcs = (it.get("sources") or {}).get(m) or []
                    if st in {"PASS", "FAIL"} and any(s in V5_AND_H2_SOURCES for s in srcs):
                        continue
            rf = out_root / m / tid / _safe(aid) / "result.json"
            if rf.is_file():
                continue
            entry_str = (it.get("models") or {}).get(m)
            if not entry_str or not Path(entry_str).is_file():
                continue
            by_task[tid].append(it)

        route_roots = B5_V5_DIRS if m in BASELINES else [OUT_12M / m / "stage1_route_a_v5"]
        for tid in sorted(by_task):
            t_atoms = by_task[tid]
            ep = Path(t_atoms[0]["models"][m])
            for b_idx, i in enumerate(range(0, len(t_atoms), args.batch_size)):
                all_batches.append((m, tid, b_idx, t_atoms[i : i + args.batch_size], ep, route_roots))

    print(
        f"[{args.worker_label}] Discovered {len(all_batches)} total batches in pool (mode={args.mode}, conc={args.api_concurrency})",
        flush=True,
    )
    t0 = time.monotonic()
    agg: Counter[str] = Counter()
    claimed_cnt = 0
    sem = asyncio.Semaphore(max(1, args.task_concurrency, args.api_concurrency))

    async def _worker_slot(m: str, tid: str, b_idx: int, b_atoms: list[dict[str, Any]], ep: Path, r_roots: list[Path]) -> None:
        nonlocal claimed_cnt
        claim_p = claim_root / f"{_safe(m)}__{_safe(tid)}__b{b_idx}"
        async with sem:
            # Double-check if all result.json files already exist
            if all((out_root / m / tid / _safe(x["atom_id"]) / "result.json").is_file() for x in b_atoms):
                return
            try:
                claim_p.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                return
            claimed_cnt += 1
            st_map = await judge_batch_full(
                m, tid, b_atoms, ep, r_roots, out_root, call_llm, judge_effort=judge_effort, tag_label=args.mode
            )
            if "ERROR_RETRY" in st_map.values():
                try:
                    claim_p.rmdir()
                except Exception:
                    pass
            c = Counter(st_map.values())
            agg.update(c)
            if claimed_cnt % 5 == 0:
                print(
                    f"[{args.worker_label} #{claimed_cnt} {time.monotonic()-t0:.1f}s] {m} {tid} -> {dict(c)} | total={dict(agg)}",
                    flush=True,
                )

    await asyncio.gather(*(_worker_slot(*b) for b in all_batches))
    print(
        f"=== [{args.worker_label}] DONE in {time.monotonic()-t0:.1f}s | claimed={claimed_cnt} | {dict(agg)} ===",
        flush=True,
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["p0_b5", "p2_17m", "feishu13", "r2_deserts"], required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--claim-dir", required=True)
    ap.add_argument("--worker-label", default="w1")
    ap.add_argument("--models", default="")
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--api-concurrency", type=int, default=14)
    ap.add_argument("--task-concurrency", type=int, default=6)
    ap.add_argument("--max-rpm", type=float, default=0.0)
    return asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
